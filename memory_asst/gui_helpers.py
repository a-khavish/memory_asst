"""
Small, pure, UI-toolkit-independent helpers shared by whichever GUI
front end is active (webui_app.py, and gui_legacy_tkinter.py for
reference). None of these touch Tkinter, pywebview, or any other
presentation layer -- kept that way deliberately so the front end can
be swapped (as it was, from Tkinter to a web UI) without dragging a
GUI-toolkit import chain along for logic that has nothing to do with
rendering.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta
from typing import Optional, Tuple

from .task import Task
from .events import ImageRecognitionEvent, OcrTextEvent


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w\- ]", "_", name).strip() or "untitled_task"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{cleaned}_{timestamp}.json"


def sanitize_task_folder_name(name: str) -> str:
    """Same cleaning as sanitize_filename, minus the .json suffix and
    minus the timestamp -- used for a recorded task's own folder
    (holding task.json and, if screen recording was on, recording.mp4).

    Deliberately does NOT append a timestamp (unlike the older
    behavior this replaced): a task name is meant to be a single,
    stable identity -- exactly one folder per name -- so recording a
    second task under a name that's already used overwrites that
    folder rather than piling up timestamped duplicates nobody asked
    for. This mirrors sanitize_folder_name's identical reasoning for
    Saved Queues; see webui_app.py's begin_record/_actually_start_recording
    for where the old folder is actually cleared out before the new
    recording is written into it."""
    return re.sub(r"[^\w\- ]", "_", name).strip() or "untitled_task"


def sanitize_folder_name(name: str) -> str:
    """Unlike sanitize_filename, deliberately does NOT append a
    timestamp -- a saved queue is meant to be found again later by the
    exact name the person gave it (via 'select a queue folder'), and a
    forced-unique suffix would make that impossible. Saving under a
    name that's already used overwrites the existing folder rather than
    creating a second one, by design."""
    return re.sub(r"[^\w\- ]", "_", name).strip() or "untitled_queue"


def shift_event_times(events: list, start_index: int, delta: float) -> None:
    """Mutates events in place: shifts .t by delta for the event at
    start_index and every event after it, leaving earlier events
    untouched. Used when editing the wait/delay before a step -- only
    that step's own gap should change; everything after it should keep
    its own original spacing relative to whatever now comes before it,
    not silently shift by a different amount than what was asked for."""
    for evt in events[start_index:]:
        evt.t += delta


def swap_adjacent_events(events: list, index_a: int, index_b: int) -> None:
    """Mutates events in place: swaps two adjacent steps' list
    positions AND their .t values, so reordering carries each event's
    original timing along with it to its new position. Swapping
    position alone would leave .t out of order (Player.play() derives
    each gap from consecutive list positions' .t, not a sort), which
    silently clamps to a zero-length gap rather than erroring -- not a
    crash, but not what "move this step earlier" should actually mean
    either."""
    events[index_a], events[index_b] = events[index_b], events[index_a]
    events[index_a].t, events[index_b].t = events[index_b].t, events[index_a].t


def swap_event_spans(events: list, span_a: tuple, span_b: tuple) -> None:
    """Generalizes swap_adjacent_events to multi-event spans -- needed
    because one visible "step" in the Edit Task view can correspond to
    more than one underlying event (a click is a press event *and* a
    separate release event; both need to move together when the step
    is reordered, not just the press). span_a and span_b are
    (start_index, end_index) inclusive pairs, with span_a guaranteed to
    come entirely before span_b and the two guaranteed contiguous (no
    other events sit between them -- true for adjacent steps, since the
    only kind of "hidden" event, a click's release, is always bound
    immediately to its own press and never separates two different
    steps).

    Each block keeps its own internal timing (the gap between a click's
    press and release, for instance) exactly as it was; the two blocks
    simply trade places, re-anchored so the whole swapped region still
    starts at the same moment it originally did and the gap that used
    to separate the two blocks is preserved between them in the new
    order."""
    a_start, a_end = span_a
    b_start, b_end = span_b
    block_a = events[a_start:a_end + 1]
    block_b = events[b_start:b_end + 1]

    original_start_t = block_a[0].t
    gap_between_blocks = block_b[0].t - block_a[-1].t

    delta_b = original_start_t - block_b[0].t
    for evt in block_b:
        evt.t += delta_b

    new_a_start_t = block_b[-1].t + gap_between_blocks
    delta_a = new_a_start_t - block_a[0].t
    for evt in block_a:
        evt.t += delta_a

    events[a_start:b_end + 1] = block_b + block_a


def gap_before_event(events: list, index: int) -> float:
    """The 'wait before this step' value shown/edited in the Edit Task
    view -- the same quantity Player.play() itself computes as the gap
    before replaying this event, just exposed for display/editing
    rather than consumed internally."""
    if index <= 0:
        return events[0].t if events else 0.0
    return events[index].t - events[index - 1].t


def parse_delay(raw: str, field_label: str) -> float:
    try:
        value = float(raw.strip())
    except ValueError:
        raise ValueError(f"{field_label} must be a number.")
    if value < 0:
        raise ValueError(f"{field_label} can't be negative.")
    return value


def format_duration_seconds_or_ms(seconds: float) -> str:
    """Just the duration portion -- "10.0s" for anything at or above a
    second, milliseconds (whole number) for anything shorter, e.g.
    "763ms" -- so a sub-second pause doesn't get rounded away to
    "0.0s" and a multi-second one doesn't show an overly-precise
    millisecond count nobody would actually read that granularly.
    Shared by format_wait_line below (a natural, unlabeled gap between
    two recorded events) and describe.py's own WaitEvent description
    (an explicit, deliberately-inserted wait/delay step) -- the same
    underlying float-seconds value, with no precision lost either way
    (a WaitEvent's own duration_ms is the real, ms-precise source of
    truth; this only ever affects which UNIT the same exact number
    displays in), so both read identically for the same duration
    rather than one saying "1.5s" and the other saying "1500ms" for
    what's otherwise the exact same kind of pause."""
    if seconds >= 1.0:
        return f"{seconds:.1f}s"
    return f"{seconds * 1000:.0f}ms"


def format_wait_line(gap_seconds: float) -> str:
    """'Wait/delay of ...' line text -- see
    format_duration_seconds_or_ms's own docstring for the actual
    seconds/milliseconds formatting rule this defers to."""
    return f"Wait/delay of {format_duration_seconds_or_ms(gap_seconds)}"


# Gaps shorter than this are treated as normal back-to-back interaction
# (typing, a quick series of clicks) rather than a deliberate pause --
# without a floor here, nearly every step would get its own "Wait/delay
# of 12ms" line, which is noise, not signal. Chosen as a round, easy-to
# -reason-about number rather than tuned against real recordings; if it
# turns out to be too chatty or too quiet in practice, it's the one
# constant to adjust.
_DESCRIBE_WAIT_LINE_THRESHOLD_SECONDS = 0.15


def _event_end_time(evt) -> Optional[float]:
    """The timestamp an event actually finishes at -- same logic
    Player.play() itself uses (see its 'last_t' handling) to compute
    the gap before the *next* event: a DragEvent/MoveEvent's real end
    time is its path's last sample, not its own starting .t (the whole
    motion took time too); a TypedTextEvent's real end time is its
    last keystroke, not when typing started. Keeping this in sync with
    Player's own timing model is what keeps the Describe view's
    "Wait/delay of ..." gaps accurate rather than overstating every gap
    that follows a drag, mouse movement, or typed run by however long
    that action itself took."""
    path = getattr(evt, "path", None)
    if path:
        return path[-1][0]
    char_times = getattr(evt, "char_times", None)
    if char_times:
        return char_times[-1]
    return getattr(evt, "t", None)


def _iter_described_lines(task: Task):
    """Shared interleaving logic behind both format_steps_plain (the
    on-screen/clipboard plain text) and format_steps_structured (the
    same content as structured data, start-timestamps included, for
    the frontend's clickable-timestamp rendering) -- yields
    (display_num, text, confidence_or_None, start_seconds_or_None,
    is_wait_line, event_type, event_or_None) tuples in display order,
    so the two renderings can never drift out of sync with each other
    the way maintaining this same interleaving logic twice would
    eventually risk. event_type is one of AnyEvent's own "type"
    literal values (see events.py -- "click", "drag", "scroll",
    "move", "key", "typed_text", "special_action",
    "image_recognition") for a real step, or the synthetic "wait" for
    an inserted gap line -- used by the Describe screen's own action-
    type filter (see format_steps_structured's own docstring) to let
    someone show only the kinds of actions they actually care about in
    a long recording. event_or_None is the real underlying event for a
    real step (None for a synthetic wait line, or for the second of an
    ImageRecognitionEvent's own two lines -- see below) --
    format_steps_plain ignores it, format_steps_structured uses it to
    pull a Screen IR step's own template path.

    A single ImageRecognitionEvent step yields TWO lines here, not
    one -- "Image recognition: ..." (its primary_actions) immediately
    followed by "Static coordinates: ..." (its fallback_actions) --
    both tagged event_type="image_recognition" so the action-type
    filter still shows/hides them together as one unit. This is
    purely a display choice local to this generator (mirroring the
    synthetic "wait" line's own approach); task._steps itself stays
    exactly one Step per event, since Edit Task's reordering/deletion
    and Play's current-step highlighting both depend on that."""
    if task._steps is None:
        task.generate_description()
    display_num = 1
    prev_end_t = None
    for s in task._steps:
        start_t = getattr(s.event, "t", None)
        if prev_end_t is not None and start_t is not None:
            gap = start_t - prev_end_t
            if gap >= _DESCRIBE_WAIT_LINE_THRESHOLD_SECONDS:
                yield (display_num, format_wait_line(gap), None, None, True, "wait", None)
                display_num += 1
        if isinstance(s.event, ImageRecognitionEvent):
            # Split into two separate display lines -- one per action
            # list the step actually carries (see that class's own
            # docstring in events.py for why there are two independent
            # ones at all) -- rather than the one combined sentence
            # describe_event() itself still produces for Edit Task/
            # Play, both of which need ONE Step per event to keep
            # their own step-indexing/reordering/current-step-
            # highlighting working. This interleaving is purely a
            # Describe-screen display choice, the same way the
            # synthetic "wait" line above is -- task._steps itself,
            # and everything indexed against it, is untouched.
            #
            # event is only attached to the FIRST of the two lines
            # (None on the second) so format_steps_structured's own
            # template-thumbnail lookup (see that function's own
            # docstring) only ever resolves one thumbnail per step,
            # next to the line it actually describes, not a
            # duplicate copy next to the fallback line too.
            template_name = os.path.basename(s.event.template) if s.event.template else "(no template)"
            primary_n = len(s.event.primary_actions)
            fallback_n = len(s.event.fallback_actions)
            primary_text = (
                f"Image recognition: look for {template_name}, then perform "
                f"{primary_n} action(s) on it (confidence \u2265 {s.event.confidence:g}, "
                f"timeout {s.event.timeout_ms}ms)"
            )
            fallback_text = (
                f"Static coordinates (used only if the image above isn't found): "
                f"{fallback_n} action(s) at their fixed recorded position"
            )
            yield (display_num, primary_text, s.confidence, start_t, False, "image_recognition", s.event)
            display_num += 1
            yield (display_num, fallback_text, s.confidence, None, False, "image_recognition", None)
            display_num += 1
        elif isinstance(s.event, OcrTextEvent):
            # Same split as ImageRecognitionEvent just above, for the
            # same reasoning -- EXCEPT when is_wait_only (see that
            # property's own docstring in events.py): no actions on
            # either list means there's nothing to split into two
            # lines about, so the single combined sentence
            # describe_event() already produces for that case is used
            # as-is instead.
            if s.event.is_wait_only:
                yield (display_num, s.text, s.confidence, start_t, False, "ocr_text", s.event)
                display_num += 1
            else:
                target_display = s.event.target_text if s.event.target_text else "(no text)"
                primary_n = len(s.event.primary_actions)
                fallback_n = len(s.event.fallback_actions)
                primary_text = (
                    f"OCR Text: look for \"{target_display}\", then perform "
                    f"{primary_n} action(s) on it (confidence \u2265 {s.event.confidence:g}, "
                    f"timeout {s.event.timeout_ms}ms)"
                )
                fallback_text = (
                    f"Static coordinates (used only if the text above isn't found): "
                    f"{fallback_n} action(s) at their fixed recorded position"
                )
                yield (display_num, primary_text, s.confidence, start_t, False, "ocr_text", s.event)
                display_num += 1
                yield (display_num, fallback_text, s.confidence, None, False, "ocr_text", None)
                display_num += 1
        else:
            yield (display_num, s.text, s.confidence, start_t, False, s.event.type, s.event)
            display_num += 1
        prev_end_t = _event_end_time(s.event)


def format_steps_plain(task: Task) -> str:
    """A clean, numbered, human-readable action list for the describe
    view and its clipboard copy -- deliberately not task.describe()'s
    markdown output, which is meant for a .md file and would show raw
    "_(low confidence...)_ " asterisk/underscore syntax on screen.

    Interleaves "Wait/delay of ..." lines between actions wherever the
    gap between them was long enough to be a deliberate pause rather
    than normal back-to-back interaction (see the threshold above) --
    display-only, computed straight from each step's own event timing
    (via _event_end_time, matching Player.play()'s own gap math) rather
    than stored anywhere, so it can never drift out of sync with the
    actual task data and never needs updating if the task is edited.
    Deliberately doesn't touch task._steps itself or Step's shape at
    all: Edit Task (and everything else that consumes task._steps)
    keeps working against the real, unmodified step list -- only this
    specific rendered text gets the extra lines, with their own
    separate display numbering."""
    lines = []
    for display_num, text, confidence, _start_t, _is_wait, _event_type, _event in _iter_described_lines(task):
        line = f"{display_num}. {text}"
        if confidence == "low":
            line += "  (uncertain -- please review)"
        lines.append(line)
    return "\n".join(lines)


# Human-readable labels for each filterable action-type category (see
# format_steps_structured's own docstring) -- shown in the Describe
# screen's action-type filter dropdown, in this exact display order.
ACTION_TYPE_LABELS = {
    "click": "Clicks",
    "drag": "Drags",
    "scroll": "Scrolls",
    "move": "Mouse movement",
    "key": "Key presses",
    "typed_text": "Typed text",
    "special_action": "Special actions",
    "image_recognition": "Image recognition (Screen IR)",
    "ocr_text": "OCR text recognition",
    "wait": "Waits",
}


def format_steps_structured(task: Task) -> list:
    """The exact same content as format_steps_plain (see its own
    docstring for the interleaving rules), as a list of dicts instead
    of one joined string -- what the Describe screen's Recorded
    Actions box actually renders from, so each real action (not a
    "Wait/delay of ..." line -- that spans a duration, not a single
    instant, so it has no one timestamp to jump to) can show its own
    clickable start-timestamp, which skips the debug recording
    preview straight to that instant when clicked (see webui/app.js's
    own rendering and click handling). Each entry also carries
    eventType (see _iter_described_lines's own docstring for the
    possible values) so the frontend's action-type filter can show or
    hide entries by category without needing a second, separately-
    maintained rendering path.

    A Screen IR step's own entry additionally carries
    imageRecognitionTemplate -- the event's own template path (e.g.
    "image_recognition/step_0007.png"), relative to the task's own
    folder, same shape Edit Task's _edit_step_dict exposes -- None for
    every other entry. This is deliberately the raw relative path, not
    a resolvable URL: turning it into one needs _media_url and the
    loaded task's own on-disk path, both Api-instance state this pure,
    UI-toolkit-independent module has no business holding (see this
    module's own docstring) -- webui_app.py's _describe_state_dict
    does that resolution itself, after calling this function."""
    entries = []
    for display_num, text, confidence, start_t, is_wait, event_type, event in _iter_described_lines(task):
        has_timestamp = not is_wait and start_t is not None
        entries.append({
            "lineNumber": display_num,
            "text": text,
            "lowConfidence": confidence == "low",
            "isWaitLine": is_wait,
            "timestampSeconds": start_t if has_timestamp else None,
            "timestampLabel": format_hms(start_t) if has_timestamp else "",
            "eventType": event_type,
            "imageRecognitionTemplate": (
                event.template if isinstance(event, ImageRecognitionEvent) and event.template else None),
        })
    return entries


def parse_repeat_count(raw: str) -> int:
    """'Number of times to perform the task'. A blank field means "run
    once" (matches the pre-loop-feature default so existing muscle
    memory / saved habits keep working), not an error."""
    raw = (raw or "").strip()
    if raw == "":
        return 1
    try:
        value = int(raw)
    except ValueError:
        raise ValueError("Number of times must be a whole number.")
    if value < 1:
        raise ValueError("Number of times must be at least 1.")
    return value


def parse_clock_time_fields(hour_str: str, minute_str: str, second_str: str,
                             ampm: str, field_label: str) -> Optional[Tuple[int, int, int]]:
    """Parses a 12-hour HH:MM:SS + AM/PM field group into 24-hour
    (hour, minute, second), or None if the whole group was left blank
    (meaning "not scheduled" -- e.g. no start time means start
    immediately, no stop time means no automatic deadline). Filling in
    some but not all of the three number fields is treated as a
    mistake worth catching explicitly rather than silently guessing
    what the other fields "should" be."""
    hour_str = (hour_str or "").strip()
    minute_str = (minute_str or "").strip()
    second_str = (second_str or "").strip()

    filled = [f for f in (hour_str, minute_str, second_str) if f != ""]
    if not filled:
        return None
    if len(filled) != 3:
        raise ValueError(f"{field_label}: fill in hour, minute, and second "
                          f"together, or leave all three empty.")

    try:
        hour = int(hour_str)
    except ValueError:
        raise ValueError(f"{field_label}: hour must be a whole number.")
    try:
        minute = int(minute_str)
    except ValueError:
        raise ValueError(f"{field_label}: minute must be a whole number.")
    try:
        second = int(second_str)
    except ValueError:
        raise ValueError(f"{field_label}: second must be a whole number.")

    if not (1 <= hour <= 12):
        raise ValueError(f"{field_label}: hour must be between 1 and 12.")
    if not (0 <= minute <= 59):
        raise ValueError(f"{field_label}: minute must be between 0 and 59.")
    if not (0 <= second <= 59):
        raise ValueError(f"{field_label}: second must be between 0 and 59.")

    ampm_norm = (ampm or "").strip().upper()
    if ampm_norm not in ("AM", "PM"):
        raise ValueError(f"{field_label}: choose AM or PM.")

    if ampm_norm == "AM":
        hour24 = 0 if hour == 12 else hour
    else:
        hour24 = 12 if hour == 12 else hour + 12

    return hour24, minute, second


def parse_date_fields(day_str: str, month_str: str, year_str: str,
                       field_label: str) -> Optional[date]:
    """Parses a Day/Month/Year field group into a calendar date, or
    None if the whole group was left blank (meaning "no specific
    date" -- the matching clock-time field, if any, then repeats on
    whichever day it next occurs, exactly as it always has). Mirrors
    parse_clock_time_fields's own "fill in all three, or none of
    them" rule, for the same reason: a day filled in with no month or
    year is far more likely a half-finished thought than a deliberate
    partial date with an obvious default.

    The DayName shown next to these fields in the UI is entirely
    derived from this parsed date (see webui/app.js's own day-name
    computation) -- it is never itself an input, so there's nothing
    to validate or reconcile it against here.
    """
    day_str = (day_str or "").strip()
    month_str = (month_str or "").strip()
    year_str = (year_str or "").strip()

    filled = [f for f in (day_str, month_str, year_str) if f != ""]
    if not filled:
        return None
    if len(filled) != 3:
        raise ValueError(f"{field_label}: fill in day, month, and year "
                          f"together, or leave all three empty.")

    try:
        day = int(day_str)
    except ValueError:
        raise ValueError(f"{field_label}: day must be a whole number.")
    try:
        month = int(month_str)
    except ValueError:
        raise ValueError(f"{field_label}: month must be a whole number.")
    try:
        year = int(year_str)
    except ValueError:
        raise ValueError(f"{field_label}: year must be a whole number.")

    if not (1 <= month <= 12):
        raise ValueError(f"{field_label}: month must be between 1 and 12.")
    if not (1900 <= year <= 9999):
        raise ValueError(f"{field_label}: year must be between 1900 and 9999.")
    try:
        return date(year, month, day)
    except ValueError:
        # date() itself already rejects day 31 in April, Feb 30, Feb 29
        # on a non-leap year, etc. -- reusing that rather than
        # reimplementing days-in-month/leap-year logic here, since
        # it's already exactly the same calendar Python (and the rest
        # of this app) uses everywhere else.
        raise ValueError(f"{field_label}: {day:02d}-{month:02d}-{year:04d} "
                          f"isn't a real calendar date.")


def next_occurrence(hour24: int, minute: int, second: int,
                     now: Optional[datetime] = None) -> datetime:
    """The next wall-clock moment matching this time-of-day: today if
    that moment hasn't happened yet, otherwise the same time tomorrow
    -- the same "alarm clock" logic everyone already has an intuition
    for. `now` is injectable for testing; defaults to the real current
    time."""
    now = now or datetime.now()
    candidate = now.replace(hour=hour24, minute=minute, second=second, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def compute_schedule_window(
    start_fields: Optional[Tuple[int, int, int]],
    stop_fields: Optional[Tuple[int, int, int]],
    now: Optional[datetime] = None,
    start_date: Optional[date] = None,
    stop_date: Optional[date] = None,
) -> Tuple[Optional[datetime], Optional[datetime]]:
    """Turns the parsed start/stop time-of-day fields (already 24-hour,
    already validated by parse_clock_time_fields) into absolute
    datetimes the play worker can actually wait on.

    - No start time -> start immediately (returned as None; caller
      treats that as "don't wait").
    - A stop time is always resolved to the next occurrence *after*
      whenever the task actually starts (its own start time if one was
      given, otherwise now) -- not just "the next occurrence after
      now". Setting a stop time earlier in the clock than the start
      time (e.g. start 11:00 PM, stop 10:00 PM) is completely
      reasonable -- it obviously means "the following day's 10 PM",
      exactly like an overnight alarm -- rather than a validation
      error, since rejecting it would make an ordinary overnight
      schedule impossible to express.
    - start_date/stop_date (each independently optional -- see
      parse_date_fields) pin their matching time to one *specific*
      calendar date instead of "whichever day it next occurs": with a
      date given, that field's result is that exact date+time, full
      stop, not rolled forward to tomorrow if it's already in the
      past -- see the ValueError raised below, since silently running
      "now" instead of the date someone explicitly typed in would be
      a surprising, easy-to-miss substitution for a deliberately
      scheduled run. A date with no time defaults to that date's very
      start (midnight) -- "start ON this date" with no time given is
      still a real, meaningful instruction, unlike a time with no
      date (which has always meant "not scheduled at all", not
      midnight).
    """
    now = now or datetime.now()

    if start_date is not None:
        h, m, s = start_fields or (0, 0, 0)
        start_at = datetime(start_date.year, start_date.month, start_date.day, h, m, s)
        if start_at <= now:
            raise ValueError(
                "Time to start the task at: that date and time have already "
                "passed. Enter a date/time in the future.")
    else:
        start_at = next_occurrence(*start_fields, now=now) if start_fields else None

    reference = start_at if start_at is not None else now
    if stop_date is not None:
        h, m, s = stop_fields or (0, 0, 0)
        stop_at = datetime(stop_date.year, stop_date.month, stop_date.day, h, m, s)
        if stop_at <= reference:
            raise ValueError(
                "Time to stop the task at: that date and time have already "
                "passed (or is before the task's own start). Enter a "
                "date/time after the task starts.")
    else:
        stop_at = next_occurrence(*stop_fields, now=reference) if stop_fields else None

    return start_at, stop_at


def format_hms(total_seconds: float) -> str:
    """Countdown display helper -- always HH:MM:SS, clamped to zero
    for negative input (a countdown that's just about to flip over to
    its target moment) rather than showing a confusing negative time."""
    total_seconds = max(0, int(round(total_seconds)))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def format_12h(hour24: int, minute: int, second: int) -> str:
    """The inverse of parse_clock_time_fields's AM/PM conversion --
    turns a stored 24-hour (hour, minute, second) back into a
    human-readable 12-hour clock string for display (e.g. the Queue
    section's per-task summary), e.g. (14, 5, 0) -> '2:05:00 PM'."""
    ampm = "AM" if hour24 < 12 else "PM"
    hour12 = hour24 % 12
    if hour12 == 0:
        hour12 = 12
    return f"{hour12}:{minute:02d}:{second:02d} {ampm}"


def validate_swap_positions(pos1_str: str, pos2_str: str, queue_length: int) -> Tuple[int, int]:
    """Validates the Queue section's "change task order" fields.
    Positions are 1-based (matching the numbers displayed next to each
    task) and must refer to two *different* tasks that actually exist
    in the current queue."""
    try:
        pos1 = int((pos1_str or "").strip())
    except ValueError:
        raise ValueError("Current task id must be a whole number.")
    try:
        pos2 = int((pos2_str or "").strip())
    except ValueError:
        raise ValueError("Task id to swap with must be a whole number.")

    if queue_length == 0:
        raise ValueError("The queue is empty -- nothing to swap.")
    if not (1 <= pos1 <= queue_length):
        raise ValueError(f"Current task id must be between 1 and {queue_length}.")
    if not (1 <= pos2 <= queue_length):
        raise ValueError(f"Task id to swap with must be between 1 and {queue_length}.")
    if pos1 == pos2:
        raise ValueError("Enter two different task ids to swap.")

    return pos1, pos2


def swap_list_positions(items: list, pos1: int, pos2: int) -> None:
    """In-place swap of two 1-based positions in a list (already
    validated by validate_swap_positions). Since queue task "ids" are
    purely positional (recalculated from list order, not stored per
    task), swapping list entries *is* swapping their displayed ids --
    no separate id bookkeeping needed."""
    i, j = pos1 - 1, pos2 - 1
    items[i], items[j] = items[j], items[i]
