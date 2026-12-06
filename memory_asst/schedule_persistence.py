"""
Persists Schedule's own _scheduled_items list to disk, so scheduled runs
survive the app being closed and reopened -- previously purely in-memory,
lost on every restart, which made "survives a reboot" impossible no matter
how the app itself gets relaunched (see tray.py/autostart.py for the other
half of that: actually getting the process running again in the first
place).

Written on every structural change (an item added, cancelled, or removed
after finishing) -- not on every 1-second countdown-display tick the
schedule worker already pushes to the UI, which would be needless disk
I/O for data that hasn't actually changed.

# Handling items whose start time has already passed by the time they're
# loaded back in

A one-time scheduled item recorded as still "waiting" (or a stale
"running", left over from the app being closed or crashing mid-run --
there's no way to know if that automation is still safely mid-flight or
was cut off partway through, so it's never assumed to still be happening)
does NOT get silently fired the moment the app restarts, even if its
start time has already passed. The environment on this launch could be
completely different from what the schedule was set up for -- windows
rearranged, apps closed, hours or days having passed -- and blindly
replaying mouse/keyboard input the instant the app happens to relaunch,
with no one necessarily watching, is a real safety concern, not just a
correctness one. Instead, anything whose window has already fully passed
is marked "missed" and left for the person to see and decide what to do
with (re-schedule it, or not) -- never auto-fired, never silently
dropped either.

# The same situation for a RECURRING item

A recurring item's own underlying series is still perfectly valid even
if one -- or several -- of its individual occurrences happened to fall
while the app was closed; what's stale is only that one date, not the
whole rule. Rather than the one-shot "missed" treatment above, a
recurring item whose current occurrence has passed gets fast-forwarded
(see _fast_forward_recurring_item) through its own recurrence rule,
occurrence by occurrence, exactly as if each skipped one had actually
run and finished normally, until it lands on a real future date -- the
same one-step-at-a-time advance webui_app.py's own
_advance_or_remove_finished_item already does while the app is running,
just applied however many times are needed to catch up. If the
recurrence itself would have ended somewhere in that gap (an
occurrence-count or end-date limit reached), the item is dropped
entirely on load, the same "it's actually finished" outcome a live
schedule reaches on its own -- not left behind as a dead, never-running
row.

# Telling "the window simply passed" apart from "this was actually
# interrupted mid-run"

Both a one-shot item whose window passed while the app was simply
closed, and one still marked "running" on disk (meaning something
ungraceful -- almost always a crash or power loss, since a normal exit
updates this status before the process actually goes away) happened to
end at the exact moment this item was executing, get downgraded to the
same "missed" status here (see the previous section for why neither is
ever silently resumed). But they are NOT the same situation from a
person's point of view: one is "nothing happened while nobody was
running the app", the other is "something was actively in progress and
got cut off without finishing". load_scheduled_items() tags the
"running" case with missed_reason="interrupted_mid_run" on the item
itself (mirroring webui_app.py's own missed_reason="session_locked",
set for the different-but-related "session was locked" case) and on
its own catchup entry (see _last_catchup below), so both the Schedule
table and the Logs screen can show genuinely distinct wording for it
instead of the same generic "missed" text either situation would
otherwise get. A RECURRING item found "running" gets the identical
tag on ITS OWN catch-up entry too, even though the item itself is
fast-forwarded (not marked "missed") -- the recurrence rule as a whole
is still fine, but the one occurrence that was actually cut off still
deserves the distinct wording, not the generic "one or more occurrences
were skipped" text an ordinary window-passed catch-up gets.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional

SCHEDULE_DIR = Path.home() / ".memory_asst"
SCHEDULE_PATH = SCHEDULE_DIR / "scheduled_items.json"

# What load_scheduled_items() found it had to catch up on during its
# most recent call -- a plain module-level list rather than an extra
# return value, so every existing call site (and every existing test)
# keeps working unchanged against the plain List[dict] this has always
# returned. webui_app.py's own Api.__init__ reads this right after
# calling load_scheduled_items(), once self._log (ActivityLog) actually
# exists -- which it doesn't yet at the point load_scheduled_items()
# itself is called during __init__ -- to log one entry per item this
# module had to mark "missed" or fast-forward past a gap, giving the
# "runs unattended" use case real visibility into what happened while
# nobody was watching. Each entry is {"kind": "missed"|"caught_up",
# "name": str}. Cleared by pop_last_catchup(), not by this module
# itself on the next load -- a caller that never asks for it (e.g. a
# test) simply leaves it to be overwritten by the next load, never
# accumulating unbounded since there's always at most one pending
# batch.
_last_catchup: List[dict] = []


def pop_last_catchup() -> List[dict]:
    """Returns (and clears) whatever load_scheduled_items() most
    recently found it had to catch up on. See _last_catchup's own
    comment for why this exists as a separate function rather than a
    second return value."""
    global _last_catchup
    items, _last_catchup = _last_catchup, []
    return items


def _serialize_item(item: dict) -> dict:
    """dict -> JSON-safe dict -- datetime fields become ISO strings,
    everything else is already plain JSON-safe types (str/int/None).
    Mirrors the exact same isoformat()/fromisoformat() round-trip the
    saved-queue manifest already uses for its own start/stop dates.
    recurrence's own end_date (a plain date, not a datetime -- see
    recurrence.py) gets the same treatment, one level down."""
    out = dict(item)
    if isinstance(out.get("start_at"), datetime):
        out["start_at"] = out["start_at"].isoformat()
    if isinstance(out.get("stop_at"), datetime):
        out["stop_at"] = out["stop_at"].isoformat()
    recurrence = out.get("recurrence")
    if recurrence:
        recurrence = dict(recurrence)
        if isinstance(recurrence.get("end_date"), date):
            recurrence["end_date"] = recurrence["end_date"].isoformat()
        if isinstance(recurrence.get("anchor_date"), date):
            recurrence["anchor_date"] = recurrence["anchor_date"].isoformat()
        if recurrence.get("excluded_dates"):
            # A set of date objects -- JSON has no native set type, so
            # this becomes a plain sorted list of ISO date strings
            # (sorted purely for a stable, diffable file on disk, not
            # because order matters to anything that reads it back).
            recurrence["excluded_dates"] = sorted(d.isoformat() for d in recurrence["excluded_dates"])
        out["recurrence"] = recurrence
    return out


def _deserialize_item(raw: dict) -> Optional[dict]:
    """The inverse of _serialize_item. Returns None (skip this item
    entirely) if it's missing a required field or malformed in a way
    that can't be safely reconstructed -- one corrupted entry in the
    file must never prevent every other, otherwise-valid item from
    loading."""
    try:
        item = dict(raw)
        item["start_at"] = datetime.fromisoformat(item["start_at"])
        if item.get("stop_at"):
            item["stop_at"] = datetime.fromisoformat(item["stop_at"])
        else:
            item["stop_at"] = None
        recurrence = item.get("recurrence")
        if recurrence:
            recurrence = dict(recurrence)
            if recurrence.get("end_date"):
                recurrence["end_date"] = date.fromisoformat(recurrence["end_date"])
            if recurrence.get("anchor_date"):
                recurrence["anchor_date"] = date.fromisoformat(recurrence["anchor_date"])
            if recurrence.get("excluded_dates"):
                recurrence["excluded_dates"] = {
                    date.fromisoformat(d) for d in recurrence["excluded_dates"]}
            item["recurrence"] = recurrence
        else:
            item["recurrence"] = None
        # Required fields -- KeyError below (caught by the except)
        # if any is missing.
        item["token"]
        item["kind"]
        item["name"]
        item["path"]
        item["repeat_count"]
        item.setdefault("status", "waiting")
        return item
    except (KeyError, ValueError, TypeError):
        return None


def save_scheduled_items(items: List[dict]) -> None:
    """Overwrites the whole file with the current list -- simpler and
    safer than trying to append/patch incrementally, and the data
    involved (a handful of scheduled items at most) is small enough
    that rewriting the whole thing every time costs nothing
    meaningful. Fails silently (logged to stderr would be reasonable,
    but this module intentionally has no logging dependency of its
    own) on any OSError -- a failed save here means the NEXT restart
    won't remember this particular change, not that the app itself
    should crash or the in-memory schedule should stop working for
    the rest of this session."""
    try:
        SCHEDULE_DIR.mkdir(parents=True, exist_ok=True)
        serializable = [_serialize_item(i) for i in items]
        SCHEDULE_PATH.write_text(json.dumps(serializable, indent=2))
    except OSError:
        pass


def _fast_forward_recurring_item(item: dict, now: datetime) -> Optional[dict]:
    """See this module's own docstring section on why a recurring
    item's stale occurrence is fast-forwarded rather than marked
    "missed" like a one-shot item. Mutates and returns `item` once
    it's landed on a real future occurrence, or returns None if the
    recurrence rule itself ran out somewhere in that catch-up --
    either way telling the caller not to keep this item at all.

    The actual date-arithmetic step-forward loop lives in recurrence.py
    now (fast_forward_recurrence) -- shared with webui_app.py's own
    resume_scheduled_items, which faces the identical underlying
    situation (real time passed without this item's worker loop ever
    checking on it) for a different reason (deliberately paused,
    rather than the app being closed). This function is just the
    item-dict bookkeeping around that shared step: shifting stop_at by
    the same delta as start_at, and resetting status."""
    from . import recurrence as _recurrence  # local import: keeps this
    # module free of a hard dependency on recurrence.py for every
    # caller that never actually has a recurring item to fast-forward
    original_start = item["start_at"]
    next_start = _recurrence.fast_forward_recurrence(item["recurrence"], original_start, now)
    if next_start is None:
        return None

    if item.get("stop_at") is not None:
        item["stop_at"] = item["stop_at"] + (next_start - original_start)
    item["start_at"] = next_start
    item["status"] = "waiting"
    return item


def load_scheduled_items() -> List[dict]:
    """Loads whatever was last saved. A one-shot item whose entire
    window has already passed (or that was left "running" -- see this
    module's own docstring for why that's never trusted as still
    safely in progress) is marked "missed" instead of silently being
    dropped or fired immediately. A RECURRING item in that same
    situation is fast-forwarded to its own next real occurrence
    instead (see _fast_forward_recurring_item) -- or dropped entirely
    if the recurrence had actually run its course in the meantime.
    Returns an empty list if the file doesn't exist, is corrupted
    beyond recovery, or every single entry in it turned out to be
    malformed -- never raises."""
    if not SCHEDULE_PATH.is_file():
        return []
    try:
        raw_items = json.loads(SCHEDULE_PATH.read_text())
        if not isinstance(raw_items, list):
            return []
    except (OSError, ValueError):
        return []

    now = datetime.now()
    result = []
    catchup: List[dict] = []
    for raw in raw_items:
        item = _deserialize_item(raw)
        if item is None:
            continue
        # "paused", "missed", and "expired" are all states a person
        # has to explicitly act on (Resume, or Cancel Schedule) --
        # none of them should be silently reinterpreted just because
        # the app happened to restart. Reported real bug this closes:
        # a genuinely paused item, reloaded here with no awareness of
        # "paused" as a real status at all, was unconditionally
        # rewritten to "missed" or "waiting" below -- silently
        # un-pausing itself on every single restart.
        if item["status"] in ("paused", "missed", "expired"):
            result.append(item)
            continue
        # Captured BEFORE is_stale folds it into one generic
        # true/false below -- this is the one bit of information that
        # tells "the app was simply closed while this item's window
        # passed" (was_running is False; window_end <= now is what
        # made it stale) apart from "this item was actually mid-
        # execution -- clicking/typing/recording -- when the app last
        # closed, whether that was a clean-looking exit that happened
        # to skip its own status update or, far more likely, a genuine
        # crash/power-loss that gave no code anywhere the chance to
        # run" (was_running is True). Both cases still get the exact
        # same *treatment* here (never trusted, never resumed, always
        # downgraded/fast-forwarded) -- see this module's own docstring
        # for why -- but they earn a different missed_reason, purely
        # so a person looking at Logs/Schedule afterward can tell which
        # of the two actually happened, the same distinction
        # webui_app.py's own _skip_scheduled_item_for_lock already
        # makes for its own different reason (missed_reason=
        # "session_locked").
        was_running = item["status"] == "running"
        window_end = item["stop_at"] or item["start_at"]
        is_stale = was_running or window_end <= now
        if is_stale and item.get("recurrence"):
            advanced = _fast_forward_recurring_item(item, now)
            if advanced is not None:
                result.append(advanced)
                catchup_entry = {"kind": "caught_up", "name": item.get("name", "")}
                if was_running:
                    # The recurrence rule itself is still perfectly
                    # valid (see this module's own docstring on why a
                    # recurring item is fast-forwarded, not marked
                    # "missed", when its window has passed) -- what's
                    # distinct here is just THIS ONE occurrence's own
                    # catch-up log entry: it wasn't skipped because
                    # nobody was watching, it was cut off mid-run.
                    catchup_entry["missed_reason"] = "interrupted_mid_run"
                catchup.append(catchup_entry)
            continue
        if is_stale:
            item["status"] = "missed"
            catchup_entry = {"kind": "missed", "name": item.get("name", "")}
            if was_running:
                item["missed_reason"] = "interrupted_mid_run"
                catchup_entry["missed_reason"] = "interrupted_mid_run"
            catchup.append(catchup_entry)
        elif item["start_at"] <= now:
            # Start time passed but the window (stop_at) hasn't --
            # e.g. a repeating/open-ended item -- let the worker pick
            # it up normally rather than pre-judging it as missed.
            item["status"] = "waiting"
        else:
            item["status"] = "waiting"
        result.append(item)
    global _last_catchup
    _last_catchup = catchup
    return result


def clear_scheduled_items() -> None:
    """Removes the persisted file entirely -- used when the in-memory
    list itself empties out (see _schedule_worker's own exit
    condition), so a stale file from a previous session's now-finished
    schedule doesn't linger and get reloaded next launch."""
    try:
        SCHEDULE_PATH.unlink(missing_ok=True)
    except OSError:
        pass
