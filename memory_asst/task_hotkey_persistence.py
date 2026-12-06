"""
Persists the "Task Hotkeys" feature's own registry: which recorded task
or saved queue (if any) each user-typed global hotkey combo is bound to,
so pressing that combo from anywhere immediately starts playing it (see
webui_app.py's own _start_task_via_hotkey/_start_queue_via_hotkey for
the actual trigger plumbing this registry feeds).

This is a SEPARATE, conceptually distinct store from hotkeys.py's own
~/.memory_asst/config.json -- that file holds the app's 14 fixed,
built-in action hotkeys (Record, Play, Stop, ...), each identified by a
hardcoded action key that already exists whether or not a person ever
customizes it. This registry is the opposite shape: it starts out
completely empty (most tasks/queues have no hotkey at all), and grows
one entry at a time as a person opts specific tasks/queues into a
hotkey of their own -- closer in spirit to schedule_persistence.py's
own small, structurally-simple JSON store than to hotkeys.py's fixed
per-action schema, which is why this follows THAT module's own
load/save defensive-parsing style rather than hotkeys.py's.

# Shape on disk

    {
      "<task-or-queue-path>": {"kind": "task" | "queue", "combo": "<ctrl>+<alt>+<shift>+w"},
      ...
    }

The key is the SAME identifier Schedule's own scheduled items already
use for a task/queue (see _discover_recorded_tasks'/_discover_saved_
queues' own "path" field, and _schedule_worker's item["path"]): a
recorded task's task.json file path, or a saved queue's own folder
path, both as plain strings. Deliberately NOT the task/queue's
*name* -- a name can be freely changed (Manage's own Rename button) or
duplicated, while the on-disk path is stable for as long as that
folder exists, exactly the same reasoning Schedule already relies on
for its own persisted items. "combo" is stored in the exact same
pynput GlobalHotKeys format ("<ctrl>+<alt>+<shift>+w") hotkeys.py's own
parse_user_combo produces and _start_hotkey_listener's own hotkey_map
already expects -- so a task/queue hotkey can be merged directly into
that same hotkey_map with no extra translation step, and the exact
same format_hotkey_for_display() used everywhere else in the app can
render it back for display.

# Defensive loading

Exactly the same "never let one corrupt/missing file crash the app"
contract schedule_persistence.py's own load_scheduled_items follows:
a missing file, a file that isn't valid JSON, a top-level value that
isn't a dict, or an individual entry that's missing "kind"/"combo" or
has a "kind" other than "task"/"queue" -- none of these ever raise.
The whole file failing to parse returns an empty registry (nothing
assigned); one bad entry inside an otherwise-valid file is simply
skipped, exactly like schedule_persistence.py's own _deserialize_item
returning None for one malformed scheduled item without discarding
every other, valid one alongside it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict

TASK_HOTKEYS_DIR = Path.home() / ".memory_asst"
TASK_HOTKEYS_PATH = TASK_HOTKEYS_DIR / "task_hotkeys.json"

_VALID_KINDS = ("task", "queue")


def _deserialize_entry(raw) -> "dict | None":
    """Returns a clean {"kind": ..., "combo": ...} dict, or None if
    `raw` can't be safely reconstructed as one -- see this module's
    own docstring on why one bad entry must never take the rest of
    the registry down with it."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    combo = raw.get("combo")
    if kind not in _VALID_KINDS:
        return None
    if not isinstance(combo, str) or not combo:
        return None
    return {"kind": kind, "combo": combo}


def load_task_hotkeys() -> Dict[str, dict]:
    """Loads whatever was last saved. Returns an empty dict if the
    file doesn't exist, is corrupted beyond recovery, or every single
    entry in it turned out to be malformed -- never raises. Mirrors
    schedule_persistence.py's own load_scheduled_items in spirit
    (same defensive shape), just with no stale-time/catch-up handling
    to do -- a hotkey assignment has no notion of "the moment it was
    due" the way a scheduled item's start_at does, so there's nothing
    here to reconcile against the current time on load."""
    if not TASK_HOTKEYS_PATH.is_file():
        return {}
    try:
        raw = json.loads(TASK_HOTKEYS_PATH.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, dict] = {}
    for identifier, entry in raw.items():
        if not isinstance(identifier, str) or not identifier:
            continue
        cleaned = _deserialize_entry(entry)
        if cleaned is not None:
            result[identifier] = cleaned
    return result


def save_task_hotkeys(assignments: Dict[str, dict]) -> None:
    """Overwrites the whole file with the current registry -- same
    "simpler and safer than incremental patching, and this data is
    small enough that rewriting it all every time costs nothing
    meaningful" reasoning as schedule_persistence.py's own
    save_scheduled_items. Fails silently on any OSError, for the
    identical reason that module gives: a failed save here means the
    NEXT restart won't remember this particular change, not that the
    running app should crash or the in-memory registry should stop
    working for the rest of this session."""
    try:
        TASK_HOTKEYS_DIR.mkdir(parents=True, exist_ok=True)
        # Re-run every entry through _deserialize_entry on the way OUT
        # too, not just on load -- guards against a caller accidentally
        # handing this something with extra/malformed fields (e.g. a
        # stray "name" key some earlier draft of this code path might
        # have attached) ever reaching disk in a shape a FUTURE load
        # wouldn't recognize.
        clean = {}
        for identifier, entry in assignments.items():
            cleaned = _deserialize_entry(entry)
            if cleaned is not None:
                clean[identifier] = cleaned
        TASK_HOTKEYS_PATH.write_text(json.dumps(clean, indent=2))
    except OSError:
        pass


def clear_task_hotkeys() -> None:
    """Removes the persisted file entirely -- used when the in-memory
    registry empties out (every assignment reset/removed), so a stale
    file from an earlier session doesn't linger on disk. Mirrors
    schedule_persistence.py's own clear_scheduled_items."""
    try:
        TASK_HOTKEYS_PATH.unlink(missing_ok=True)
    except OSError:
        pass
