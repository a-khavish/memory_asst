from datetime import date, datetime, timedelta

import pytest

from memory_asst import recurrence


# -- clamp_day_to_month / is_day_of_month_ambiguous ---------------------------

def test_clamp_day_to_month_leaves_valid_days_unchanged():
    assert recurrence.clamp_day_to_month(2026, 1, 15) == 15


def test_clamp_day_to_month_clamps_31_in_a_30_day_month():
    assert recurrence.clamp_day_to_month(2026, 4, 31) == 30  # April has 30 days


def test_clamp_day_to_month_clamps_30_in_february_non_leap_year():
    assert recurrence.clamp_day_to_month(2026, 2, 30) == 28  # 2026 is not a leap year


def test_clamp_day_to_month_clamps_29_in_february_leap_year():
    assert recurrence.clamp_day_to_month(2028, 2, 29) == 29  # 2028 IS a leap year


def test_is_day_of_month_ambiguous():
    assert recurrence.is_day_of_month_ambiguous(29) is True
    assert recurrence.is_day_of_month_ambiguous(30) is True
    assert recurrence.is_day_of_month_ambiguous(31) is True
    assert recurrence.is_day_of_month_ambiguous(28) is False
    assert recurrence.is_day_of_month_ambiguous(1) is False


# -- next_weekly_occurrence ----------------------------------------------------

def test_next_weekly_occurrence_finds_next_matching_day():
    monday = datetime(2026, 1, 5, 9, 0, 0)
    assert monday.weekday() == 0
    next_at = recurrence.next_weekly_occurrence(monday, [0, 2, 4])  # Mon/Wed/Fri
    assert next_at == datetime(2026, 1, 7, 9, 0, 0)  # the following Wednesday
    assert next_at.weekday() == 2


def test_next_weekly_occurrence_wraps_to_next_week():
    friday = datetime(2026, 1, 9, 9, 0, 0)
    assert friday.weekday() == 4
    next_at = recurrence.next_weekly_occurrence(friday, [4])  # only Fridays
    assert next_at == datetime(2026, 1, 16, 9, 0, 0)


def test_next_weekly_occurrence_preserves_time_of_day():
    start = datetime(2026, 1, 5, 14, 30, 45)
    next_at = recurrence.next_weekly_occurrence(start, [1])  # Tuesday
    assert (next_at.hour, next_at.minute, next_at.second) == (14, 30, 45)


def test_next_weekly_occurrence_never_returns_the_same_day():
    """Even if `current`'s own weekday is in the target set, the next
    occurrence must be a future date, not today repeated."""
    monday = datetime(2026, 1, 5, 9, 0, 0)
    next_at = recurrence.next_weekly_occurrence(monday, [0])
    assert next_at == datetime(2026, 1, 12, 9, 0, 0)


def test_next_weekly_occurrence_requires_at_least_one_weekday():
    with pytest.raises(ValueError, match="weekday"):
        recurrence.next_weekly_occurrence(datetime(2026, 1, 5), [])


# -- next_weekly_occurrence: every N weeks --------------------------------------

def test_next_weekly_occurrence_every_other_week_skips_the_intervening_week():
    anchor = date(2026, 1, 5)  # a Monday -- the recurrence's own first occurrence
    start = datetime(2026, 1, 5, 9, 0, 0)
    next_at = recurrence.next_weekly_occurrence(start, [0], interval_weeks=2, anchor_date=anchor)
    assert next_at == datetime(2026, 1, 19, 9, 0, 0)  # Jan 12 skipped


def test_next_weekly_occurrence_every_other_week_continues_correctly_from_the_second_occurrence():
    anchor = date(2026, 1, 5)
    second = datetime(2026, 1, 19, 9, 0, 0)
    next_at = recurrence.next_weekly_occurrence(second, [0], interval_weeks=2, anchor_date=anchor)
    assert next_at == datetime(2026, 2, 2, 9, 0, 0)


def test_next_weekly_occurrence_interval_one_matches_original_every_week_behavior():
    """interval_weeks=1 (the default) must behave exactly like before
    this parameter existed -- every matching weekday, every week, no
    skipping."""
    start = datetime(2026, 1, 5, 9, 0, 0)
    next_at = recurrence.next_weekly_occurrence(start, [0, 2], interval_weeks=1)
    assert next_at == datetime(2026, 1, 7, 9, 0, 0)  # the very next Wednesday


def test_next_weekly_occurrence_rejects_invalid_interval():
    with pytest.raises(ValueError, match="interval"):
        recurrence.next_weekly_occurrence(datetime(2026, 1, 5), [0], interval_weeks=0)


# -- next_monthly_occurrence ---------------------------------------------------

def test_next_monthly_occurrence_normal_case():
    start = datetime(2026, 1, 15, 10, 0, 0)
    next_at = recurrence.next_monthly_occurrence(start, [15])
    assert next_at == datetime(2026, 2, 15, 10, 0, 0)


def test_next_monthly_occurrence_clamps_in_shorter_month():
    start = datetime(2026, 1, 31, 10, 0, 0)
    next_at = recurrence.next_monthly_occurrence(start, [31])
    assert next_at == datetime(2026, 2, 28, 10, 0, 0)  # Feb 2026 has 28 days


def test_next_monthly_occurrence_wraps_year():
    start = datetime(2026, 12, 15, 10, 0, 0)
    next_at = recurrence.next_monthly_occurrence(start, [15])
    assert next_at == datetime(2027, 1, 15, 10, 0, 0)


def test_next_monthly_occurrence_single_day_advances_to_next_month_once_used():
    """A single day already used THIS month (current sits exactly on
    it) correctly wraps to next month -- there's nothing left in the
    current month's own list to search forward to."""
    start = datetime(2026, 1, 15, 10, 0, 0)
    next_at = recurrence.next_monthly_occurrence(start, [15])
    assert next_at.month == 2


def test_next_monthly_occurrence_finds_a_still_upcoming_day_within_the_same_month():
    """Reported real-life need this generalization enables: a day
    that's STILL AHEAD within the current month (the item's own literal
    start date doesn't have to already equal one of the recurrence
    rule's own selected days -- see this module's own docstring on
    multi-day search) is found there, not skipped to next month the
    way single-day-only recurrence used to always do unconditionally."""
    start = datetime(2026, 1, 5, 10, 0, 0)
    next_at = recurrence.next_monthly_occurrence(start, [20])
    assert next_at == datetime(2026, 1, 20, 10, 0, 0)


def test_next_monthly_occurrence_multiple_days_finds_next_within_same_month():
    """The core twice-monthly (or more) use case: [1, 15], sitting on
    day 1, lands on day 15 of the SAME month next -- not jumping all
    the way to next month's day 1."""
    start = datetime(2026, 3, 1, 9, 0, 0)
    next_at = recurrence.next_monthly_occurrence(start, [1, 15])
    assert next_at == datetime(2026, 3, 15, 9, 0, 0)


def test_next_monthly_occurrence_multiple_days_wraps_after_the_last_one_this_month():
    start = datetime(2026, 3, 15, 9, 0, 0)
    next_at = recurrence.next_monthly_occurrence(start, [1, 15])
    assert next_at == datetime(2026, 4, 1, 9, 0, 0)


def test_next_monthly_occurrence_multiple_days_deduplicates_and_sorts():
    start = datetime(2026, 3, 1, 9, 0, 0)
    next_at = recurrence.next_monthly_occurrence(start, [15, 1, 15, 1])
    assert next_at == datetime(2026, 3, 15, 9, 0, 0)


def test_next_monthly_occurrence_requires_at_least_one_day():
    with pytest.raises(ValueError, match="At least one day"):
        recurrence.next_monthly_occurrence(datetime(2026, 1, 5), [])


# -- nth_weekday_of_month / next_nth_weekday_of_month_occurrence ---------------

def test_nth_weekday_of_month_first_monday():
    d = recurrence.nth_weekday_of_month(2026, 1, 0, 1)
    assert d == date(2026, 1, 5)


def test_nth_weekday_of_month_last_friday():
    d = recurrence.nth_weekday_of_month(2026, 1, 4, -1)
    assert d == date(2026, 1, 30)


def test_nth_weekday_of_month_fifth_clamps_when_it_doesnt_exist():
    """January 2026 has only 4 Mondays (5th, 12th, 19th, 26th) -- a
    "5th Monday" request clamps to the 4th (the last real one) rather
    than raising or skipping the month, same clamp philosophy as
    day-of-month recurrence."""
    d = recurrence.nth_weekday_of_month(2026, 1, 0, 5)
    assert d == date(2026, 1, 26)


def test_nth_weekday_of_month_fifth_when_it_genuinely_exists():
    # March 2026: Sundays fall on 1, 8, 15, 22, 29 -- a real 5th.
    d = recurrence.nth_weekday_of_month(2026, 3, 6, 5)
    assert d == date(2026, 3, 29)


def test_is_nth_weekday_ambiguous_only_true_for_five():
    assert recurrence.is_nth_weekday_ambiguous(1) is False
    assert recurrence.is_nth_weekday_ambiguous(4) is False
    assert recurrence.is_nth_weekday_ambiguous(5) is True
    assert recurrence.is_nth_weekday_ambiguous(-1) is False  # "last" is never ambiguous


def test_next_nth_weekday_of_month_occurrence_advances_a_full_month():
    start = datetime(2026, 1, 5, 9, 0, 0)  # first Monday of January
    next_at = recurrence.next_nth_weekday_of_month_occurrence(start, 0, 1)
    assert next_at == datetime(2026, 2, 2, 9, 0, 0)  # first Monday of February


def test_next_nth_weekday_of_month_occurrence_last_weekday():
    start = datetime(2026, 1, 30, 9, 0, 0)  # last Friday of January
    next_at = recurrence.next_nth_weekday_of_month_occurrence(start, 4, -1)
    assert next_at == datetime(2026, 2, 27, 9, 0, 0)  # last Friday of February


# -- next_yearly_occurrence -----------------------------------------------------

def test_next_yearly_occurrence_normal_case():
    start = datetime(2026, 3, 15, 9, 0, 0)
    next_at = recurrence.next_yearly_occurrence(start, 3, 15)
    assert next_at == datetime(2027, 3, 15, 9, 0, 0)


def test_next_yearly_occurrence_always_advances_at_least_one_year():
    """Same convention as monthly: even if month/day would still be a
    future date later THIS year, "next" always means next year's."""
    start = datetime(2026, 1, 5, 9, 0, 0)
    next_at = recurrence.next_yearly_occurrence(start, 11, 20)  # Nov 20 hasn't happened yet in 2026
    assert next_at.year == 2027


def test_next_yearly_occurrence_clamps_feb_29_in_a_non_leap_year():
    start = datetime(2028, 2, 29, 9, 0, 0)  # 2028 is a leap year
    next_at = recurrence.next_yearly_occurrence(start, 2, 29)
    assert next_at == datetime(2029, 2, 28, 9, 0, 0)  # 2029 is not a leap year


def test_next_yearly_occurrence_finds_the_next_leap_year_correctly():
    start = datetime(2024, 2, 29, 9, 0, 0)  # 2024 is a leap year
    next_at = recurrence.next_yearly_occurrence(start, 2, 29)
    assert next_at == datetime(2025, 2, 28, 9, 0, 0)


def test_next_yearly_occurrence_clamps_day_31_in_a_30_day_month():
    start = datetime(2026, 4, 30, 9, 0, 0)
    next_at = recurrence.next_yearly_occurrence(start, 4, 31)
    assert next_at == datetime(2027, 4, 30, 9, 0, 0)


# -- is_day_of_month_ambiguous_for_month ----------------------------------------

def test_is_day_of_month_ambiguous_for_month_january_31_is_never_ambiguous():
    assert recurrence.is_day_of_month_ambiguous_for_month(1, 31) is False


def test_is_day_of_month_ambiguous_for_month_april_31_is_always_ambiguous():
    assert recurrence.is_day_of_month_ambiguous_for_month(4, 31) is True


def test_is_day_of_month_ambiguous_for_month_february_29_is_ambiguous():
    assert recurrence.is_day_of_month_ambiguous_for_month(2, 29) is True


def test_is_day_of_month_ambiguous_for_month_february_28_is_not_ambiguous():
    assert recurrence.is_day_of_month_ambiguous_for_month(2, 28) is False


# -- compute_next_occurrence: end conditions -----------------------------------

def test_compute_next_occurrence_weekly_no_end():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "weekly", "weekdays": [0], "end_type": "never", "occurrences": 0}
    next_at = recurrence.compute_next_occurrence(start, r)
    assert next_at == datetime(2026, 1, 12, 9, 0, 0)


def test_compute_next_occurrence_monthly_no_end():
    start = datetime(2026, 1, 15, 9, 0, 0)
    r = {"type": "monthly", "days_of_month": [15], "end_type": "never", "occurrences": 0}
    next_at = recurrence.compute_next_occurrence(start, r)
    assert next_at == datetime(2026, 2, 15, 9, 0, 0)


def test_compute_next_occurrence_daily_no_end():
    start = datetime(2026, 1, 15, 9, 0, 0)
    r = {"type": "daily", "interval_days": 1, "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 1, 16, 9, 0, 0)


def test_compute_next_occurrence_daily_every_n_days():
    start = datetime(2026, 1, 15, 9, 0, 0)
    r = {"type": "daily", "interval_days": 5, "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 1, 20, 9, 0, 0)


def test_compute_next_occurrence_monthly_multiple_days():
    start = datetime(2026, 3, 1, 9, 0, 0)
    r = {"type": "monthly", "days_of_month": [1, 15], "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 3, 15, 9, 0, 0)


def test_compute_next_occurrence_weekly_every_other_week():
    anchor = date(2026, 1, 5)
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "weekly", "weekdays": [0], "interval_weeks": 2, "anchor_date": anchor,
         "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 1, 19, 9, 0, 0)


def test_compute_next_occurrence_nth_weekday_of_month():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "nth_weekday_of_month", "weekday": 0, "nth": 1, "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 2, 2, 9, 0, 0)


def test_compute_next_occurrence_nth_weekday_of_month_ends_by_count():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "nth_weekday_of_month", "weekday": 0, "nth": 1,
         "end_type": "count", "end_count": 2, "occurrences": 2}
    assert recurrence.compute_next_occurrence(start, r) is None


def test_compute_next_occurrence_ends_when_count_reached():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "weekly", "weekdays": [0], "end_type": "count", "end_count": 3, "occurrences": 3}
    assert recurrence.compute_next_occurrence(start, r) is None


def test_compute_next_occurrence_continues_when_count_not_reached():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "weekly", "weekdays": [0], "end_type": "count", "end_count": 5, "occurrences": 2}
    assert recurrence.compute_next_occurrence(start, r) is not None


def test_compute_next_occurrence_ends_when_past_end_date():
    start = datetime(2026, 1, 5, 9, 0, 0)  # a Monday
    r = {"type": "weekly", "weekdays": [0], "end_type": "date", "end_date": date(2026, 1, 8)}
    # next occurrence would be Jan 12, which is after the end date
    assert recurrence.compute_next_occurrence(start, r) is None


def test_compute_next_occurrence_continues_when_before_end_date():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "weekly", "weekdays": [0], "end_type": "date", "end_date": date(2026, 6, 1)}
    assert recurrence.compute_next_occurrence(start, r) is not None


def test_compute_next_occurrence_unknown_type_raises():
    with pytest.raises(ValueError, match="Unknown recurrence type"):
        recurrence.compute_next_occurrence(datetime(2026, 1, 5), {"type": "biweekly"})


def test_compute_next_occurrence_yearly_no_end():
    start = datetime(2026, 3, 15, 9, 0, 0)
    r = {"type": "yearly", "month": 3, "day_of_month": 15, "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2027, 3, 15, 9, 0, 0)


def test_compute_next_occurrence_yearly_ends_when_past_end_date():
    start = datetime(2026, 3, 15, 9, 0, 0)
    r = {"type": "yearly", "month": 3, "day_of_month": 15, "end_type": "date",
         "end_date": date(2026, 12, 31)}
    assert recurrence.compute_next_occurrence(start, r) is None


# -- describe_recurrence --------------------------------------------------------

def test_describe_recurrence_none_is_does_not_repeat():
    assert recurrence.describe_recurrence(None) == "Does not repeat"
    assert recurrence.describe_recurrence({}) == "Does not repeat"


def test_describe_recurrence_weekly():
    r = {"type": "weekly", "weekdays": [0, 2, 4]}
    assert recurrence.describe_recurrence(r) == "Weekly on Mon, Wed, Fri"


def test_describe_recurrence_monthly_normal_day():
    r = {"type": "monthly", "days_of_month": [15]}
    assert recurrence.describe_recurrence(r) == "Monthly on the 15th"


def test_describe_recurrence_monthly_multiple_days():
    r = {"type": "monthly", "days_of_month": [1, 15]}
    assert recurrence.describe_recurrence(r) == "Monthly on the 1st, 15th"


def test_describe_recurrence_weekly_every_other_week():
    r = {"type": "weekly", "weekdays": [0], "interval_weeks": 2}
    assert recurrence.describe_recurrence(r) == "Every 2 weeks on Mon"


def test_describe_recurrence_weekly_interval_one_omits_every_wording():
    r = {"type": "weekly", "weekdays": [0], "interval_weeks": 1}
    assert recurrence.describe_recurrence(r) == "Weekly on Mon"


def test_describe_recurrence_nth_weekday_first():
    r = {"type": "nth_weekday_of_month", "weekday": 0, "nth": 1}
    assert recurrence.describe_recurrence(r) == "Monthly on the 1st Monday"


def test_describe_recurrence_nth_weekday_last():
    r = {"type": "nth_weekday_of_month", "weekday": 4, "nth": -1}
    assert recurrence.describe_recurrence(r) == "Monthly on the last Friday"


def test_describe_recurrence_nth_weekday_fifth_mentions_fallback():
    r = {"type": "nth_weekday_of_month", "weekday": 0, "nth": 5}
    desc = recurrence.describe_recurrence(r)
    assert "5th Monday" in desc
    assert "4th, if a month has no 5th" in desc


def test_describe_recurrence_monthly_ambiguous_day_mentions_clamping():
    r = {"type": "monthly", "days_of_month": [31]}
    desc = recurrence.describe_recurrence(r)
    assert "31st" in desc
    assert "last day of shorter months" in desc


def test_describe_recurrence_yearly_normal():
    r = {"type": "yearly", "month": 3, "day_of_month": 15}
    assert recurrence.describe_recurrence(r) == "Yearly on March 15th"


def test_describe_recurrence_yearly_feb_29_mentions_leap_years():
    r = {"type": "yearly", "month": 2, "day_of_month": 29}
    desc = recurrence.describe_recurrence(r)
    assert "February 29th" in desc
    assert "leap years only" in desc


def test_describe_recurrence_yearly_clamped_day_mentions_clamping():
    r = {"type": "yearly", "month": 4, "day_of_month": 31}
    desc = recurrence.describe_recurrence(r)
    assert "April 31st" in desc
    assert "clamped" in desc


def test_describe_recurrence_ordinal_suffixes():
    assert "1st" in recurrence.describe_recurrence({"type": "monthly", "days_of_month": [1]})
    assert "2nd" in recurrence.describe_recurrence({"type": "monthly", "days_of_month": [2]})
    assert "3rd" in recurrence.describe_recurrence({"type": "monthly", "days_of_month": [3]})
    assert "11th" in recurrence.describe_recurrence({"type": "monthly", "days_of_month": [11]})
    assert "21st" in recurrence.describe_recurrence({"type": "monthly", "days_of_month": [21]})


def test_describe_recurrence_with_end_count():
    r = {"type": "weekly", "weekdays": [0], "end_type": "count", "end_count": 10, "occurrences": 3}
    desc = recurrence.describe_recurrence(r)
    assert "3 of 10 runs" in desc


def test_describe_recurrence_with_end_date():
    r = {"type": "monthly", "days_of_month": [1], "end_type": "date", "end_date": date(2026, 12, 31)}
    desc = recurrence.describe_recurrence(r)
    assert "until Dec 31, 2026" in desc


# -- excluded_dates (blackout dates) --------------------------------------------

def test_compute_next_occurrence_skips_a_single_excluded_date():
    start = datetime(2026, 12, 24, 9, 0, 0)
    r = {"type": "daily", "interval_days": 1, "end_type": "never", "occurrences": 0,
         "excluded_dates": {date(2026, 12, 25)}}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 12, 26, 9, 0, 0)


def test_compute_next_occurrence_skips_several_consecutive_excluded_dates():
    start = datetime(2026, 12, 24, 9, 0, 0)
    r = {"type": "daily", "interval_days": 1, "end_type": "never", "occurrences": 0,
         "excluded_dates": {date(2026, 12, 25), date(2026, 12, 26), date(2026, 12, 27)}}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 12, 28, 9, 0, 0)


def test_compute_next_occurrence_no_exclusions_is_unchanged():
    start = datetime(2026, 12, 24, 9, 0, 0)
    r = {"type": "daily", "interval_days": 1, "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 12, 25, 9, 0, 0)


def test_compute_next_occurrence_excluded_dates_work_with_weekly():
    # A Monday-only weekly rule, with the very next Monday excluded --
    # must skip to the following one.
    start = datetime(2026, 1, 5, 9, 0, 0)  # a Monday
    next_monday = date(2026, 1, 12)
    r = {"type": "weekly", "weekdays": [0], "interval_weeks": 1, "end_type": "never",
         "occurrences": 0, "excluded_dates": {next_monday}}
    result = recurrence.compute_next_occurrence(start, r)
    assert result == datetime(2026, 1, 19, 9, 0, 0)


def test_excluded_date_does_not_count_toward_occurrence_limit():
    """A blacked-out date was never actually used, so skipping it must
    not consume one of the N runs someone asked for -- only the
    caller's own occurrences increment (done once per genuine
    finished run) affects the count=N limit."""
    start = datetime(2026, 12, 24, 9, 0, 0)
    r = {"type": "daily", "interval_days": 1, "end_type": "count", "end_count": 2,
         "occurrences": 1, "excluded_dates": {date(2026, 12, 25)}}
    # occurrences (1) < end_count (2) -- still has runs left, so this
    # must still find a real next date (Dec 26), not bail out early
    # just because a skip happened along the way.
    result = recurrence.compute_next_occurrence(start, r)
    assert result == datetime(2026, 12, 26, 9, 0, 0)


def test_excluded_dates_long_list_still_finds_a_valid_date_beyond_it():
    """A long-but-finite exclusion list doesn't stop the search --
    only the safety cap (MAX_FAST_FORWARD_STEPS) does. 1100 excluded
    weeks (~21 years) is well within that cap, so a real date beyond
    the exclusion list must still be found, not treated as ended."""
    start = datetime(2026, 1, 5, 9, 0, 0)  # a Monday
    excluded = {date(2026, 1, 5) + timedelta(days=7 * i) for i in range(1, 1100)}
    r = {"type": "weekly", "weekdays": [0], "interval_weeks": 1, "end_type": "never",
         "occurrences": 0, "excluded_dates": excluded}
    result = recurrence.compute_next_occurrence(start, r)
    assert result is not None
    assert result.date() not in excluded


def test_excluded_dates_that_block_every_candidate_within_the_cap_ends_gracefully():
    """A pathological exclusion list covering every candidate within
    the safety cap's own search window must not loop forever -- ends
    the same as a genuinely-finished recurrence."""
    start = datetime(2026, 1, 5, 9, 0, 0)  # a Monday
    excluded = {date(2026, 1, 5) + timedelta(days=7 * i)
                for i in range(1, recurrence.MAX_FAST_FORWARD_STEPS + 10)}
    r = {"type": "weekly", "weekdays": [0], "interval_weeks": 1, "end_type": "never",
         "occurrences": 0, "excluded_dates": excluded}
    assert recurrence.compute_next_occurrence(start, r) is None


def test_describe_recurrence_mentions_excluded_date_count():
    r = {"type": "daily", "interval_days": 1, "excluded_dates": {date(2026, 12, 25), date(2026, 12, 31)}}
    desc = recurrence.describe_recurrence(r)
    assert "2 dates excluded" in desc


def test_describe_recurrence_singular_excluded_date():
    r = {"type": "daily", "interval_days": 1, "excluded_dates": {date(2026, 12, 25)}}
    desc = recurrence.describe_recurrence(r)
    assert "1 date excluded" in desc


def test_describe_recurrence_no_exclusion_mention_when_empty():
    r = {"type": "daily", "interval_days": 1}
    desc = recurrence.describe_recurrence(r)
    assert "excluded" not in desc


# -- interval_to_minutes ---------------------------------------------------------

def test_interval_to_minutes_minutes_unit_passes_through():
    assert recurrence.interval_to_minutes("minutes", 15) == 15


def test_interval_to_minutes_hours_unit_multiplies_by_sixty():
    assert recurrence.interval_to_minutes("hours", 2) == 120


# -- next_interval_occurrence -----------------------------------------------------

def test_next_interval_occurrence_every_fifteen_minutes():
    start = datetime(2026, 1, 5, 9, 0, 0)
    next_at = recurrence.next_interval_occurrence(start, 15)
    assert next_at == datetime(2026, 1, 5, 9, 15, 0)


def test_next_interval_occurrence_every_two_hours_via_minutes():
    start = datetime(2026, 1, 5, 9, 0, 0)
    next_at = recurrence.next_interval_occurrence(start, recurrence.interval_to_minutes("hours", 2))
    assert next_at == datetime(2026, 1, 5, 11, 0, 0)


def test_next_interval_occurrence_crosses_a_day_boundary():
    start = datetime(2026, 1, 5, 23, 50, 0)
    next_at = recurrence.next_interval_occurrence(start, 20)
    assert next_at == datetime(2026, 1, 6, 0, 10, 0)


def test_next_interval_occurrence_rejects_zero():
    with pytest.raises(ValueError, match="at least"):
        recurrence.next_interval_occurrence(datetime(2026, 1, 5), 0)


def test_next_interval_occurrence_rejects_negative():
    with pytest.raises(ValueError, match="at least"):
        recurrence.next_interval_occurrence(datetime(2026, 1, 5), -5)


def test_next_interval_occurrence_accepts_the_documented_minimum():
    """1 minute is MIN_INTERVAL_MINUTES -- the UI-exposed floor -- and
    must be accepted, not just values above it."""
    start = datetime(2026, 1, 5, 9, 0, 0)
    next_at = recurrence.next_interval_occurrence(start, recurrence.MIN_INTERVAL_MINUTES)
    assert next_at == datetime(2026, 1, 5, 9, 1, 0)


# -- compute_next_occurrence: interval type ---------------------------------------

def test_compute_next_occurrence_interval_minutes():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 15,
         "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 1, 5, 9, 15, 0)


def test_compute_next_occurrence_interval_hours():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "interval", "interval_unit": "hours", "interval_value": 2,
         "end_type": "never", "occurrences": 0}
    assert recurrence.compute_next_occurrence(start, r) == datetime(2026, 1, 5, 11, 0, 0)


def test_compute_next_occurrence_interval_ends_by_count():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "count", "end_count": 3, "occurrences": 3}
    assert recurrence.compute_next_occurrence(start, r) is None


def test_compute_next_occurrence_interval_continues_when_count_not_reached():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "count", "end_count": 5, "occurrences": 2}
    next_at = recurrence.compute_next_occurrence(start, r)
    assert next_at == datetime(2026, 1, 5, 9, 10, 0)


def test_compute_next_occurrence_interval_ends_by_date():
    start = datetime(2026, 1, 5, 23, 55, 0)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "date", "end_date": date(2026, 1, 5)}
    # next occurrence would be Jan 6 00:05, which is after the end date
    assert recurrence.compute_next_occurrence(start, r) is None


def test_compute_next_occurrence_interval_continues_when_before_end_date():
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "date", "end_date": date(2026, 6, 1)}
    assert recurrence.compute_next_occurrence(start, r) is not None


def test_compute_next_occurrence_interval_rejects_below_the_minimum():
    """compute_next_occurrence itself doesn't pre-validate -- it's the
    caller's (webui_app.py's setup flow) job to reject a too-small
    interval before ever saving one -- but a rule that somehow got a
    sub-minimum value in anyway must still raise here, the same
    ValueError next_interval_occurrence itself already raises, rather
    than silently doing something else."""
    start = datetime(2026, 1, 5, 9, 0, 0)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 0,
         "end_type": "never", "occurrences": 0}
    with pytest.raises(ValueError, match="at least"):
        recurrence.compute_next_occurrence(start, r)


# -- describe_recurrence: interval type -------------------------------------------

def test_describe_recurrence_interval_minutes_plural():
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 15}
    assert recurrence.describe_recurrence(r) == "Every 15 minutes"


def test_describe_recurrence_interval_minutes_singular():
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 1}
    assert recurrence.describe_recurrence(r) == "Every 1 minute"


def test_describe_recurrence_interval_hours_plural():
    r = {"type": "interval", "interval_unit": "hours", "interval_value": 2}
    assert recurrence.describe_recurrence(r) == "Every 2 hours"


def test_describe_recurrence_interval_hours_singular():
    r = {"type": "interval", "interval_unit": "hours", "interval_value": 1}
    assert recurrence.describe_recurrence(r) == "Every 1 hour"


def test_describe_recurrence_interval_with_end_count():
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "count", "end_count": 5, "occurrences": 2}
    desc = recurrence.describe_recurrence(r)
    assert desc == "Every 10 minutes -- 2 of 5 runs"


# -- fast_forward_recurrence: interval catch-up (reboot/pause survival) -----------

def test_fast_forward_recurrence_interval_catches_up_a_few_hours_gap():
    """The exact scenario this feature exists for: the app is closed
    for 3 hours with a 10-minute interval rule -- must land on the
    next real FUTURE occurrence, not on one still in the past, and
    must not actually iterate through all ~18 skipped occurrences in
    a way a caller would ever notice (see the timing assertion
    below)."""
    start = datetime(2026, 1, 5, 9, 0, 0)
    now = start + timedelta(hours=3)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "never", "occurrences": 0}
    import time as _time
    t0 = _time.time()
    next_at = recurrence.fast_forward_recurrence(r, start, now)
    elapsed = _time.time() - t0
    assert next_at is not None
    assert next_at > now
    # The very next 10-minute tick strictly after the 3-hour mark.
    assert next_at == datetime(2026, 1, 5, 12, 10, 0)
    # 3 hours / 10 minutes = 18 ticks exactly land ON the 3-hour mark
    # (not strictly after it), so a 19th tick (12:10) is the one that's
    # actually strictly in the future -- 19 occurrences stepped through.
    assert r["occurrences"] == 19
    assert elapsed < 1.0


def test_fast_forward_recurrence_interval_catches_up_a_multi_day_gap_efficiently():
    """A much longer real-world gap (a week, at a 1-minute interval --
    the finest supported granularity) is the case most likely to be
    slow if this were ever done one real-time-costly step at a time;
    confirms it still resolves quickly and lands on a genuine future
    occurrence, not still in the past and not overshooting it either."""
    start = datetime(2026, 1, 5, 9, 0, 0)
    now = start + timedelta(days=7)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 1,
         "end_type": "never", "occurrences": 0}
    import time as _time
    t0 = _time.time()
    next_at = recurrence.fast_forward_recurrence(r, start, now)
    elapsed = _time.time() - t0
    assert next_at is not None
    assert next_at > now
    assert next_at - now <= timedelta(minutes=1)
    assert elapsed < 5.0


def test_fast_forward_recurrence_interval_ends_by_count_during_catchup():
    start = datetime(2026, 1, 5, 9, 0, 0)
    now = start + timedelta(hours=3)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "count", "end_count": 5, "occurrences": 0}
    # Only 5 occurrences ever allowed -- the 3-hour gap needs 18, so
    # the recurrence runs out long before reaching a real future time.
    assert recurrence.fast_forward_recurrence(r, start, now) is None


def test_fast_forward_recurrence_interval_ends_by_date_during_catchup():
    start = datetime(2026, 1, 5, 23, 0, 0)
    now = start + timedelta(hours=2)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "date", "end_date": date(2026, 1, 5)}
    # Every occurrence past midnight Jan 6 is beyond the end date --
    # the gap crosses midnight, so this must end, not catch up.
    assert recurrence.fast_forward_recurrence(r, start, now) is None


def test_fast_forward_recurrence_interval_continues_within_a_generous_end_count():
    start = datetime(2026, 1, 5, 9, 0, 0)
    now = start + timedelta(hours=3)
    r = {"type": "interval", "interval_unit": "minutes", "interval_value": 10,
         "end_type": "count", "end_count": 100, "occurrences": 0}
    next_at = recurrence.fast_forward_recurrence(r, start, now)
    assert next_at == datetime(2026, 1, 5, 12, 10, 0)
    assert r["occurrences"] == 19
