"""
Linux-only: brings the top-level window at a screen position to the
foreground. Used by set_window_state below to de-iconify a minimized
window (activating it is the standard way to un-minimize on X11 --
see that function's own docstring for why there's no separate
"un-minimize" request needed beyond this).

Deliberately window-level only, not element-level: unlike Windows
(which has UI Automation's ElementFromPoint + SetFocus, giving
precise control-level focus), this project's own accessibility layer
for Linux (context.py's get_context_at) is explicitly documented as
not yet implemented for element-at-point lookups -- AT-SPI has no
direct equivalent of ElementFromPoint in its stable API, and a real
implementation would mean walking the whole accessible tree and
hit-testing each component's extents by hand. Window-level focus is
the honest, achievable scope for this pass, matching that same
existing documented limitation rather than pretending otherwise.

Uses the EWMH _NET_ACTIVE_WINDOW convention -- the same standard,
window-manager-agnostic mechanism tools like `wmctrl` use to request
window activation -- rather than a raw XSetInputFocus call alone,
since most modern Linux window managers enforce their own focus-
stealing prevention the same way Windows does, and a plain
XSetInputFocus from a background process is just as unreliable there
as a plain SetForegroundWindow is on Windows for the same reason.
"""

from __future__ import annotations

import os
import sys
from typing import Optional

_available: Optional[bool] = None
_display = None  # cached Xlib.display.Display(), opened lazily


def is_available() -> bool:
    global _available
    if _available is None:
        _available = sys.platform.startswith("linux")
    return _available


def _get_display():
    global _display
    if _display is not None:
        return _display
    try:
        import Xlib.display
        _display = Xlib.display.Display()
    except Exception:
        return None
    return _display


def _window_at_point(display, x, y):
    """Finds the topmost real application window (per EWMH's own
    _NET_CLIENT_LIST_STACKING -- bottom-to-top order, so the LAST
    match found as we walk it is the topmost one) whose bounding box
    contains screen point (x, y). Deliberately doesn't use
    query_pointer() for this -- that reports where the cursor
    *physically* is right now, not an arbitrary (x, y) the caller
    supplies, and this needs to work for whatever position a caller
    asks about regardless of where the real cursor happens
    to be at the exact instant this runs. Falls back to
    _NET_CLIENT_LIST (not guaranteed to be in stacking order, but
    still far better than nothing) if the window manager doesn't
    support the stacking-order variant. Returns None if neither
    property is available (a non-EWMH-compliant window manager, or no
    window manager running at all) or nothing matches."""
    root = display.screen().root
    import Xlib.X

    window_ids = None
    for atom_name in ("_NET_CLIENT_LIST_STACKING", "_NET_CLIENT_LIST"):
        atom = display.intern_atom(atom_name)
        prop = root.get_full_property(atom, Xlib.X.AnyPropertyType)
        if prop and prop.value:
            window_ids = list(prop.value)
            break
    if not window_ids:
        return None

    match = None
    for wid in window_ids:
        try:
            win = display.create_resource_object("window", wid)
            geom = win.get_geometry()
            # Translates (0, 0) in `win`'s own coordinate space into
            # root's coordinate space, giving win's absolute on-screen
            # position -- get_geometry()'s own x/y are relative to
            # win's immediate parent (often a window-manager-added
            # frame, not the screen), so they can't be compared
            # against a screen point directly without this.
            abs_pos = root.translate_coords(win, 0, 0)
            if (abs_pos.x <= x < abs_pos.x + geom.width
                    and abs_pos.y <= y < abs_pos.y + geom.height):
                match = win  # keep going -- a later (more topmost) match wins
        except Exception:
            continue
    return match


def focus_window_at(x: int, y: int) -> Optional[bool]:
    """Brings the top-level window at screen position (x, y) to the
    foreground. Returns:
      - True if a focus CHANGE was just requested (the target window
        was NOT already the active one) -- callers should give the
        target a moment to actually process becoming focused before
        sending anything that depends on it.
      - False if the target window was ALREADY the active one --
        nothing changed, no extra wait needed.
      - None if this isn't Linux, or the X11 calls themselves failed
        (no X server, no EWMH-compliant window manager running, or
        the window/display lookups failed) -- callers should treat
        this exactly like False (no wait), not as an error.

    See this module's own docstring for the full "why" and why this
    is window-level only, not element-level."""
    if not is_available():
        return None
    display = _get_display()
    if display is None:
        return None

    try:
        import Xlib.X
        import Xlib.protocol.event

        root = display.screen().root

        toplevel = _window_at_point(display, x, y)
        if toplevel is None:
            return None

        net_active_window = display.intern_atom("_NET_ACTIVE_WINDOW")
        active_prop = root.get_full_property(net_active_window, Xlib.X.AnyPropertyType)
        currently_active_id = active_prop.value[0] if active_prop and active_prop.value else None
        if currently_active_id == toplevel.id:
            return False  # already focused -- nothing changed, no wait needed

        # EWMH _NET_ACTIVE_WINDOW client message -- the standard,
        # window-manager-agnostic "please activate this window"
        # request (source indicator 1 = "sent by an application", 2 =
        # "sent by a pager/task-switcher-like tool"; 2 is used here
        # since that's a closer match to what this app is doing --
        # switching to a specific window on the user's behalf, not
        # that window raising itself).
        event = Xlib.protocol.event.ClientMessage(
            window=toplevel,
            client_type=net_active_window,
            data=(32, [2, Xlib.X.CurrentTime, 0, 0, 0]),
        )
        mask = (Xlib.X.SubstructureRedirectMask | Xlib.X.SubstructureNotifyMask)
        root.send_event(event, event_mask=mask)

        # Also ask directly -- redundant with the EWMH request above on
        # a fully-compliant window manager, but a real, if smaller,
        # safety net on anything that only partially implements EWMH.
        try:
            toplevel.set_input_focus(Xlib.X.RevertToParent, Xlib.X.CurrentTime)
        except Exception:
            pass

        display.sync()
    except Exception:
        return None
    return True


def _get_monitors(display):
    """Returns a list of (x, y, width, height) tuples, one per
    connected monitor, via the RandR extension -- used to build a
    window's monitor_signature (see events.py's own WindowState
    docstring for why by-geometry, not by-index). Falls back to
    treating the whole screen as a single monitor if RandR isn't
    available or reports nothing (some minimal/virtual X servers,
    including this project's own Xvfb-based test environment, don't
    implement RandR's monitor-listing request at all)."""
    try:
        reply = display.screen().root.xrandr_get_monitors(is_active=True)
        monitors = [(m.x, m.y, m.width_in_pixels, m.height_in_pixels)
                    for m in reply.monitors]
        if monitors:
            return monitors
    except Exception:
        pass
    screen = display.screen()
    return [(0, 0, screen.width_in_pixels, screen.height_in_pixels)]


def _monitor_signature_for_window(display, x: int, y: int, width: int, height: int):
    """Finds which monitor's bounds contain the window's center point
    and returns that monitor's own [width, height, offset_x, offset_y]
    signature -- see events.py's own WindowState docstring for the
    full "why identify a monitor by geometry, not index" reasoning.
    RandR already reports monitor positions in screen-absolute
    coordinates directly (unlike Windows' virtual-desktop-relative-to-
    primary convention -- see win32_input.py's own equivalent), so
    offset_x/offset_y here are just each monitor's own on-screen
    position, not relative to anything else."""
    monitors = _get_monitors(display)
    if not monitors:
        return None
    cx, cy = x + width // 2, y + height // 2
    for mx, my, mw, mh in monitors:
        if mx <= cx < mx + mw and my <= cy < my + mh:
            return [mw, mh, mx, my]
    # Window's center isn't inside any known monitor (off-screen, or a
    # stale/inconsistent geometry query) -- the first monitor is a
    # reasonable default rather than returning nothing at all.
    mx, my, mw, mh = monitors[0]
    return [mw, mh, mx, my]


def _read_window_geometry(display, window):
    """(x, y, width, height) in screen-absolute coordinates -- see
    _window_at_point's own comment on why translate_coords is needed
    (get_geometry()'s own x/y are relative to the window's immediate
    parent, often a window-manager-added frame, not the screen)."""
    root = display.screen().root
    geom = window.get_geometry()
    abs_pos = root.translate_coords(window, 0, 0)
    return abs_pos.x, abs_pos.y, geom.width, geom.height


def _read_window_visual_state(display, window) -> str:
    """"normal" | "minimized" | "maximized" -- read from the window's
    own _NET_WM_STATE property, the standard EWMH mechanism for a
    window manager to report a window's current state. Maximized
    means the WM reports BOTH the horizontal and vertical maximized
    atoms (a window can technically be maximized on only one axis,
    but this project treats that as "normal" rather than adding a
    fourth state nothing else here would know what to do with).
    _NET_WM_STATE_HIDDEN is EWMH's own documented signal for
    "minimized" in modern window managers -- preferred here over the
    older ICCCM WM_STATE property, which not every EWMH-focused
    window manager keeps updated."""
    try:
        import Xlib.X
        net_wm_state = display.intern_atom("_NET_WM_STATE")
        prop = window.get_full_property(net_wm_state, Xlib.X.AnyPropertyType)
        if not prop or not prop.value:
            return "normal"
        state_atoms = set(prop.value)
        hidden = display.intern_atom("_NET_WM_STATE_HIDDEN")
        max_horz = display.intern_atom("_NET_WM_STATE_MAXIMIZED_HORZ")
        max_vert = display.intern_atom("_NET_WM_STATE_MAXIMIZED_VERT")
        if hidden in state_atoms:
            return "minimized"
        if max_horz in state_atoms and max_vert in state_atoms:
            return "maximized"
        return "normal"
    except Exception:
        return "normal"


def get_window_info_at(x: int, y: int) -> Optional[dict]:
    """Best-effort app name, window title, and current WindowState for
    the top-level window at screen position (x, y) -- what
    context.py's own Linux ElementContext capture uses, since this
    project's Linux accessibility layer has no element-at-point
    lookup yet (see context.py's own _get_context_linux docstring for
    that documented gap). This is deliberately window-level, not
    element-level -- app_name/window_title/geometry/state, no
    element_name/element_role -- giving Linux recordings real,
    genuinely useful context (previously: none at all, always None)
    even before AT-SPI element resolution exists.

    Returns None under the same conditions get_window_state_at
    does (not Linux, no window at that point, X11 calls failed) --
    never partially-filled with some fields present and others
    silently wrong.

    app_name comes from WM_CLASS's own second component (the
    conventional "instance, class" pair every ICCCM-compliant
    application sets -- the class name, e.g. "Firefox", is
    consistently more human-readable than the instance name, which is
    often a lowercase binary name like "firefox"). window_title
    prefers _NET_WM_NAME (EWMH, UTF-8, what modern apps actually set)
    and falls back to the older ICCCM WM_NAME if that's not present."""
    if not is_available():
        return None
    display = _get_display()
    if display is None:
        return None
    try:
        import Xlib.X

        window = _window_at_point(display, x, y)
        if window is None:
            return None

        app_name = None
        wm_class = window.get_wm_class()
        if wm_class:
            # get_wm_class() -> (instance_name, class_name); class_name
            # is the conventionally human-readable one -- see this
            # function's own docstring.
            app_name = wm_class[1] if len(wm_class) > 1 else wm_class[0]

        window_title = None
        net_wm_name = display.intern_atom("_NET_WM_NAME")
        utf8_string = display.intern_atom("UTF8_STRING")
        prop = window.get_full_property(net_wm_name, utf8_string)
        if prop and prop.value:
            raw = prop.value
            window_title = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        if not window_title:
            window_title = window.get_wm_name()

        wx, wy, width, height = _read_window_geometry(display, window)
        visual_state = _read_window_visual_state(display, window)
        monitor_sig = _monitor_signature_for_window(display, wx, wy, width, height)
    except Exception:
        return None

    from .events import WindowState
    return {
        "app_name": app_name,
        "window_title": window_title,
        "window_state": WindowState(x=wx, y=wy, width=width, height=height,
                                     window_state=visual_state, monitor_signature=monitor_sig),
    }


def get_window_state_at(x: int, y: int):
    """Reads the current position/size/state of the top-level window
    at screen position (x, y) -- the read side of set_window_state
    below, and also what a drift check compares a recording's saved
    WindowState against at replay time. Returns a
    memory_asst.events.WindowState, or None if this isn't Linux, no
    window is found at that point, or the X11 calls fail for any
    reason -- callers must treat None as "couldn't determine this,"
    never as "the window is in some particular state." """
    if not is_available():
        return None
    display = _get_display()
    if display is None:
        return None
    try:
        window = _window_at_point(display, x, y)
        if window is None:
            return None
        wx, wy, width, height = _read_window_geometry(display, window)
        visual_state = _read_window_visual_state(display, window)
        monitor_sig = _monitor_signature_for_window(display, wx, wy, width, height)
    except Exception:
        return None

    from .events import WindowState
    return WindowState(x=wx, y=wy, width=width, height=height,
                        window_state=visual_state, monitor_signature=monitor_sig)


def set_window_state(x: int, y: int, state) -> Optional[bool]:
    """Restores the top-level window at screen position (x, y) to the
    given memory_asst.events.WindowState -- position, size, and
    minimized/maximized/normal state, in that order (position/size
    are applied first since setting explicit geometry on an already-
    maximized window is contradictory; the maximize/minimize request
    is what actually takes effect visually once applied after). x, y
    here are the CURRENT on-screen point used to locate which window
    to act on (typically the position an element/click was recorded
    at) -- not the target state's own x/y, which is what the window
    gets moved TO.

    Returns True if a real change was requested, False if the window
    was already in the requested state (nothing needed changing), None
    if this isn't Linux, no window was found, or the request failed
    for any reason -- callers should treat None exactly like False
    (no-op), not as an error worth surfacing on its own; a subsequent
    get_window_state_at + comparison is what actually detects and
    reports drift, not this function's own return value.

    Minimizing uses the ICCCM WM_CHANGE_STATE client message (the
    standard request-to-iconify mechanism -- there's no EWMH
    equivalent request, only a state atom for OBSERVING that a window
    is minimized, see _read_window_visual_state above). Restoring
    from minimized reuses this module's own focus_window_at: EWMH's
    _NET_ACTIVE_WINDOW is documented to also un-minimize a window as
    part of activating it, so a separate de-iconify request isn't
    needed. Maximizing/un-maximizing uses the standard _NET_WM_STATE
    ADD/REMOVE client message, the same mechanism focus_window_at uses
    for _NET_ACTIVE_WINDOW, just against a different property."""
    if not is_available():
        return None
    display = _get_display()
    if display is None:
        return None
    try:
        import Xlib.X
        import Xlib.protocol.event

        window = _window_at_point(display, x, y)
        if window is None:
            return None
        root = display.screen().root

        current_x, current_y, current_w, current_h = _read_window_geometry(display, window)
        current_visual = _read_window_visual_state(display, window)

        changed = False
        target_state = getattr(state, "window_state", "normal") or "normal"

        # Position/size -- applied before the maximize/minimize request
        # below, and only meaningful for a window that's ending up
        # "normal": moving/resizing a window that's about to be
        # maximized is pointless (the WM overrides it immediately), and
        # a minimized window has no visible geometry to set at all.
        if target_state == "normal":
            geometry_differs = (
                (state.x, state.y, state.width, state.height)
                != (current_x, current_y, current_w, current_h)
            )
            if geometry_differs and state.width > 0 and state.height > 0:
                # EWMH _NET_MOVERESIZE_WINDOW, not a raw ConfigureWindow
                # request -- confirmed necessary by a real end-to-end
                # run: a plain configure() left window position
                # consistently off by roughly a title-bar's height,
                # because different window managers don't agree on
                # whether a raw ConfigureRequest's coordinates describe
                # the client area or the decorated frame. _NET_MOVE
                # RESIZE_WINDOW exists specifically to remove that
                # ambiguity -- StaticGravity (10) in the gravity field
                # tells the WM explicitly "this position is for the
                # window's own top-left corner, independent of
                # whatever decoration you add around it," which is
                # exactly the pixel-accurate placement restoration
                # needs.
                net_moveresize = display.intern_atom("_NET_MOVERESIZE_WINDOW")
                STATIC_GRAVITY = 10
                SOURCE_INDICATION = 1  # "sent by a normal application"
                X_VALUE = 1 << 8
                Y_VALUE = 1 << 9
                WIDTH_VALUE = 1 << 10
                HEIGHT_VALUE = 1 << 11
                flags = (STATIC_GRAVITY | (SOURCE_INDICATION << 12)
                          | X_VALUE | Y_VALUE | WIDTH_VALUE | HEIGHT_VALUE)
                event = Xlib.protocol.event.ClientMessage(
                    window=window, client_type=net_moveresize,
                    data=(32, [flags, state.x, state.y, state.width, state.height]),
                )
                root.send_event(
                    event, event_mask=(Xlib.X.SubstructureRedirectMask
                                        | Xlib.X.SubstructureNotifyMask))
                changed = True

        if target_state != current_visual:
            if target_state == "maximized":
                net_wm_state = display.intern_atom("_NET_WM_STATE")
                max_horz = display.intern_atom("_NET_WM_STATE_MAXIMIZED_HORZ")
                max_vert = display.intern_atom("_NET_WM_STATE_MAXIMIZED_VERT")
                _NET_WM_STATE_ADD = 1
                event = Xlib.protocol.event.ClientMessage(
                    window=window, client_type=net_wm_state,
                    data=(32, [_NET_WM_STATE_ADD, max_horz, max_vert, 1, 0]),
                )
                root.send_event(
                    event, event_mask=(Xlib.X.SubstructureRedirectMask
                                        | Xlib.X.SubstructureNotifyMask))
                changed = True
            elif target_state == "minimized":
                wm_change_state = display.intern_atom("WM_CHANGE_STATE")
                _ICONIC_STATE = 3
                event = Xlib.protocol.event.ClientMessage(
                    window=window, client_type=wm_change_state,
                    data=(32, [_ICONIC_STATE, 0, 0, 0, 0]),
                )
                root.send_event(
                    event, event_mask=(Xlib.X.SubstructureRedirectMask
                                        | Xlib.X.SubstructureNotifyMask))
                changed = True
            elif target_state == "normal" and current_visual == "maximized":
                net_wm_state = display.intern_atom("_NET_WM_STATE")
                max_horz = display.intern_atom("_NET_WM_STATE_MAXIMIZED_HORZ")
                max_vert = display.intern_atom("_NET_WM_STATE_MAXIMIZED_VERT")
                _NET_WM_STATE_REMOVE = 0
                event = Xlib.protocol.event.ClientMessage(
                    window=window, client_type=net_wm_state,
                    data=(32, [_NET_WM_STATE_REMOVE, max_horz, max_vert, 1, 0]),
                )
                root.send_event(
                    event, event_mask=(Xlib.X.SubstructureRedirectMask
                                        | Xlib.X.SubstructureNotifyMask))
                changed = True
            elif target_state == "normal" and current_visual == "minimized":
                # De-iconify via activation -- see this function's own
                # docstring for why there's no separate request needed.
                focus_window_at(x, y)
                changed = True

        display.sync()
    except Exception:
        return None
    return changed


def _window_pid(display, window) -> Optional[int]:
    """Reads the standard _NET_WM_PID property -- the EWMH-documented
    way a compliant application declares which process actually owns
    a given window. Returns None if the property isn't set (some
    non-EWMH-compliant or override-redirect windows don't set it) or
    the read fails for any reason."""
    try:
        import Xlib.X
        net_wm_pid = display.intern_atom("_NET_WM_PID")
        prop = window.get_full_property(net_wm_pid, Xlib.X.AnyPropertyType)
        if prop and prop.value:
            return int(prop.value[0])
    except Exception:
        pass
    return None


def is_own_window_at(x: int, y: int) -> bool:
    """True if the top-level window at screen position (x, y) belongs
    to THIS process (os.getpid()) -- see win32_input.py's own
    is_own_window_at for the full "why" (excluding clicks/drags/
    scrolls on the app's own UI from being recorded at all,
    regardless of which section is showing). Same always-False-on-
    uncertainty contract and reasoning as that function -- a rare
    false negative here (recording one stray click that should've been
    excluded) is
    a far smaller problem than a real event silently going missing
    because this guessed wrong."""
    if not is_available():
        return False
    display = _get_display()
    if display is None:
        return False
    try:
        window = _window_at_point(display, x, y)
        if window is None:
            return False
        pid = _window_pid(display, window)
        return pid is not None and pid == os.getpid()
    except Exception:
        return False


def is_own_window_focused() -> bool:
    """Keyboard-event counterpart to is_own_window_at above -- a
    keystroke has no click position to look a window up by, so this
    checks whichever window currently has EWMH's own
    _NET_ACTIVE_WINDOW instead (the same property focus_window_at
    already reads elsewhere in this module). Same always-False-on-
    uncertainty contract, same reasoning."""
    if not is_available():
        return False
    display = _get_display()
    if display is None:
        return False
    try:
        import Xlib.X
        root = display.screen().root
        net_active_window = display.intern_atom("_NET_ACTIVE_WINDOW")
        active_prop = root.get_full_property(net_active_window, Xlib.X.AnyPropertyType)
        if not active_prop or not active_prop.value:
            return False
        active_id = active_prop.value[0]
        if not active_id:
            return False
        window = display.create_resource_object("window", active_id)
        pid = _window_pid(display, window)
        return pid is not None and pid == os.getpid()
    except Exception:
        return False
