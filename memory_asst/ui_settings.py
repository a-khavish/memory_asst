"""
Small, generic per-user UI preference store -- a plain JSON dict of
arbitrary key -> value pairs persisted at ~/.memory_asst/ui_settings.json,
for UI state that's genuinely just "remember what this person left this
control set to" and doesn't deserve its own dedicated module the way
playback_settings.py/background_settings.py's own more structured,
validated settings do (a fixed set of specifically-typed fields, each
with its own real validation rules).

Deliberately unstructured/unvalidated by design: a caller asks for
get(key, default) and gets back exactly what was last set() for that
key (or default if never set/corrupted), no schema enforced here. The
first user: Screen IR's per-panel floater-collapsed state (see
screen_ir_window.html's initFloaterPanels), one boolean per panel id,
which would be a lot of near-identical dedicated fields in a
playback_settings.py-style module for very little benefit over just
keying by panel id here. Any future "remember this UI toggle across
restarts" need can reuse this same store instead of growing a new
tiny settings module per feature.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SETTINGS_PATH = Path.home() / ".memory_asst" / "ui_settings.json"


def _load_all() -> dict:
    if not SETTINGS_PATH.is_file():
        return {}
    try:
        data = json.loads(SETTINGS_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def get(key: str, default: Any = None) -> Any:
    return _load_all().get(key, default)


def get_all() -> dict:
    return _load_all()


def set(key: str, value: Any) -> bool:
    """Returns True on success, False if the write itself failed
    (disk full, permissions, ...) -- never raises; a failed write here
    should degrade to "the preference just doesn't stick this time",
    not break whatever UI action triggered it."""
    try:
        settings = _load_all()
        settings[key] = value
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(settings, indent=2, default=str))
        return True
    except OSError:
        return False
