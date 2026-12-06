"""
Windows-only fix for a gap between pynput's own replay primitives and
what modern Windows apps actually need to correctly track synthetic
cursor movement (set_mouse_position).

## set_mouse_position: SendInput-based cursor movement

Why this exists -- the root cause behind a real bug report: "a click-
and-drag in a modern app (Windows 11's redesigned Paint) doesn't draw
anything beyond the initial press point."

Confirmed directly from pynput's own Windows source
(pynput/mouse/_win32.py): button press/release (Controller._press/
_release) inject through SendInput -- a real, HID-level synthetic
input event the whole system recognizes, including modern apps built
on newer input pipelines (Windows 11's redesigned Paint, WinUI3/UWP
apps, and others using the Pointer Input APIs). But cursor MOVEMENT
(Controller._position_set, used for both `mouse.position = ...` and
implicitly by every click/drag/scroll replay step in this
project's own player.py) uses the older SetCursorPos API instead.
SetCursorPos warps the cursor and generates a legacy WM_MOUSEMOVE to
whatever window is under the new position, but does NOT feed the same
synthetic-input pipeline SendInput does -- and a number of modern
Windows apps specifically track pointer movement through that
pipeline, not legacy WM_MOUSEMOVE.

The practical effect: a synthetic press (SendInput, correctly
recognized) followed by SetCursorPos-driven movement can look, to one
of these apps, like the cursor teleported around while a button
happened to be down, rather than a real continuous drag -- so nothing
gets drawn beyond the initial press point. The same underlying
mismatch would affect any other gesture whose target app tracks
pointer position through that same modern pipeline rather than
SetCursorPos -- scroll replay included (see
player.py's own ScrollEvent replay), even though the bug report
that surfaced this specific problem was about an ordinary drag.

This makes movement consistent with press/release by using the exact
same SendInput/MOUSEINPUT/INPUT machinery pynput's own Windows backend
already defines -- imported directly from pynput._util.win32, not
redeclared here, specifically to avoid any risk of a subtly different
struct layout from what pynput itself already uses successfully for
clicks.

Used by player.py for every mouse position change during replay
(clicks, drags, scroll, idle movement) on Windows; every
other platform is untouched, since this whole class of problem is
specific to Windows' two-different-injection-APIs split.
"""

from __future__ import annotations

import os
import sys
from typing import Optional, Tuple

_available: Optional[bool] = None
_virtual_screen_cache: Optional[Tuple[int, int, int, int]] = None

# Not exposed by pynput's own MOUSEINPUT constants (see
# pynput._util.win32.MOUSEINPUT) -- MSDN's own documented value for
# "coordinates are relative to the virtual desktop, not just the
# primary monitor" (needed on any multi-monitor setup, and harmless on
# a single-monitor one).
_MOUSEEVENTF_VIRTUALDESK = 0x4000

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79


def is_available() -> bool:
    global _available
    if _available is None:
        _available = sys.platform == "win32"
    return _available


def _get_virtual_screen() -> Optional[Tuple[int, int, int, int]]:
    """(left, top, width, height) of the full virtual desktop -- spans
    every monitor, not just the primary one, since SendInput's
    absolute-coordinate mode is normalized against this whole area.
    Cached: this doesn't change mid-session. Returns None if the
    Win32 calls themselves aren't available for any reason (should
    never happen on real Windows, but this module fails soft rather
    than raising either way -- see set_mouse_position's own docstring)."""
    global _virtual_screen_cache
    if _virtual_screen_cache is not None:
        return _virtual_screen_cache
    try:
        import ctypes
        user32 = ctypes.windll.user32
        left = user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)
        top = user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)
        width = user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)
        height = user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)
    except Exception:
        return None
    if width <= 0 or height <= 0:
        return None
    _virtual_screen_cache = (left, top, width, height)
    return _virtual_screen_cache


def _normalize_absolute_coordinates(x: int, y: int, left: int, top: int,
                                     width: int, height: int) -> Tuple[int, int]:
    """The pure math half of set_mouse_position, pulled out on its own
    specifically so it's directly unit-testable without needing real
    ctypes/Win32 calls (which don't exist outside Windows at all --
    ctypes.windll simply isn't there to mock cheaply). Absolute
    coordinates for SendInput are normalized to 0..65535 across the
    virtual screen, NOT raw pixels. The +1 nudge matches Microsoft's
    own documented rounding behavior for this API: plain truncating
    division can land one pixel short of the intended target at the
    high end of the range, and this is the standard correction for
    it."""
    norm_x = int((x - left) * 65536 / width)
    norm_y = int((y - top) * 65536 / height)
    if x > left:
        norm_x += 1
    if y > top:
        norm_y += 1
    return norm_x, norm_y


def set_mouse_position(x: int, y: int) -> bool:
    """Moves the cursor to (x, y) via SendInput instead of
    SetCursorPos -- see this module's own docstring for why. Returns
    True if the injection call was made; False if this isn't Windows,
    the virtual screen size couldn't be determined, or the call itself
    failed for any reason -- callers should fall back to pynput's own
    mouse.position setter in that case (see player.py's _move_mouse),
    not treat False as fatal."""
    if not is_available():
        return False
    screen = _get_virtual_screen()
    if screen is None:
        return False
    left, top, width, height = screen

    try:
        import ctypes
        from pynput._util.win32 import INPUT, INPUT_union, MOUSEINPUT, SendInput
    except Exception:
        return False

    norm_x, norm_y = _normalize_absolute_coordinates(x, y, left, top, width, height)

    try:
        inp = INPUT(
            type=INPUT.MOUSE,
            value=INPUT_union(
                mi=MOUSEINPUT(
                    dx=norm_x, dy=norm_y, mouseData=0,
                    dwFlags=MOUSEINPUT.MOVE | MOUSEINPUT.ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
                    time=0, dwExtraInfo=None,
                )
            ),
        )
        SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    except Exception:
        return False
    return True


def _top_level_window_at(user32, wintypes, x: int, y: int):
    """WindowFromPoint + climb-to-root-ancestor -- pulled out here
    since get_window_state_at/set_window_state below need the exact
    same thing. Returns the HWND, or None if nothing is at that point."""
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    if not hwnd:
        return None
    GA_ROOT = 2
    root_hwnd = user32.GetAncestor(hwnd, GA_ROOT)
    return root_hwnd if root_hwnd else hwnd


def _make_window_state_structures(ctypes_mod, wintypes):
    """Defines the two Win32 structs get_window_state_at/
    set_window_state need that ctypes.wintypes doesn't already
    provide (RECT is already there; WINDOWPLACEMENT and MONITORINFO
    aren't) -- built fresh from a passed-in `ctypes` module rather
    than a module-level class, matching this file's own established
    discipline of never touching ctypes at all outside a function body
    that's already confirmed is_available() (see this module's own
    docstring on why: ctypes.windll doesn't exist on any non-Windows
    platform, so nothing Windows-specific can safely live at import
    time). Returns (WINDOWPLACEMENT, MONITORINFO) classes."""

    class WINDOWPLACEMENT(ctypes_mod.Structure):
        _fields_ = [
            ("length", wintypes.UINT),
            ("flags", wintypes.UINT),
            ("showCmd", wintypes.UINT),
            ("ptMinPosition", wintypes.POINT),
            ("ptMaxPosition", wintypes.POINT),
            ("rcNormalPosition", wintypes.RECT),
        ]

    class MONITORINFO(ctypes_mod.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    return WINDOWPLACEMENT, MONITORINFO


# showCmd values used by GetWindowPlacement/SetWindowPlacement -- see
# Microsoft's own SW_* constants (these three are the ones this
# module's own "normal"/"minimized"/"maximized" vocabulary maps onto;
# the rest of SW_* concerns visibility/activation nuances this project
# has no use for).
_SW_SHOWNORMAL = 1
_SW_SHOWMINIMIZED = 2
_SW_SHOWMAXIMIZED = 3
_SW_RESTORE = 9


def _visual_state_name(show_cmd: int) -> str:
    if show_cmd == _SW_SHOWMINIMIZED:
        return "minimized"
    if show_cmd == _SW_SHOWMAXIMIZED:
        return "maximized"
    return "normal"


def _monitor_signature_for_hwnd(user32, wintypes, ctypes_mod, hwnd) -> Optional[list]:
    """[width, height, offset_x, offset_y] of whichever monitor `hwnd`
    is currently on -- see events.py's own WindowState docstring for
    why this identifies a monitor by geometry rather than an OS-
    assigned index. MonitorFromWindow + GetMonitorInfo already report
    rcMonitor in the same virtual-desktop-relative-to-primary
    coordinate space set_mouse_position's own SendInput normalization
    uses (see that function's own _get_virtual_screen), so no
    additional coordinate translation is needed here."""
    try:
        MONITOR_DEFAULTTONEAREST = 2
        hmonitor = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not hmonitor:
            return None
        _WINDOWPLACEMENT, MONITORINFO = _make_window_state_structures(ctypes_mod, wintypes)
        info = MONITORINFO()
        info.cbSize = ctypes_mod.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(hmonitor, ctypes_mod.byref(info)):
            return None
        r = info.rcMonitor
        return [r.right - r.left, r.bottom - r.top, r.left, r.top]
    except Exception:
        return None


def get_window_state_at(x: int, y: int):
    """Reads the current position/size/state of the top-level window
    at screen position (x, y) -- the read side of set_window_state
    below, and also what a drift check compares a recording's saved
    WindowState against at replay time. Returns a
    memory_asst.events.WindowState, or None if this isn't Windows, no
    window is found at that point, or the Win32 calls fail for any
    reason -- callers must treat None as "couldn't determine this,"
    never as "the window is in some particular state."

    GetWindowRect (used for the "normal" case) already reports screen-
    absolute coordinates directly, unlike Linux's parent-relative
    get_geometry() (see linux_input.py's own translate_coords dance
    for why that one needs an extra step this one doesn't). For a
    maximized/minimized window, GetWindowRect reports the current
    (e.g. full-screen) bounds rather than the "restored" size someone
    would actually want back on de-maximizing -- WINDOWPLACEMENT's own
    rcNormalPosition is what's used for those cases instead, since
    it's specifically documented to hold the restored-size geometry
    even while the window is currently shown some other way."""
    if not is_available():
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32

        hwnd = _top_level_window_at(user32, wintypes, x, y)
        if not hwnd:
            return None

        WINDOWPLACEMENT, _MONITORINFO = _make_window_state_structures(ctypes, wintypes)
        placement = WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(WINDOWPLACEMENT)
        if not user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
            return None
        visual_state = _visual_state_name(placement.showCmd)

        if visual_state == "normal":
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return None
        else:
            rect = placement.rcNormalPosition

        monitor_sig = _monitor_signature_for_hwnd(user32, wintypes, ctypes, hwnd)
    except Exception:
        return None

    from .events import WindowState
    return WindowState(
        x=rect.left, y=rect.top,
        width=rect.right - rect.left, height=rect.bottom - rect.top,
        window_state=visual_state, monitor_signature=monitor_sig,
    )


def set_window_state(x: int, y: int, state) -> Optional[bool]:
    """Restores the top-level window at screen position (x, y) to the
    given memory_asst.events.WindowState -- position, size, and
    minimized/maximized/normal state. x, y here are the CURRENT
    on-screen point used to locate which window to act on (typically
    the position an element/click was recorded at) -- not the target
    state's own x/y, which is what the window gets moved TO. See
    linux_input.py's own set_window_state for the X11 counterpart and
    the same True/False/None return contract this mirrors exactly.

    Position/size (when the target state is "normal") is applied via
    SetWindowPos with SWP_NOZORDER|SWP_NOACTIVATE -- explicitly asked
    NOT to also raise/activate the window or change its stacking
    order, since restoring geometry is a separate concern from window
    focus, and conflating the two here would mean this function has a
    confusing, undocumented side effect on focus. Minimized/
    maximized/normal state itself is applied via ShowWindow, which
    Microsoft's own docs note is the more broadly-compatible way to
    change show state than SetWindowPlacement for this specific
    purpose (some window classes/older apps don't respond correctly
    to SetWindowPlacement's own SW_* request, but essentially
    universally respond to ShowWindow)."""
    if not is_available():
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32

        hwnd = _top_level_window_at(user32, wintypes, x, y)
        if not hwnd:
            return None

        WINDOWPLACEMENT, _MONITORINFO = _make_window_state_structures(ctypes, wintypes)
        placement = WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(WINDOWPLACEMENT)
        if not user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
            return None
        current_visual = _visual_state_name(placement.showCmd)

        current_rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(current_rect))

        changed = False
        target_state = getattr(state, "window_state", "normal") or "normal"

        # Position/size -- see this function's own docstring for why
        # SWP_NOZORDER|SWP_NOACTIVATE, and why this is skipped
        # entirely for a window about to be maximized (the OS
        # overrides any explicit geometry immediately) or minimized
        # (no meaningful visible geometry to set).
        if target_state == "normal" and state.width > 0 and state.height > 0:
            geometry_differs = (
                (state.x, state.y, state.width, state.height)
                != (current_rect.left, current_rect.top,
                    current_rect.right - current_rect.left,
                    current_rect.bottom - current_rect.top)
            )
            if geometry_differs:
                SWP_NOZORDER = 0x0004
                SWP_NOACTIVATE = 0x0010
                user32.SetWindowPos(
                    hwnd, None, state.x, state.y, state.width, state.height,
                    SWP_NOZORDER | SWP_NOACTIVATE,
                )
                changed = True

        if target_state != current_visual:
            SW_MAP = {
                "minimized": _SW_SHOWMINIMIZED,
                "maximized": _SW_SHOWMAXIMIZED,
                "normal": _SW_RESTORE,
            }
            user32.ShowWindow(hwnd, SW_MAP.get(target_state, _SW_RESTORE))
            changed = True
    except Exception:
        return None
    return changed


def is_own_window_at(x: int, y: int) -> bool:
    """True if the top-level window at screen position (x, y) belongs
    to THIS process (os.getpid()) -- used by recorder.py to exclude
    clicks/drags/scrolls on the app's own UI from being
    recorded at all, regardless of which section is currently showing.
    See this module's own broader docstring for why this is a real,
    separate concern from window-state restoration: without it, clicking the
    on-screen Stop/Cancel button (or anything else in the app's own
    window) during an active recording gets captured as a real step
    in the saved task, the same way the recorded Stop *hotkey*'s own
    keystrokes already needed special stripping to avoid.

    Always returns False (i.e. "not mine, go ahead and record it")
    on any failure or uncertainty -- not Windows, no window at that
    point, the process-ID lookup itself failing -- deliberately
    erring toward recording a legitimate event over silently dropping
    one; a rare false negative here just means one stray click makes
    it into a recording the way it always used to, which is a far
    smaller problem than a real event going missing because this
    guessed wrong."""
    if not is_available():
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32

        hwnd = _top_level_window_at(user32, wintypes, x, y)
        if not hwnd:
            return False
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()
    except Exception:
        return False


def is_own_window_focused() -> bool:
    """Keyboard-event counterpart to is_own_window_at above -- a
    keystroke has no click position to look a window up by, so this
    checks whichever window currently has OS focus instead (the
    window keystrokes actually go to). Same always-False-on-
    uncertainty contract, same reasoning."""
    if not is_available():
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()
    except Exception:
        return False
