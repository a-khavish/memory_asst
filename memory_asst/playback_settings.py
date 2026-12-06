"""
User-configurable playback tuning: how long the cursor pauses after
moving somewhere new before the click/scroll/drag actually happens
(``settle_ms``), and how fast a task replays relative to how it was
recorded (``speed``).

Both used to be fixed constants baked into Player's own defaults
(move_settle_seconds=0.03, speed=1.0 -- see player.py) with no way for
a person to change either one short of editing the source. That 30ms
settle in particular is applied once per *event*, not once per click --
a plain click is a press ClickEvent and a release ClickEvent, so a
task made of many quick clicks pays it twice per click by default,
and there was never a dial to turn it down (for someone replaying
against fast, native apps that don't need the wait at all) or up (for
someone replaying against a slow-loading web page that does).

Same persisted-JSON-file shape as expose_api.py's own settings module
(SETTINGS_PATH / _default_settings() / load_settings() / save_settings())
-- deliberately mirrored rather than invented fresh, so anyone already
familiar with that module recognizes this one immediately.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Tuple

SETTINGS_PATH = Path.home() / ".memory_asst" / "playback_settings.json"

# Matches Player.__init__'s own current default (move_settle_seconds=0.03)
# exactly, so a fresh install behaves identically to before this setting
# existed -- this file only changes behavior once a person actually opens
# Play's settings and picks something else.
DEFAULT_SETTLE_MS = 30
DEFAULT_SPEED = 1.0

# A hard ceiling, not a suggestion: unlike speed (which usefully spans a
# wide range for both slowing down flaky pages and speeding through long
# tasks), the settle delay is a UI-affordance wait, not a task duration --
# nothing legitimate needs more than a couple hundred milliseconds of
# "let the page notice the cursor arrived," and without a ceiling a stray
# huge number pasted into the field could make playback appear to hang.
MIN_SETTLE_MS = 0
MAX_SETTLE_MS = 500

# 0.1x (very slow, for a fragile/slow-loading target) through 5x (fast,
# for a long task the user already trusts) -- generous on both ends
# without allowing 0 or negative, which would collapse every recorded
# gap to instant and defeat the entire point of timed replay.
MIN_SPEED = 0.1
MAX_SPEED = 5.0

# Shown in the Play screen as quick-pick buttons alongside the free-entry
# field, covering the presets called out when this feature was designed:
# Fast (0ms, native apps that don't need the wait), Normal (30ms, today's
# default, safest for web pages), Careful (80ms, slow/janky pages).
SETTLE_PRESETS_MS = [0, 30, 80]

# Same idea for speed -- 0.5x/1x/1.5x/2x covers the common cases without
# forcing everyone through the free-entry field for the ordinary ones.
SPEED_PRESETS = [0.5, 1.0, 1.5, 2.0]


def _default_settings() -> dict:
    return {"settle_ms": DEFAULT_SETTLE_MS, "speed": DEFAULT_SPEED, "verify_focus": False,
            "restore_window_state": False}


def load_settings() -> dict:
    """Always returns a complete, valid {settle_ms, speed, verify_focus,
    restore_window_state} dict -- missing/corrupt file, missing keys,
    or an out-of-range/malformed stored value all fall back to that
    field's own default rather than propagating a bad value into an
    actual playback session."""
    settings = _default_settings()
    if not SETTINGS_PATH.is_file():
        return settings
    try:
        data = json.loads(SETTINGS_PATH.read_text())
    except (OSError, ValueError):
        return settings

    settle_ms = data.get("settle_ms", DEFAULT_SETTLE_MS)
    if isinstance(settle_ms, (int, float)) and MIN_SETTLE_MS <= settle_ms <= MAX_SETTLE_MS:
        settings["settle_ms"] = settle_ms

    speed = data.get("speed", DEFAULT_SPEED)
    if isinstance(speed, (int, float)) and MIN_SPEED <= speed <= MAX_SPEED:
        settings["speed"] = speed

    settings["verify_focus"] = bool(data.get("verify_focus", False))
    # Off by default, same reasoning as verify_focus just above --
    # see player.py's own Player.__init__ docstring on
    # restore_window_state for the full "why off by default" (this
    # changes playback's default behavior for existing users only if
    # they explicitly turn it on).
    settings["restore_window_state"] = bool(data.get("restore_window_state", False))

    return settings


def validate_settle_ms(value) -> Tuple[bool, str]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False, "Click delay must be a number."
    if not (MIN_SETTLE_MS <= v <= MAX_SETTLE_MS):
        return False, f"Click delay must be between {MIN_SETTLE_MS} and {MAX_SETTLE_MS} ms."
    return True, ""


def validate_speed(value) -> Tuple[bool, str]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False, "Playback speed must be a number."
    if not (MIN_SPEED <= v <= MAX_SPEED):
        return False, f"Playback speed must be between {MIN_SPEED}x and {MAX_SPEED}x."
    return True, ""


def save_settings(settle_ms, speed, verify_focus: bool = False,
                   restore_window_state: bool = False) -> Tuple[bool, str, dict]:
    """Returns (ok, error, settings). On error, settings is whatever
    was already on disk (or the defaults), unchanged -- same
    all-or-nothing shape as expose_api.py's save_settings."""
    ok, err = validate_settle_ms(settle_ms)
    if not ok:
        return False, err, load_settings()
    ok, err = validate_speed(speed)
    if not ok:
        return False, err, load_settings()

    settings = {"settle_ms": float(settle_ms), "speed": float(speed),
                "verify_focus": bool(verify_focus),
                "restore_window_state": bool(restore_window_state)}
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2))
    return True, "", settings


def reset_settings() -> dict:
    settings = _default_settings()
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2))
    return settings
