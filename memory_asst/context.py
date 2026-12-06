"""
Platform accessibility layer.

Provides a single function, `get_context_at(x, y)`, that asks the OS
"what UI element is at this screen point?" and returns an ElementContext.

This module deliberately isolates all platform-specific imports so the
rest of the package never has to know whether it's running on Windows,
macOS, or Linux, and so it degrades gracefully (returns None / empty
context) anywhere the accessibility layer isn't available or isn't
permitted -- e.g. headless CI, a locked-down sandbox, or a user who
hasn't granted accessibility permissions yet.
"""

from __future__ import annotations

import platform
import sys
from typing import Optional

from .events import ElementContext

_SYSTEM = platform.system()  # "Windows" | "Darwin" | "Linux"


def _get_context_windows(x: int, y: int) -> Optional[ElementContext]:
    try:
        import uiautomation as auto  # type: ignore
    except ImportError:
        return None
    try:
        control = auto.ControlFromPoint(x, y)
        if control is None:
            return None
        window = control.GetTopLevelControl() if hasattr(control, "GetTopLevelControl") else None
        rect = control.BoundingRectangle
        box = [rect.left, rect.top, rect.right, rect.bottom] if rect else None
        # Reuses win32_input's own get_window_state_at rather than
        # pulling position/size/state from this same UI Automation
        # Control object a second, different way (WindowPattern's own
        # WindowVisualState + BoundingRectangle) -- deliberately: this
        # exact function is also what a later drift check re-reads a
        # window's *current* state with (see player.py's own restore/
        # detect logic), and using one single measurement path for
        # both "what was recorded" and "what's true now" means the two
        # can never disagree about a window's state just because two
        # different APIs happened to report it slightly differently.
        from . import win32_input as _win32_input
        window_state = _win32_input.get_window_state_at(x, y)
        return ElementContext(
            app_name=getattr(window, "Name", None) if window else None,
            window_title=getattr(window, "Name", None) if window else None,
            element_name=getattr(control, "Name", None),
            element_role=getattr(control, "ControlTypeName", None),
            automation_id=getattr(control, "AutomationId", None),
            bounding_box=box,
            window_state=window_state,
        )
    except Exception:
        # Accessibility calls are inherently flaky (element can vanish
        # mid-query); never let this crash a recording session.
        return None


def _get_context_macos(x: int, y: int) -> Optional[ElementContext]:
    try:
        from ApplicationServices import (  # type: ignore
            AXUIElementCreateSystemWide,
            AXUIElementCopyElementAtPosition,
            AXUIElementCopyAttributeValue,
        )
    except ImportError:
        return None
    try:
        system_wide = AXUIElementCreateSystemWide()
        err, element = AXUIElementCopyElementAtPosition(system_wide, x, y, None)
        if err != 0 or element is None:
            return None

        def _attr(el, name):
            e, val = AXUIElementCopyAttributeValue(el, name, None)
            return val if e == 0 else None

        return ElementContext(
            app_name=_attr(element, "AXRoleDescription"),
            window_title=_attr(element, "AXTitle"),
            element_name=_attr(element, "AXDescription") or _attr(element, "AXTitle"),
            element_role=_attr(element, "AXRole"),
            automation_id=None,
            bounding_box=None,
        )
    except Exception:
        return None


def _get_context_linux(x: int, y: int) -> Optional[ElementContext]:
    """Window-level only, not element-level -- see linux_input.py's
    own get_window_info_at docstring for the full "why": this
    project's AT-SPI element-at-point lookup remains a documented,
    unimplemented gap (there's no direct equivalent of Windows'
    ElementFromPoint in AT-SPI's stable API). Previously this function
    unconditionally returned None -- every Linux recording had zero
    context at all, not even a window title. This gives Linux
    recordings real app_name/window_title/window_state, matching
    Windows' own context capture at the window level, while
    element_name/element_role/automation_id stay unset until AT-SPI
    element resolution is built."""
    from . import linux_input
    info = linux_input.get_window_info_at(x, y)
    if info is None:
        return None
    return ElementContext(
        app_name=info.get("app_name"),
        window_title=info.get("window_title"),
        element_name=None,
        element_role=None,
        automation_id=None,
        bounding_box=None,
        window_state=info.get("window_state"),
    )


def get_context_at(x: int, y: int) -> Optional[ElementContext]:
    """Best-effort semantic lookup for the UI element at (x, y).

    Returns None if the accessibility layer is unavailable, not
    permitted, or the lookup fails for any reason. Callers must treat
    None as "fall back to raw coordinates," never as an error.
    """
    if _SYSTEM == "Windows":
        return _get_context_windows(x, y)
    if _SYSTEM == "Darwin":
        return _get_context_macos(x, y)
    if _SYSTEM == "Linux":
        return _get_context_linux(x, y)
    return None


def accessibility_available() -> bool:
    """Cheap check so the Recorder can warn the user once at startup
    instead of silently producing context-free recordings."""
    if _SYSTEM == "Windows":
        try:
            import uiautomation  # noqa: F401
            return True
        except ImportError:
            return False
    if _SYSTEM == "Darwin":
        try:
            import ApplicationServices  # noqa: F401
            return True
        except ImportError:
            return False
    if _SYSTEM == "Linux":
        # Checks for an actually-reachable X server (via linux_input's
        # own cached Display connection), not just "is this Linux" --
        # unlike the Windows/macOS branches above (where the library
        # import itself is the only real precondition), a missing X
        # server -- headless CI, an unreachable/misconfigured DISPLAY
        # -- is the far more likely reason this would be unavailable
        # on Linux specifically, and "the import succeeded" wouldn't
        # have caught that.
        from . import linux_input
        return linux_input._get_display() is not None
    return False


def is_own_window_at(x: int, y: int) -> bool:
    """True if the top-level window at screen position (x, y) belongs
    to this app's own process -- see win32_input.py/linux_input.py's
    own is_own_window_at for the full reasoning (excluding clicks on
    the app's own UI from being recorded). A no-op (always False) on
    macOS or any platform without a real implementation here yet --
    see this module's own pattern elsewhere for that being the
    deliberate, safe default (never treat "can't determine" as "must
    be mine")."""
    if _SYSTEM == "Windows":
        from . import win32_input
        return win32_input.is_own_window_at(x, y)
    if _SYSTEM == "Linux":
        from . import linux_input
        return linux_input.is_own_window_at(x, y)
    return False


def is_own_window_focused() -> bool:
    """Keyboard-event counterpart to is_own_window_at above -- see
    that function's own docstring."""
    if _SYSTEM == "Windows":
        from . import win32_input
        return win32_input.is_own_window_focused()
    if _SYSTEM == "Linux":
        from . import linux_input
        return linux_input.is_own_window_focused()
    return False
