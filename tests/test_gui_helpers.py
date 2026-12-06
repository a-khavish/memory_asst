from datetime import date, datetime, timedelta

import pytest

from memory_asst.gui_helpers import (
    parse_repeat_count,
    parse_clock_time_fields,
    parse_date_fields,
    next_occurrence,
    compute_schedule_window,
    format_hms,
    format_12h,
    validate_swap_positions,
    swap_list_positions,
    sanitize_folder_name,
    sanitize_task_folder_name,
    shift_event_times,
    swap_adjacent_events,
    swap_event_spans,
    gap_before_event,
    format_wait_line,
    format_duration_seconds_or_ms,
    format_steps_plain,
    format_steps_structured,
)
from memory_asst.task import Task
from memory_asst.events import (
    ClickEvent, TypedTextEvent, DragEvent, ScrollEvent, MoveEvent, KeyEvent, SpecialActionEvent,
)


# -- parse_repeat_count -------------------------------------------------------

def test_repeat_count_blank_defaults_to_one():
    assert parse_repeat_count("") == 1
    assert parse_repeat_count("   ") == 1


def test_repeat_count_valid():
    assert parse_repeat_count("1") == 1
    assert parse_repeat_count("42") == 42


def test_repeat_count_rejects_zero_and_negative():
    with pytest.raises(ValueError):
        parse_repeat_count("0")
    with pytest.raises(ValueError):
        parse_repeat_count("-3")


def test_repeat_count_rejects_non_integer():
    with pytest.raises(ValueError):
        parse_repeat_count("abc")
    with pytest.raises(ValueError):
        parse_repeat_count("2.5")


# -- parse_clock_time_fields ---------------------------------------------------

def test_clock_fields_all_blank_means_unscheduled():
    assert parse_clock_time_fields("", "", "", "AM", "Start") is None
    assert parse_clock_time_fields("  ", " ", "", "PM", "Start") is None


def test_clock_fields_partial_is_an_error():
    with pytest.raises(ValueError, match="together"):
        parse_clock_time_fields("5", "", "", "AM", "Start")
    with pytest.raises(ValueError, match="together"):
        parse_clock_time_fields("5", "30", "", "AM", "Start")


def test_clock_fields_valid_am_conversion():
    # 12:00:00 AM -> 00:00:00 (midnight)
    assert parse_clock_time_fields("12", "0", "0", "AM", "Start") == (0, 0, 0)
    # 5:30:15 AM -> 05:30:15
    assert parse_clock_time_fields("5", "30", "15", "AM", "Start") == (5, 30, 15)


def test_clock_fields_valid_pm_conversion():
    # 12:00:00 PM -> 12:00:00 (noon)
    assert parse_clock_time_fields("12", "0", "0", "PM", "Start") == (12, 0, 0)
    # 5:30:15 PM -> 17:30:15
    assert parse_clock_time_fields("5", "30", "15", "PM", "Start") == (17, 30, 15)


def test_clock_fields_rejects_out_of_range_hour():
    with pytest.raises(ValueError, match="hour"):
        parse_clock_time_fields("0", "0", "0", "AM", "Start")
    with pytest.raises(ValueError, match="hour"):
        parse_clock_time_fields("13", "0", "0", "AM", "Start")


def test_clock_fields_rejects_out_of_range_minute_second():
    with pytest.raises(ValueError, match="minute"):
        parse_clock_time_fields("5", "60", "0", "AM", "Start")
    with pytest.raises(ValueError, match="second"):
        parse_clock_time_fields("5", "0", "60", "AM", "Start")


def test_clock_fields_rejects_non_integer():
    with pytest.raises(ValueError):
        parse_clock_time_fields("a", "0", "0", "AM", "Start")


def test_clock_fields_rejects_missing_ampm():
    with pytest.raises(ValueError, match="AM or PM"):
        parse_clock_time_fields("5", "0", "0", "", "Start")
    with pytest.raises(ValueError, match="AM or PM"):
        parse_clock_time_fields("5", "0", "0", "XYZ", "Start")


def test_clock_fields_ampm_case_insensitive():
    assert parse_clock_time_fields("5", "0", "0", "am", "Start") == (5, 0, 0)
    assert parse_clock_time_fields("5", "0", "0", "pm", "Start") == (17, 0, 0)


# -- next_occurrence -----------------------------------------------------------

def test_next_occurrence_later_today():
    now = datetime(2026, 8, 15, 10, 0, 0)
    result = next_occurrence(14, 30, 0, now=now)
    assert result == datetime(2026, 8, 15, 14, 30, 0)


def test_next_occurrence_already_passed_rolls_to_tomorrow():
    now = datetime(2026, 8, 15, 15, 0, 0)
    result = next_occurrence(14, 30, 0, now=now)
    assert result == datetime(2026, 8, 16, 14, 30, 0)


def test_next_occurrence_exact_same_second_rolls_to_tomorrow():
    # Treated as "already happened" (<=), not "about to happen" -- an
    # exact match to the current second is functionally in the past by
    # the time any code could act on it.
    now = datetime(2026, 8, 15, 14, 30, 0)
    result = next_occurrence(14, 30, 0, now=now)
    assert result == datetime(2026, 8, 16, 14, 30, 0)


# -- compute_schedule_window ----------------------------------------------------

def test_schedule_window_no_start_no_stop():
    now = datetime(2026, 8, 15, 10, 0, 0)
    start_at, stop_at = compute_schedule_window(None, None, now=now)
    assert start_at is None
    assert stop_at is None


def test_schedule_window_start_only():
    now = datetime(2026, 8, 15, 10, 0, 0)
    start_at, stop_at = compute_schedule_window((14, 0, 0), None, now=now)
    assert start_at == datetime(2026, 8, 15, 14, 0, 0)
    assert stop_at is None


def test_schedule_window_stop_only_relative_to_now():
    now = datetime(2026, 8, 15, 10, 0, 0)
    start_at, stop_at = compute_schedule_window(None, (12, 0, 0), now=now)
    assert start_at is None
    assert stop_at == datetime(2026, 8, 15, 12, 0, 0)


def test_schedule_window_stop_after_start_same_day():
    now = datetime(2026, 8, 15, 8, 0, 0)
    start_at, stop_at = compute_schedule_window((9, 0, 0), (17, 0, 0), now=now)
    assert start_at == datetime(2026, 8, 15, 9, 0, 0)
    assert stop_at == datetime(2026, 8, 15, 17, 0, 0)


def test_schedule_window_overnight_stop_before_start_clock_time():
    # Start at 11 PM, "stop at" 10 PM -- clearly means the *following*
    # day's 10 PM (an overnight run), not a validation error.
    now = datetime(2026, 8, 15, 8, 0, 0)
    start_at, stop_at = compute_schedule_window((23, 0, 0), (22, 0, 0), now=now)
    assert start_at == datetime(2026, 8, 15, 23, 0, 0)
    assert stop_at == datetime(2026, 8, 16, 22, 0, 0)
    assert stop_at > start_at


def test_schedule_window_stop_equals_start_rolls_a_full_day():
    now = datetime(2026, 8, 15, 8, 0, 0)
    start_at, stop_at = compute_schedule_window((9, 0, 0), (9, 0, 0), now=now)
    assert stop_at == start_at + timedelta(days=1)


# -- parse_date_fields -----------------------------------------------------------

def test_date_fields_all_blank_means_no_specific_date():
    assert parse_date_fields("", "", "", "Start") is None
    assert parse_date_fields("  ", " ", "", "Start") is None


def test_date_fields_partial_is_an_error():
    with pytest.raises(ValueError, match="together, or leave all three empty"):
        parse_date_fields("18", "", "", "Start")
    with pytest.raises(ValueError, match="together, or leave all three empty"):
        parse_date_fields("18", "8", "", "Start")


def test_date_fields_valid():
    assert parse_date_fields("18", "8", "2026", "Start") == date(2026, 8, 18)


def test_date_fields_rejects_non_integer():
    with pytest.raises(ValueError, match="day must be a whole number"):
        parse_date_fields("eighteen", "8", "2026", "Start")
    with pytest.raises(ValueError, match="month must be a whole number"):
        parse_date_fields("18", "aug", "2026", "Start")
    with pytest.raises(ValueError, match="year must be a whole number"):
        parse_date_fields("18", "8", "twenty-six", "Start")


def test_date_fields_rejects_out_of_range_month():
    with pytest.raises(ValueError, match="month must be between 1 and 12"):
        parse_date_fields("18", "13", "2026", "Start")
    with pytest.raises(ValueError, match="month must be between 1 and 12"):
        parse_date_fields("18", "0", "2026", "Start")


def test_date_fields_rejects_invalid_calendar_date():
    with pytest.raises(ValueError, match="isn't a real calendar date"):
        parse_date_fields("31", "4", "2026", "Start")  # April has 30 days
    with pytest.raises(ValueError, match="isn't a real calendar date"):
        parse_date_fields("29", "2", "2027", "Start")  # 2027 isn't a leap year


def test_date_fields_accepts_leap_day_on_leap_year():
    assert parse_date_fields("29", "2", "2028", "Start") == date(2028, 2, 29)


# -- compute_schedule_window with explicit dates ----------------------------------

def test_schedule_window_explicit_start_date_future():
    now = datetime(2026, 8, 15, 8, 0, 0)
    start_at, stop_at = compute_schedule_window(
        (14, 0, 0), None, now=now, start_date=date(2026, 8, 20))
    assert start_at == datetime(2026, 8, 20, 14, 0, 0)
    assert stop_at is None


def test_schedule_window_explicit_start_date_in_the_past_is_an_error():
    now = datetime(2026, 8, 15, 8, 0, 0)
    with pytest.raises(ValueError, match="already passed"):
        compute_schedule_window((14, 0, 0), None, now=now, start_date=date(2026, 8, 10))


def test_schedule_window_explicit_date_no_time_defaults_to_midnight():
    now = datetime(2026, 8, 15, 8, 0, 0)
    start_at, stop_at = compute_schedule_window(
        None, None, now=now, start_date=date(2026, 8, 20))
    assert start_at == datetime(2026, 8, 20, 0, 0, 0)


def test_schedule_window_explicit_stop_date_after_start():
    now = datetime(2026, 8, 15, 8, 0, 0)
    start_at, stop_at = compute_schedule_window(
        (9, 0, 0), (17, 0, 0), now=now,
        start_date=date(2026, 8, 20), stop_date=date(2026, 8, 21))
    assert start_at == datetime(2026, 8, 20, 9, 0, 0)
    assert stop_at == datetime(2026, 8, 21, 17, 0, 0)


def test_schedule_window_explicit_stop_date_before_start_is_an_error():
    now = datetime(2026, 8, 15, 8, 0, 0)
    with pytest.raises(ValueError, match="already passed"):
        compute_schedule_window(
            (9, 0, 0), (17, 0, 0), now=now,
            start_date=date(2026, 8, 20), stop_date=date(2026, 8, 19))


def test_schedule_window_stop_date_only_start_relative_as_before():
    # start has no explicit date (old "next occurrence" behavior);
    # stop pins to a specific date regardless.
    now = datetime(2026, 8, 15, 8, 0, 0)
    start_at, stop_at = compute_schedule_window(
        (14, 0, 0), (10, 0, 0), now=now, stop_date=date(2026, 8, 25))
    assert start_at == datetime(2026, 8, 15, 14, 0, 0)  # later today
    assert stop_at == datetime(2026, 8, 25, 10, 0, 0)


# -- format_hms ------------------------------------------------------------------

def test_format_hms_basic():
    assert format_hms(0) == "00:00:00"
    assert format_hms(59) == "00:00:59"
    assert format_hms(60) == "00:01:00"
    assert format_hms(3661) == "01:01:01"


def test_format_hms_rounds_and_clamps_negative():
    assert format_hms(-5) == "00:00:00"
    assert format_hms(0.4) == "00:00:00"
    assert format_hms(59.6) == "00:01:00"


# -- format_12h ------------------------------------------------------------------

def test_format_12h_midnight_and_noon():
    assert format_12h(0, 0, 0) == "12:00:00 AM"
    assert format_12h(12, 0, 0) == "12:00:00 PM"


def test_format_12h_afternoon():
    assert format_12h(17, 30, 15) == "5:30:15 PM"


def test_format_12h_morning():
    assert format_12h(5, 30, 15) == "5:30:15 AM"


def test_format_12h_round_trips_with_parse_clock_time_fields():
    from memory_asst.gui_helpers import parse_clock_time_fields
    for h, m, s, ampm in [("5", "30", "15", "AM"), ("12", "0", "0", "PM"),
                           ("11", "59", "59", "PM"), ("12", "0", "0", "AM")]:
        hour24, minute, second = parse_clock_time_fields(h, m, s, ampm, "x")
        display = format_12h(hour24, minute, second)
        assert display.endswith(ampm)


# -- validate_swap_positions --------------------------------------------------

def test_validate_swap_positions_valid():
    assert validate_swap_positions("2", "5", queue_length=5) == (2, 5)


def test_validate_swap_positions_rejects_empty_queue():
    with pytest.raises(ValueError, match="empty"):
        validate_swap_positions("1", "2", queue_length=0)


def test_validate_swap_positions_rejects_out_of_range():
    with pytest.raises(ValueError, match="Current task id"):
        validate_swap_positions("0", "2", queue_length=3)
    with pytest.raises(ValueError, match="Current task id"):
        validate_swap_positions("4", "2", queue_length=3)
    with pytest.raises(ValueError, match="swap with"):
        validate_swap_positions("1", "9", queue_length=3)


def test_validate_swap_positions_rejects_same_position():
    with pytest.raises(ValueError, match="different"):
        validate_swap_positions("2", "2", queue_length=5)


def test_validate_swap_positions_rejects_non_integer():
    with pytest.raises(ValueError):
        validate_swap_positions("a", "2", queue_length=5)


# -- swap_list_positions -------------------------------------------------------

def test_swap_list_positions():
    items = ["a", "b", "c", "d", "e"]
    swap_list_positions(items, 2, 5)
    assert items == ["a", "e", "c", "d", "b"]


def test_swap_list_positions_adjacent():
    items = [10, 20, 30]
    swap_list_positions(items, 1, 2)
    assert items == [20, 10, 30]


# -- sanitize_folder_name -------------------------------------------------------

def test_sanitize_folder_name_no_timestamp_appended():
    # Unlike sanitize_filename, this must be exactly reproducible so a
    # second save under the same name overwrites the same folder.
    assert sanitize_folder_name("My Queue") == "My Queue"


def test_sanitize_folder_name_strips_illegal_chars():
    assert sanitize_folder_name("bad/name:here?") == "bad_name_here_"


def test_sanitize_folder_name_blank_falls_back():
    assert sanitize_folder_name("") == "untitled_queue"
    assert sanitize_folder_name("   ") == "untitled_queue"


# -- sanitize_task_folder_name --------------------------------------------------

def test_sanitize_task_folder_name_no_json_suffix():
    # Unlike sanitize_filename, this names a *folder* (which will hold
    # task.json inside it), so it must not carry a .json suffix itself.
    name = sanitize_task_folder_name("My Task")
    assert not name.endswith(".json")
    assert name == "My Task"


def test_sanitize_task_folder_name_strips_illegal_chars():
    name = sanitize_task_folder_name('bad/name:here?')
    assert "/" not in name and ":" not in name and "?" not in name


def test_sanitize_task_folder_name_is_stable_not_timestamped():
    # Deliberately does NOT append a timestamp (unlike the older
    # behavior this replaced) -- exactly one folder per (sanitized)
    # task name, so recording a second task under a name that's
    # already used is meant to replace the first, not sit alongside it
    # with a different timestamp suffix. See webui_app.py's
    # begin_record/_actually_start_recording for where the old folder
    # actually gets cleared out.
    a = sanitize_task_folder_name("task")
    b = sanitize_task_folder_name("task")
    assert a == b == "task"


def test_sanitize_task_folder_name_blank_falls_back():
    name = sanitize_task_folder_name("   ")
    assert name == "untitled_task"


# -- shift_event_times / swap_adjacent_events / gap_before_event (Edit Task) ----

class _FakeEvent:
    def __init__(self, t):
        self.t = t


def test_shift_event_times_only_affects_from_index_onward():
    events = [_FakeEvent(0.0), _FakeEvent(1.0), _FakeEvent(2.0), _FakeEvent(3.0)]
    shift_event_times(events, start_index=2, delta=0.5)
    assert [e.t for e in events] == [0.0, 1.0, 2.5, 3.5]


def test_shift_event_times_negative_delta():
    events = [_FakeEvent(0.0), _FakeEvent(2.0), _FakeEvent(4.0)]
    shift_event_times(events, start_index=1, delta=-1.0)
    assert [e.t for e in events] == [0.0, 1.0, 3.0]


def test_swap_adjacent_events_swaps_position_and_time():
    events = [_FakeEvent(0.0), _FakeEvent(1.0), _FakeEvent(2.0)]
    a, b = events[0], events[1]
    swap_adjacent_events(events, 0, 1)
    assert events[0] is b and events[1] is a
    assert events[0].t == 0.0  # b took a's old position AND a's old time
    assert events[1].t == 1.0  # a took b's old position AND b's old time
    # still monotonically ordered -- no negative/zero-clamped gaps introduced
    assert [e.t for e in events] == sorted(e.t for e in events)


def test_gap_before_event_first_step_is_its_own_t():
    events = [_FakeEvent(2.5), _FakeEvent(3.0)]
    assert gap_before_event(events, 0) == 2.5


def test_gap_before_event_later_step_is_delta_from_previous():
    events = [_FakeEvent(1.0), _FakeEvent(1.0), _FakeEvent(4.5)]
    assert gap_before_event(events, 1) == 0.0
    assert gap_before_event(events, 2) == 3.5


def test_swap_event_spans_single_event_each():
    # Equivalent to a plain adjacent swap when both spans are length 1.
    events = [_FakeEvent(0.0), _FakeEvent(1.0), _FakeEvent(2.0), _FakeEvent(5.0)]
    swap_event_spans(events, (1, 1), (2, 2))
    # positions 1 and 2 traded places
    assert [round(e.t, 6) for e in events] == [0.0, 1.0, 2.0, 5.0]
    # still monotonically non-decreasing -- no negative gaps introduced
    assert all(events[i].t <= events[i + 1].t for i in range(len(events) - 1))


def test_swap_event_spans_multi_event_span_moves_together():
    # A 2-event span (e.g. a click's press+release) swapping with a
    # single-event span (e.g. the next step) -- both events in the pair
    # must move together, preserving their own internal gap.
    press = _FakeEvent(1.0)
    release = _FakeEvent(1.02)   # 20ms press-to-release gap
    next_step = _FakeEvent(1.5)
    events = [_FakeEvent(0.0), press, release, next_step]

    swap_event_spans(events, (1, 2), (3, 3))

    # next_step now comes first among the swapped region, then the
    # press+release pair -- and press/release still 0.02s apart.
    assert events[1] is next_step
    assert events[2] is press
    assert events[3] is release
    assert round(events[3].t - events[2].t, 6) == 0.02
    # still monotonically ordered overall
    assert all(events[i].t <= events[i + 1].t for i in range(len(events) - 1))


def test_swap_event_spans_preserves_overall_span_start_and_between_gap():
    a = _FakeEvent(2.0)
    b = _FakeEvent(2.0)  # press+release pair, 0s apart for simplicity
    c = _FakeEvent(3.0)  # single event, gap of 1.0s after the pair
    events = [a, b, c]

    swap_event_spans(events, (0, 1), (2, 2))

    assert events[0].t == 2.0  # region still starts where it always did
    # the 1.0s gap that used to separate the pair from c is preserved,
    # just now sitting between c (now first) and the pair.
    assert round(events[1].t - events[0].t, 6) == 1.0


# -- format_wait_line -----------------------------------------------------------

def test_format_wait_line_sub_second_shows_milliseconds():
    assert format_wait_line(0.5) == "Wait/delay of 500ms"
    assert format_wait_line(0.15) == "Wait/delay of 150ms"


def test_format_wait_line_one_second_and_above_shows_seconds():
    assert format_wait_line(1.0) == "Wait/delay of 1.0s"
    assert format_wait_line(2.75) == "Wait/delay of 2.8s"  # rounds to 1 decimal


# -- format_duration_seconds_or_ms (shared by format_wait_line above and --
# -- describe.py's own WaitEvent description) -----------------------------

def test_format_duration_seconds_or_ms_matches_format_wait_line_exactly():
    """Both must produce the identical duration text for the same
    value -- format_wait_line is defined purely in terms of this
    function now, so this pins that relationship rather than just
    re-testing the same cases twice independently."""
    for seconds in [0.05, 0.5, 0.763, 0.7, 1.0, 2.5, 5.0, 10.0, 25.9, 30.0]:
        assert format_wait_line(seconds) == f"Wait/delay of {format_duration_seconds_or_ms(seconds)}"


def test_format_duration_seconds_or_ms_sub_second_examples():
    assert format_duration_seconds_or_ms(0.763) == "763ms"
    assert format_duration_seconds_or_ms(0.7) == "700ms"
    assert format_duration_seconds_or_ms(0.05) == "50ms"


def test_format_duration_seconds_or_ms_second_and_above_examples():
    assert format_duration_seconds_or_ms(10.0) == "10.0s"
    assert format_duration_seconds_or_ms(5.0) == "5.0s"
    assert format_duration_seconds_or_ms(30.0) == "30.0s"
    assert format_duration_seconds_or_ms(25.9) == "25.9s"
    assert format_duration_seconds_or_ms(2.5) == "2.5s"


# -- format_steps_plain / format_steps_structured --------------------------------
# Mirrors test_gui.py's own format_steps_plain tests (which live there, not
# here, only because they were written alongside the tkinter-dependent GUI
# module and that whole file is skipped in a sandbox without tkinter) --
# duplicated at this level instead of only there so these run everywhere,
# plus format_steps_structured's own new tests for the same underlying data.

def _sample_task():
    return Task([
        ClickEvent(t=0.0, x=5, y=5, pressed=True, context=None),
        TypedTextEvent(t=0.5, text="hi", char_times=[0.5, 0.55]),
    ], name="plain fmt test")


def test_format_steps_plain_is_clean_and_readable():
    text = format_steps_plain(_sample_task())
    assert text.startswith("1. ")
    # The 0.5s gap between the click and the typing is long enough to
    # get its own interleaved "Wait/delay of ..." line, which bumps
    # the typed-text step to number 3 rather than 2.
    assert "2. Wait/delay of 500ms" in text
    assert "3. Typed" in text
    assert "(uncertain -- please review)" in text  # the low-confidence click
    assert "#" not in text                # no markdown title header
    assert "_(" not in text               # no markdown emphasis syntax
    assert "plain fmt test" not in text   # name shown separately, not duplicated here


def test_format_steps_plain_no_wait_line_for_short_gaps():
    task = Task([
        ClickEvent(t=0.0, x=5, y=5, pressed=True, context=None),
        # Well under the 0.15s wait-line threshold -- normal
        # back-to-back interaction, not a deliberate pause worth
        # calling out.
        TypedTextEvent(t=0.02, text="hi", char_times=[0.02, 0.03]),
    ], name="no wait test")
    text = format_steps_plain(task)
    assert "Wait/delay" not in text
    assert "2. Typed" in text


def test_format_steps_structured_matches_plain_lines_and_numbering():
    task = _sample_task()
    plain = format_steps_plain(task)
    structured = format_steps_structured(task)

    # Exactly the same set of lines, same order, same numbering as the
    # plain-text rendering -- see _iter_described_lines, the shared
    # source both are built from.
    plain_lines = plain.split("\n")
    assert len(structured) == len(plain_lines)
    assert structured[0]["lineNumber"] == 1
    assert structured[0]["text"] == "Left-clicked at position (5, 5)."
    assert structured[0]["lowConfidence"] is True
    assert structured[1]["isWaitLine"] is True
    assert structured[1]["text"] == "Wait/delay of 500ms"
    assert structured[2]["lineNumber"] == 3
    assert structured[2]["text"].startswith("Typed")


def test_format_steps_structured_gives_real_actions_a_timestamp():
    task = _sample_task()
    structured = format_steps_structured(task)

    click_entry = structured[0]
    assert click_entry["isWaitLine"] is False
    assert click_entry["timestampSeconds"] == 0.0
    assert click_entry["timestampLabel"] == "00:00:00"

    typed_entry = structured[2]
    assert typed_entry["timestampSeconds"] == 0.5
    assert typed_entry["timestampLabel"] == "00:00:00"  # rounds to the nearest second


def test_format_steps_structured_wait_lines_have_no_timestamp():
    task = _sample_task()
    structured = format_steps_structured(task)
    wait_entry = structured[1]
    assert wait_entry["isWaitLine"] is True
    assert wait_entry["timestampSeconds"] is None
    assert wait_entry["timestampLabel"] == ""


def test_format_steps_structured_later_timestamp_formats_correctly():
    task = Task([
        ClickEvent(t=0.0, x=5, y=5, pressed=True, context=None),
        ClickEvent(t=125.0, x=10, y=10, pressed=True,
                   context=None),  # 2 minutes, 5 seconds in
    ], name="later timestamp test")
    structured = format_steps_structured(task)
    assert structured[-1]["timestampSeconds"] == 125.0
    assert structured[-1]["timestampLabel"] == "00:02:05"


# -- eventType (Describe screen's action-type filter) --------------------------

def test_format_steps_structured_includes_event_type_for_real_actions():
    task = _sample_task()
    structured = format_steps_structured(task)
    assert structured[0]["eventType"] == "click"
    assert structured[2]["eventType"] == "typed_text"


def test_format_steps_structured_wait_lines_have_wait_event_type():
    task = _sample_task()
    structured = format_steps_structured(task)
    wait_entry = structured[1]
    assert wait_entry["isWaitLine"] is True
    assert wait_entry["eventType"] == "wait"


def test_format_steps_structured_event_type_covers_every_kind():
    """One of each real event type -- every single one must come back
    with the exact type string its own events.py dataclass declares
    (see events.py's own Literal["..."] type fields), so the frontend
    filter's category list can never silently drift out of sync with
    what the backend actually produces."""
    task = Task([
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        DragEvent(t=1.0, start_x=0, start_y=0, end_x=10, end_y=10, button="left",
                  path=[[1.0, 0.0, 0.0], [1.5, 10.0, 10.0]],
                  start_context=None, end_context=None),
        ScrollEvent(t=2.0, x=1, y=20, dx=0.0, dy=-1.0),
        MoveEvent(t=3.0, path=[[3.0, 0.0, 0.0], [3.2, 5.0, 5.0]]),
        KeyEvent(t=4.0, key="enter", pressed=True),
        TypedTextEvent(t=5.0, text="hi", char_times=[5.0, 5.1]),
        SpecialActionEvent(t=6.0, action_id="mute"),
    ], name="every event type test")
    structured = format_steps_structured(task)
    types_seen = [e["eventType"] for e in structured if not e["isWaitLine"]]
    assert types_seen == ["click", "drag", "scroll", "move", "key", "typed_text", "special_action"]


def test_action_type_labels_cover_every_possible_event_type():
    """The dropdown's own label map must have an entry for every
    eventType format_steps_structured can actually produce -- an
    unlabeled category would show up blank/broken in the filter UI."""
    from memory_asst.gui_helpers import ACTION_TYPE_LABELS
    possible_types = {"click", "drag", "scroll", "move", "key",
                       "typed_text", "special_action", "wait"}
    assert possible_types.issubset(set(ACTION_TYPE_LABELS.keys()))

