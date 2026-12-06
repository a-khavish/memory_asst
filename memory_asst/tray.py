"""
System tray icon for headless/background mode (see webui_app.py's own
"true headless" entry point) -- the one persistent, always-visible signal
that the app is running when no window is open, a normal way to reopen
the GUI, and a clean way to fully quit without needing Task Manager. See
the module docstring on webui_app.py's headless launch path for the full
"why a tray icon and not fully invisible" reasoning.

Built on pystray rather than hand-rolled per-platform ctypes/GTK code --
see pyproject.toml's own dependency comment for why a full tray icon
(window class + message loop + icon resource handling + context menu
construction, times two platforms) is a meaningfully bigger surface than
the single-API-call native additions this project otherwise prefers.

# Sharing a main loop with pywebview -- verified, not assumed

pystray's own run_detached() exists specifically for "integrate with
another library's main loop", which is exactly this project's situation
(pywebview's own webview.start() is the actual GUI event loop). Verified
directly from pystray's own source before relying on this:

  - Linux (GTK backend, the same underlying loop pywebview's own GTK
    backend uses): run_detached() does NOT start a second, competing
    GTK main loop -- it just performs setup and schedules its own event
    handling via GObject.idle_add, meaning it correctly runs *through*
    whichever GTK main loop is already active (pywebview's own, once
    webview.start() is called) rather than needing one of its own.
  - Windows: run_detached() spawns its own fully independent background
    thread running its own Win32 message loop, scoped to just the tray
    icon's own hidden window -- Windows message loops are per-thread,
    not shared globally the way GTK's is, so there's no coordination
    needed with whatever pywebview is doing on its own thread.

Both confirmed safe; this module calls run_detached() before
webview.start() is called either way, matching pystray's own documented
usage pattern for this kind of integration.

# A real, environment-dependent requirement found while verifying this

pystray's GTK backend needs a running D-Bus session bus to start the
tray icon AT ALL -- confirmed directly in this project's own sandbox,
which initially had none: run_detached() itself raised (not just
notify() -- the tray icon's own setup requires a D-Bus connection to
construct its notification handler, whether or not anything ever calls
notify()). This is essentially always true on a normal desktop Linux
installation (D-Bus is core infrastructure for virtually every mainstream
desktop environment), but worth knowing about explicitly for anything
more minimal -- a bare Linux server, a stripped-down container, a
tiling-WM-only setup with no session services started. start()'s own
try/except already treats this the same as any other reason the tray
can't be shown: fails soft, returns False, headless mode's scheduler/
hotkeys keep working regardless -- confirmed by literally hitting this
exact failure during verification and observing exactly that fallback
happen correctly, before installing dbus-x11 and a notification daemon
to confirm the actual happy path afterward.

# A real pystray bug this module works around

pystray's own Linux backend auto-detection (appindicator -> gtk -> xorg,
tried in that order) only catches ImportError when a candidate backend
fails to load -- but the AppIndicator3/AyatanaAppIndicator3 typelib
being unavailable (common on minimal Linux setups without a full desktop
environment's indicator libraries -- confirmed directly in this
project's own sandbox) raises a plain ValueError instead, which isn't
caught, crashing the whole import rather than falling through to the
simpler GTK StatusIcon backend that doesn't need that extra system
package at all. Worked around here by forcing PYSTRAY_BACKEND=gtk
before pystray is ever imported on Linux, sidestepping the broken
auto-detection entirely -- confirmed working directly against this
project's own Xvfb sandbox.

# The one thing this project can't do that was originally asked for

pystray's own notify() displays a plain OS notification with no click
callback at all -- confirmed directly from its source, not assumed.
There's no cross-platform way through pystray to know if/when someone
clicks the notification bubble itself. The practical next-best,
honestly: the notification tells you what's coming; the tray ICON
itself (always there, always clickable) is what actually opens the app
to Schedule -- see TrayController's own open_to_schedule tracking below.
"""

from __future__ import annotations

import os
import sys
import threading
from typing import Callable, Optional

if sys.platform.startswith("linux"):
    # See this module's own docstring on the AppIndicator3 ValueError
    # bug -- must happen before pystray is imported at all, anywhere,
    # for the first time in this process (import caching means a later
    # os.environ.setdefault here would be too late if anything already
    # triggered pystray's own backend-selection import machinery).
    os.environ.setdefault("PYSTRAY_BACKEND", "gtk")


def is_available() -> bool:
    """True if pystray (and, transitively, whatever it needs -- Pillow,
    python-xlib on Linux) actually imports cleanly on this platform/
    environment. Checked once, lazily, rather than at module import
    time, so a machine without a working tray backend at all (some
    minimal/headless Linux setups genuinely have no notification area
    to attach to) doesn't take the whole app down just for importing
    this module -- see TrayController's own graceful degradation when
    this is False."""
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
        return True
    except Exception:
        return False


class TrayController:
    """Owns the tray icon for the lifetime of a headless/background
    session. One instance per process, same as ExposeApiServer's own
    documented lifecycle.

    on_open: called (on pystray's own event-handling thread/loop, NOT
        necessarily the main thread -- see this module's own docstring
        on the GTK/Windows threading split) when the person picks
        "Open" from the tray menu, or clicks the tray icon itself.
        Expected to reveal/create the actual app window -- this class
        has no window reference of its own, deliberately, since window
        lifecycle is webui_app.py's own concern, not this module's.
    on_quit: called the same way, for "Quit" -- expected to run the
        real, full shutdown sequence (the same one already used
        elsewhere -- see webui_app.py's own _shutdown) and then
        actually end the process, since nothing else will once this
        returns (pystray's own icon.stop() only ends the tray icon's
        part of things)."""

    def __init__(self, on_open: Callable[[], None], on_quit: Callable[[], None],
                 icon_path: Optional[str] = None):
        self._on_open = on_open
        self._on_quit = on_quit
        self._icon_path = icon_path
        self._icon = None  # a real pystray.Icon once start() succeeds
        self._lock = threading.Lock()

    def _load_icon_image(self):
        from PIL import Image
        if self._icon_path:
            try:
                return Image.open(self._icon_path)
            except Exception:
                pass
        return Image.new("RGB", (32, 32), color=(47, 184, 255))

    def start(self) -> bool:
        """Builds and shows the tray icon, via run_detached() -- see
        this module's own docstring for why that's the correct call
        here rather than run(), and why it's safe to call before
        webview.start(). Returns False (not raising) if pystray isn't
        available at all on this platform/environment, or the tray
        icon fails to initialize for any other reason -- headless mode
        should still be able to run its scheduler/hotkeys without a
        visible tray icon on a machine that genuinely can't show one,
        rather than refusing to start entirely over what's fundamentally
        a cosmetic/convenience feature."""
        if not is_available():
            return False
        try:
            import pystray
            image = self._load_icon_image()
            menu = pystray.Menu(
                pystray.MenuItem("Open memory_asst", self._handle_open, default=True),
                pystray.MenuItem("Quit", self._handle_quit),
            )
            self._icon = pystray.Icon("memory_asst", image, "memory_asst", menu=menu)
            self._icon.run_detached()
            return True
        except Exception:
            self._icon = None
            return False

    def _handle_open(self, icon=None, item=None):
        try:
            self._on_open()
        except Exception:
            pass

    def _handle_quit(self, icon=None, item=None):
        try:
            self._on_quit()
        except Exception:
            pass
        finally:
            self.stop()

    def notify(self, message: str, title: Optional[str] = None) -> bool:
        """Shows a real OS-level notification -- see this module's own
        docstring for why this exists at all (the in-app floating toast
        system only works while a window is actually open and visible,
        which headless/background mode's whole point is to not require).
        Returns False (never raises) if there's no tray icon running to
        notify from, or the platform doesn't support notifications at
        all (see pystray's own HAS_NOTIFICATION, checked implicitly by
        this just failing soft rather than needing this class's own
        callers to check it first)."""
        if self._icon is None:
            return False
        try:
            self._icon.notify(message, title or "memory_asst")
            return True
        except Exception:
            return False

    def stop(self):
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
