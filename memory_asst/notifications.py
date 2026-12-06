"""
Unified notification system for "anything long-running unattended" --
a scheduled task/queue run in particular, where nobody may be looking
at a screen when it starts, finishes, or fails. Two channels, both
optional and independently configurable:

- An OS-level desktop notification, via tray.py's own TrayController
  (built on pystray -- see that module's own docstring for the full
  "why pystray, why run_detached, what platforms/environments this
  actually works on" reasoning; this module doesn't duplicate any of
  that, it just calls TrayController.notify()). Deliberately NOT a
  separate plyer/notify-send integration -- TrayController already
  covers this, and per this feature's own scoping, no effort goes into
  chasing platform parity beyond what pystray already provides.
- An optional webhook: a plain JSON POST to a user-configured URL, via
  urllib (stdlib) rather than adding `requests` as a new dependency --
  see pyproject.toml's own dependency list, which doesn't currently
  include it.

Settings (enable_desktop, webhook_url, per-event-type toggles,
lead_time_seconds for the two "about to..." events) are persisted via
ui_settings.py -- the same generic per-user settings store Screen IR's
own floater-collapse state uses -- under one key, "notifications", as
a single dict value.

# Event types

"about_to_start" / "about_to_end": fired lead_time_seconds before a
scheduled item is due to start/reach its stop deadline -- see
webui_app.py's own _schedule_worker (about_to_start) and
_run_scheduled_item (about_to_end, timed off item["stop_at"]) for
where these are actually fired from.
"started": the item has just begun running.
"completed": the run finished without error (a task/queue's own step
failures, e.g. a Screen IR step timing out, are NOT failures of this
kind -- see notify's own docstring for that distinction).
"failed": the run raised/couldn't even start (a Task.load failure, an
unhandled exception during playback) -- genuinely didn't complete,
as opposed to completing but with some steps individually reporting
their own outcome.

This module is deliberately tray-agnostic (it doesn't own or import a
TrayController itself) -- the caller (webui_app.py, which already owns
the one TrayController instance for the process) passes its own tray
object in. Every function here fails soft: a broken webhook URL, a
network error, a tray that isn't running -- none of it ever raises out
to the caller, matching every other "diagnostics/notification, not
correctness-critical" fail-safe pattern already used throughout this
codebase (see e.g. match_history.py's own module docstring).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from . import ui_settings

_SETTINGS_KEY = "notifications"

# The Account section's own master on/off switch -- separate from (and
# checked before) everything else in this module. Stored as its own
# top-level ui_settings key rather than folded into _SETTINGS_KEY's
# dict so the two save flows (Account's single checkbox vs Settings'
# full detailed form) never have to read-modify-write the same value
# and risk clobbering each other. Missing/unset => True (enabled) --
# see notify()'s own use of this, and get_notifications_master_enabled
# in webui_app.py's Api class, which reads the same key/default.
MASTER_ENABLED_KEY = "notifications_master_enabled"

EVENT_TYPES = ("about_to_start", "started", "about_to_end", "completed", "failed")

# Which event types are on by default -- per this feature's own spec,
# start/complete/fail are the events someone running something
# unattended most wants to know about; the two "about to..." events
# are opt-in (they need a meaningful lead_time_seconds to be useful at
# all, and default to off rather than guessing a lead time nobody
# asked for).
_DEFAULT_EVENTS_ENABLED = {
    "about_to_start": False,
    "started": True,
    "about_to_end": False,
    "completed": True,
    "failed": True,
}

_DEFAULT_LEAD_TIME_SECONDS = 30


def _default_settings() -> Dict[str, Any]:
    return {
        "desktopEnabled": True,
        "webhookUrl": "",
        "eventsEnabled": dict(_DEFAULT_EVENTS_ENABLED),
        "leadTimeSeconds": _DEFAULT_LEAD_TIME_SECONDS,
    }


def load_settings() -> Dict[str, Any]:
    """Always returns a complete, valid settings dict -- missing/
    corrupt/partial stored data falls back to defaults field-by-field,
    same "never propagate a bad/missing value" contract as every other
    settings module in this project (see background_settings.py's own
    load_settings)."""
    stored = ui_settings.get(_SETTINGS_KEY, {})
    if not isinstance(stored, dict):
        stored = {}
    settings = _default_settings()
    settings["desktopEnabled"] = bool(stored.get("desktopEnabled", settings["desktopEnabled"]))
    settings["webhookUrl"] = str(stored.get("webhookUrl") or "")
    events = stored.get("eventsEnabled")
    if isinstance(events, dict):
        for key in EVENT_TYPES:
            if key in events:
                settings["eventsEnabled"][key] = bool(events[key])
    try:
        lead = int(stored.get("leadTimeSeconds", settings["leadTimeSeconds"]))
        settings["leadTimeSeconds"] = max(0, lead)
    except (TypeError, ValueError):
        pass
    return settings


def save_settings(desktop_enabled: bool, webhook_url: str,
                   events_enabled: Dict[str, bool], lead_time_seconds: int) -> Dict[str, Any]:
    """Validates and persists a complete settings update in one call
    (rather than several partial setters) -- simplest match for how
    the Settings UI's own form actually submits this (one save button,
    every field at once). Returns the settings actually saved (post-
    validation), same "hand back what really took effect" contract
    save_playback_settings's own callers already rely on."""
    webhook_url = (webhook_url or "").strip()
    # Was previously accepted (and silently saved) with no format check at
    # all -- a typo'd or scheme-less URL ("example.com/hook") would save
    # as "ok" and then just silently never fire at send time (_post_webhook
    # below fails soft by design, since a broken webhook must never take
    # down whatever real event triggered it) with nothing ever telling the
    # user their webhook was wrong. Catching the obviously-malformed case
    # here, at save time -- while there's still a UI in front of a person
    # who can fix it -- is the only point in this whole path where a clear
    # error is actually possible.
    if webhook_url and not (webhook_url.startswith("http://") or webhook_url.startswith("https://")):
        raise ValueError("Webhook URL must start with http:// or https://.")
    settings = {
        "desktopEnabled": bool(desktop_enabled),
        "webhookUrl": webhook_url,
        "eventsEnabled": {k: bool(events_enabled.get(k, _DEFAULT_EVENTS_ENABLED[k])) for k in EVENT_TYPES},
        "leadTimeSeconds": max(0, int(lead_time_seconds) if str(lead_time_seconds).strip() else _DEFAULT_LEAD_TIME_SECONDS),
    }
    ui_settings.set(_SETTINGS_KEY, settings)
    return settings


_EVENT_MESSAGES = {
    "about_to_start": "'{name}' is about to start.",
    "started": "'{name}' has started.",
    "about_to_end": "'{name}' is about to end.",
    "completed": "'{name}' completed successfully.",
    "failed": "'{name}' failed.",
}


def notify(tray_controller, event_type: str, task_name: str,
           details: Optional[Dict[str, Any]] = None,
           message_override: Optional[str] = None) -> Dict[str, Any]:
    """The one entry point every real call site uses. Checks the
    Account section's own master on/off switch (MASTER_ENABLED_KEY)
    FIRST -- if that's off, this is a complete no-op regardless of any
    other setting below, which keeps that gate in exactly one place
    rather than scattered across every call site. Otherwise dispatches
    to whichever of the two channels are currently enabled (both
    settings-level -- desktopEnabled/webhookUrl -- AND per-event-type,
    via eventsEnabled). `tray_controller` is whatever the caller's own
    TrayController instance is (or None -- e.g. background/tray mode
    was never enabled this session) -- see this module's own docstring
    for why this module doesn't own one itself.

    Never raises -- both channels already fail soft internally, and
    this function itself never lets an unexpected event_type or a
    malformed details dict escape either, since a broken notification
    attempt must never take down whatever real work triggered it (a
    scheduled task run, in every actual call site today).

    Returns a small result dict -- {"fired": bool, "webhook_attempted":
    bool, "webhook_ok": Optional[bool]} -- so a caller that wants to
    surface a failed webhook delivery in the Activity Log (see
    webui_app.py's own call sites) can tell that happened without this
    module taking on a dependency of its own on activity_log.py.
    "webhook_ok" is None when no webhook was configured/enabled for
    this event (nothing to report), True/False otherwise. This never
    changes whether/how the notification itself is sent -- purely an
    added return value for the caller's own logging.

    `message_override` lets a caller replace the generic per-event-type
    sentence in _EVENT_MESSAGES with something more specific -- the
    motivating case is webui_app.py's own scheduler reporting a run
    that was skipped or aborted because the OS session was locked: a
    plain "'{name}' failed." gives no indication THAT'S what happened,
    which is exactly the ambiguity this whole feature exists to avoid
    (see webui_app.py's own _schedule_worker/_run_scheduled_item). Still
    gated by the exact same eventsEnabled/master-switch checks as any
    other call under that same event_type -- this only changes the
    wording of what gets sent, never whether it's sent at all."""
    result = {"fired": False, "webhook_attempted": False, "webhook_ok": None}
    try:
        if not bool(ui_settings.get(MASTER_ENABLED_KEY, True)):
            return result
        settings = load_settings()
        if not settings["eventsEnabled"].get(event_type, False):
            return result
        result["fired"] = True
        message = message_override or _EVENT_MESSAGES.get(
            event_type, "{name}: " + event_type).format(name=task_name)

        if settings["desktopEnabled"] and tray_controller is not None:
            try:
                tray_controller.notify(message, title="memory_asst")
            except Exception:
                pass

        webhook_url = settings["webhookUrl"]
        if webhook_url:
            result["webhook_attempted"] = True
            result["webhook_ok"] = _post_webhook(webhook_url, event_type, task_name, details)
    except Exception:
        pass
    return result


def _post_webhook(url: str, event_type: str, task_name: str,
                   details: Optional[Dict[str, Any]]) -> bool:
    """POSTs a plain JSON payload to `url` -- {event_type, task_name,
    timestamp, details}. Returns True/False for whether the request
    itself completed without error (a non-2xx response from the
    receiving end is NOT treated as this function's own failure -- the
    request reached its destination, whatever that endpoint chose to
    do with it isn't this module's concern); never raises regardless
    -- same fail-safe contract as everything else in this module. A
    short (5s) timeout, since this must never let a slow/unreachable
    webhook URL stall whatever real event triggered it."""
    payload = json.dumps({
        "event_type": event_type,
        "task_name": task_name,
        "timestamp": time.time(),
        "details": details or {},
    }).encode("utf-8")
    try:
        req = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5):
            pass
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False
