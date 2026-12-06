"""
User-configurable background operation: whether closing the main window
should hide it behind a tray icon (and keep the scheduler/hotkey listener
running) instead of fully quitting, and whether the app should launch
automatically when the OS starts.

Deliberately ONE setting controls both, not two independently-toggled
ones: launching automatically at startup with no way to keep running in
the background afterward defeats its own purpose (a scheduled task due
an hour after login would have nothing left running to fire it, the
moment someone closes the window they just saw appear) -- and enabling
background/tray mode without also being able to launch at startup is a
much smaller win (still requires a person to manually launch it after
every reboot for "survives a reboot" to actually mean anything). Tying
them together removes a configuration state (tray on, autostart off, or
the reverse) that would always be a mistake to actually be in.

Same persisted-JSON-file shape as playback_settings.py's own module
(SETTINGS_PATH / _default_settings() / load_settings() / save_settings())
-- deliberately mirrored rather than invented fresh.

Off by default -- same reasoning as every other new-behavior toggle
already in this project (see player.py's own verify_focus/
restore_window_state): a tool that can survive a reboot and keep running
unattended is a real, deliberate step up in what it can do without
anyone watching, and that should be something a person turns on
knowingly, not a default a fresh install quietly opts them into.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Tuple

SETTINGS_PATH = Path.home() / ".memory_asst" / "background_settings.json"


def _default_settings() -> dict:
    return {"enabled": False}


def load_settings() -> dict:
    """Always returns a complete, valid {enabled} dict -- missing/
    corrupt file, or a missing/malformed key, falls back to the
    default rather than propagating a bad value."""
    settings = _default_settings()
    if not SETTINGS_PATH.is_file():
        return settings
    try:
        data = json.loads(SETTINGS_PATH.read_text())
    except (OSError, ValueError):
        return settings
    settings["enabled"] = bool(data.get("enabled", False))
    return settings


def save_settings(enabled: bool) -> Tuple[bool, str, dict]:
    """Returns (ok, error, settings). Saving the setting itself can't
    really fail validation (it's just a bool) -- the (ok, error) shape
    is kept anyway, matching playback_settings.py's own save_settings,
    so callers don't need two different response shapes depending on
    which settings module they're talking to. The actual OS-level
    autostart registration (adding/removing the Windows Registry Run
    key or the Linux .desktop file -- see autostart.py) is a SEPARATE
    step, deliberately not done by this function: this module only
    ever persists the person's own stated preference; autostart.py is
    what actually acts on it, and webui_app.py is what calls both
    together (see save_background_settings)."""
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        settings = {"enabled": bool(enabled)}
        SETTINGS_PATH.write_text(json.dumps(settings, indent=2))
        return True, "", settings
    except OSError as e:
        return False, f"Could not save: {e}", load_settings()
