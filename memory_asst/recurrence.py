"""
Recurrence rules for Schedule: daily (every N days), weekly (on
specific weekdays), monthly (on one or more specific days of the
month), or yearly (on a specific month/day), each with an optional end
condition (after N occurrences, or on/after a specific date).

Kept in its own module, separate from webui_app.py's own scheduling
worker/persistence, since this is pure date arithmetic -- no
automation, no I/O, no locking -- and is exactly the kind of logic
worth being able to test in total isolation from everything else
Schedule does.

# Why a recurring item only ever has ONE future date computed at a time

_schedule_worker (webui_app.py) never pre-computes a whole list of
future run dates. Once a recurring item's current run finishes, the
worker asks this module for exactly one thing: the next occurrence (or
None, meaning the recurrence has now ended). This keeps a recurring
item exactly as bounded, storage-wise, as an ordinary one-shot item --
just with a "what's next" step added when a run finishes instead of
the item being removed outright -- rather than needing its own,
separate cleanup story for a rule that runs for years or gets edited
mid-stream.

# The day-of-month clamping decision

A monthly rule set to (say) the 31st doesn't exist in every month.
Confirmed choice (not this module's own call to make, but the product
decision it implements): CLAMP to that month's own real last day
(28-31, whatever it actually has) rather than skipping the month
entirely or rejecting the day at setup time. Skipping was considered
and rejected -- a monthly reminder that silently no-ops in a third of
all months defeats its own purpose more than a shifted-by-a-day date
would. webui_app.py's own setup flow is expected to warn the person
about this clamping (via a confirm dialog) before ever saving a rule
that uses day 29-31 -- see is_day_of_month_ambiguous below, which
exists specifically to drive that warning.

# Monthly recurrence supports MULTIPLE days, not just one

Reported real-life need: a twice-monthly task (payroll on the 1st and
15th, say) is common enough that requiring two entirely separate
scheduled items to express it would be a real gap. next_monthly_
occurrence takes a list of days and searches forward properly -- the
REST of the current month first (so [1, 15], sitting on day 1, lands
on day 15 next, not skipping all the way to next month's day 1), then
wraps to the next month's own earliest selected day only once nothing
in the current month still qualifies. This is the same "search
forward, don't just blindly skip a whole period" shape
next_weekly_occurrence already uses for the same reason.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from typing import Optional

# Python's own date.weekday() convention: 0=Monday ... 6=Sunday.
# Reused directly (not re-invented as 0=Sunday, the convention some
# other schedulers use) so a stored weekday number always means the
# same thing everywhere this touches Python's own datetime/calendar
# modules, with no translation layer to keep in sync.
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July",
               "August", "September", "October", "November", "December"]


def clamp_day_to_month(year: int, month: int, day: int) -> int:
    """See this module's own docstring for why clamping (not skipping,
    not rejecting) is the chosen behavior for a day-of-month rule that
    doesn't exist in every month."""
    last_day = calendar.monthrange(year, month)[1]
    return min(day, last_day)


def is_day_of_month_ambiguous(day: int) -> bool:
    """True for any day that ISN'T guaranteed to exist in every month
    (29, 30, 31) -- used by webui_app.py's own setup flow to decide
    whether to show a confirm-dialog warning about clamping before the
    person saves a MONTHLY recurrence using one of these days, rather
    than only discovering it happens the first time a short month
    comes around. For a YEARLY rule (a single, fixed month, not "could
    be any month") see is_day_of_month_ambiguous_for_month instead --
    this one is deliberately pessimistic across all twelve months,
    which is the right question for monthly but the wrong one for
    yearly (e.g. day 31 in a yearly-every-January rule is never
    actually ambiguous, since January always has 31 days)."""
    return day >= 29


def is_day_of_month_ambiguous_for_month(month: int, day: int) -> bool:
    """The yearly-recurrence equivalent of is_day_of_month_ambiguous --
    asks the question relative to ONE SPECIFIC, already-chosen month
    rather than "any month at all". February is the only month whose
    own real length varies year to year (28 or 29 -- a leap year), so
    it's handled on its own; every other month has a fixed length that
    never changes, so a day within that fixed length is never
    ambiguous for THAT month, even if it would be for others (e.g. day
    31 for January -- always valid -- vs day 31 for April -- never
    valid, always clamped)."""
    if month == 2:
        return day >= 29
    # Every other month's own length is constant across every year --
    # 2027 (an arbitrary non-leap year) works fine as the reference
    # here since February, the only variable one, was already handled
    # above and every other month ignores the year argument entirely.
    return day > calendar.monthrange(2027, month)[1]


def _add_month(year: int, month: int) -> tuple:
    month += 1
    if month > 12:
        month = 1
        year += 1
    return year, month


def interval_to_minutes(unit: str, value: int) -> int:
    """Converts an interval recurrence's own user-facing unit/value pair
    (e.g. unit="hours", value=2) into the single whole-minute count
    next_interval_occurrence itself actually works in. Kept as its own
    tiny boundary function -- rather than teaching next_interval_
    occurrence about "hours" as a concept -- so that function stays as
    simple and single-purpose as every other next_*_occurrence
    function here (just "add this much time to a datetime"), with the
    UI-facing unit distinction resolved once, on the way in, instead of
    threaded through the actual date arithmetic."""
    if unit == "hours":
        return value * 60
    return value


# UI-exposed floor: the smallest interval the Schedule setup form will
# actually accept for "every X minutes/hours". 1 minute is as fine-
# grained as a wall-clock timer can meaningfully mean anyway (anything
# smaller isn't really "a schedule" so much as "as fast as possible"),
# and there's deliberately no SEPARATE, stricter backend-only floor
# below this -- the actual safety concern a very short interval raises
# isn't "the number itself is too small", it's "the previous run might
# still be going when the next one comes due", and that's handled by
# the scheduler's own overlap protection (see webui_app.py's
# _advance_or_remove_finished_item -- an occurrence that's already due
# by the time the prior run finishes is skipped, logged, and never
# queued up to fire immediately after), not by refusing to accept a
# short interval in the first place. A second, more conservative
# backend minimum would only protect against a person typing "1" and
# meaning it -- overlap protection already makes that safe.
MIN_INTERVAL_MINUTES = 1


def next_interval_occurrence(current: datetime, interval_minutes: int) -> datetime:
    """The next datetime, exactly `interval_minutes` minutes after
    `current` -- the sub-day equivalent of next_daily_occurrence's own
    "every N days" math, just in minutes instead of whole days. Unlike
    every other recurrence type in this module (whose coarsest
    granularity is still "once a day"), an interval rule's own
    occurrences can be closer together than a single task/queue run
    might take to finish -- see MIN_INTERVAL_MINUTES's own comment for
    why that's a scheduler-level overlap-protection concern rather
    than something enforced by refusing a small interval here."""
    if interval_minutes < MIN_INTERVAL_MINUTES:
        raise ValueError(
            f"Interval recurrence: the interval must be at least {MIN_INTERVAL_MINUTES} minute.")
    return current + timedelta(minutes=interval_minutes)


def next_daily_occurrence(current: datetime, interval_days: int = 1) -> datetime:
    """The next datetime, `interval_days` days after `current`, same
    time-of-day -- interval_days=1 is plain "every day"; anything
    higher is "every N days" (every 2 days, every 3 days, ...), the
    same interval concept cron's own step syntax (*/N) expresses,
    just spelled out as a real, named field here instead of a cron
    string someone has to already know how to read."""
    if interval_days < 1:
        raise ValueError("Daily recurrence: interval must be at least 1 day.")
    return current + timedelta(days=interval_days)


def next_weekly_occurrence(current: datetime, weekdays: list,
                            interval_weeks: int = 1, anchor_date: Optional[date] = None) -> datetime:
    """The next datetime, strictly after `current`, whose weekday is
    one of `weekdays` (0=Monday..6=Sunday) -- same time-of-day as
    `current` every time, the same "alarm clock" convention
    gui_helpers.py's own next_occurrence already uses for one-shot
    items.

    interval_weeks/anchor_date: "every OTHER Monday" (interval_weeks=2)
    or any wider interval needs a fixed reference point to count
    weeks FROM -- anchor_date is that reference (the recurrence's own
    very first occurrence date, set once at creation and never moved,
    the same "first occurrence pins everything after it" convention
    recurrence.py's callers already rely on for monthly/yearly).
    interval_weeks=1 (the default, and the only case that mattered
    before this parameter existed) means every matching weekday of
    every single week, unchanged from the original behavior -- the
    week-interval check below is unconditionally true whenever
    interval_weeks is 1, regardless of anchor_date.

    Searches forward day by day (not modular arithmetic) -- bounded to
    interval_weeks*7 + 7 days, comfortably enough to find a real match
    even for a wide interval, since at most one full interval's worth
    of non-matching weeks can ever separate two genuine matches."""
    if not weekdays:
        raise ValueError("At least one weekday is required for a weekly recurrence.")
    if interval_weeks < 1:
        raise ValueError("Weekly recurrence: the week interval must be at least 1.")
    if anchor_date is None:
        anchor_date = current.date()

    candidate = current + timedelta(days=1)
    max_days = interval_weeks * 7 + 7
    for _ in range(max_days):
        if candidate.weekday() in weekdays:
            weeks_since_anchor = (candidate.date() - anchor_date).days // 7
            if weeks_since_anchor % interval_weeks == 0:
                return candidate
        candidate += timedelta(days=1)
    # Unreachable given the guards above (some weekday must exist, and
    # a matching week must occur, within interval_weeks*7 + 7 days) --
    # kept as a real raise rather than silently returning None, so a
    # genuine logic bug here would be loud rather than manifesting as
    # a recurring item that quietly stops recurring.
    raise ValueError("No matching weekday/week found -- check the weekday and interval settings.")


def next_monthly_occurrence(current: datetime, days_of_month: list) -> datetime:
    """The next datetime, strictly after `current`, whose day-of-month
    is one of `days_of_month` -- searches the REST of the current
    month first (so a rule selecting [1, 15], currently sitting on day
    1, correctly lands on day 15 of the SAME month next, rather than
    jumping all the way to next month's day 1), then wraps to the
    earliest selected day of the next month(s) once nothing left in
    the current month still qualifies. Each candidate day is clamped
    (see clamp_day_to_month) if that particular month is too short to
    have it. A single-day list (the original, still-supported shape)
    naturally degrades to "always advance to next month" -- the same
    behavior this function always had before multiple days were
    supported, since a single day can never still be ahead of itself
    within the same month it was just used in."""
    if not days_of_month:
        raise ValueError("At least one day of the month is required for a monthly recurrence.")
    days_of_month = sorted(set(days_of_month))

    year, month = current.year, current.month
    last_day = calendar.monthrange(year, month)[1]
    for day in days_of_month:
        candidate = current.replace(day=min(day, last_day))
        if candidate > current:
            return candidate

    # Nothing left this month -- advance to the next month's own
    # earliest selected day. Looped (not a single step) purely as a
    # defensive bound against a pathological all-clamped-to-the-same-
    # date run of short months -- in practice this always resolves on
    # the very first iteration, since a freshly-entered month can only
    # ever repeat a date already used if EVERY candidate day clamps to
    # the exact same value in back-to-back months, which real calendar
    # lengths don't actually allow for more than one step running.
    for _ in range(12):
        year, month = _add_month(year, month)
        last_day = calendar.monthrange(year, month)[1]
        candidate = current.replace(year=year, month=month, day=min(days_of_month[0], last_day))
        if candidate > current:
            return candidate
    raise ValueError("Could not find a next monthly occurrence within a year -- check the recurrence rule.")


def _weekday_dates_in_month(year: int, month: int, weekday: int) -> list:
    """Every date in `year`/`month` whose weekday matches `weekday`
    (0=Monday..6=Sunday), in calendar order -- e.g. every Monday in
    March 2026. Always 4 or 5 dates (never fewer -- even the shortest
    month, a 28-day February, has exactly 4 of every weekday)."""
    last_day = calendar.monthrange(year, month)[1]
    return [date(year, month, d) for d in range(1, last_day + 1)
            if date(year, month, d).weekday() == weekday]


def is_nth_weekday_ambiguous(nth: int) -> bool:
    """True only for nth=5 -- every month has AT LEAST four of any
    given weekday (even a 28-day February divides evenly into exactly
    four full weeks), so 1st through 4th always exist. A 5th only
    exists in some months for some weekdays, depending on how the
    month's own length lines up -- the one case worth warning about
    before saving a rule that uses it. "Last" (nth=-1) is never
    ambiguous either -- it always resolves to whichever occurrence
    (4th or 5th) actually is the last one, by construction, never
    something that could fail to exist."""
    return nth == 5


def nth_weekday_of_month(year: int, month: int, weekday: int, nth: int) -> date:
    """The actual calendar date of the `nth` occurrence of `weekday`
    in `year`/`month` -- nth=1..4 for 1st through 4th, nth=5 for the
    5th (only real in some months -- see is_nth_weekday_ambiguous),
    or nth=-1 for "the last one, whichever number that turns out to
    be". A 5th requested in a month that doesn't have one clamps to
    that month's own actual last occurrence instead (the 4th) --
    same clamp-rather-than-skip philosophy as day-of-month recurrence
    elsewhere in this module, for the same reason: silently doing
    nothing in some months defeats a recurring rule's own purpose
    more than landing one occurrence earlier would."""
    dates = _weekday_dates_in_month(year, month, weekday)
    if nth == -1:
        return dates[-1]
    index = min(nth, len(dates)) - 1
    return dates[index]


def next_nth_weekday_of_month_occurrence(current: datetime, weekday: int, nth: int) -> datetime:
    """The next datetime, strictly after `current`, on the `nth`
    occurrence of `weekday` in whichever month that turns out to be --
    e.g. "the first Monday" or "the last Friday" of every month.
    Always advances to at least the FOLLOWING month -- unlike
    multi-day monthly recurrence, there's only ever ONE such date per
    month, so the current occurrence already used up everything this
    month has to offer, the same way single-day monthly recurrence
    (and yearly) already always advance a full period."""
    year, month = _add_month(current.year, current.month)
    target = nth_weekday_of_month(year, month, weekday, nth)
    return current.replace(year=year, month=month, day=target.day)


def next_yearly_occurrence(current: datetime, month: int, day: int) -> datetime:
    """The next datetime, strictly after `current`, on `month`/`day` of
    whichever year that turns out to be -- clamped (see
    clamp_day_to_month) for the one case that actually varies year to
    year (day 29 of a February rule, only real in a leap year). Always
    advances to at least the FOLLOWING year, same "next means next
    period, not this one repeated" convention next_monthly_occurrence
    already uses -- a birthday/anniversary rule's own current
    occurrence already IS this year's date, so "next" always means
    next year's, not a still-future date later this same year."""
    year = current.year + 1
    clamped_day = clamp_day_to_month(year, month, day)
    return current.replace(year=year, month=month, day=clamped_day)


def compute_next_occurrence(current_start: datetime, recurrence: dict) -> Optional[datetime]:
    """The single entry point _schedule_worker calls once a recurring
    item's current run has finished (after incrementing
    recurrence["occurrences"] itself -- see this module's own
    docstring on why that increment is the caller's job, done exactly
    once per finished run regardless of what this function returns).
    Returns the next start_at, or None if the recurrence has now ended
    (an occurrence-count or end-date limit reached) -- None here is
    exactly what tells the caller to remove the item instead of
    rescheduling it, same as an ordinary one-shot item finishing.

    excluded_dates (optional, a set/list of `date` objects -- "skip
    Dec 25", a company holiday calendar, etc.): a candidate landing on
    one of these is never returned -- the search keeps advancing
    (using this same recurrence rule) until it finds a real, non-
    excluded date, exactly as if the excluded one had never been a
    valid occurrence of this rule in the first place. Deliberately
    does NOT count a skipped excluded date toward end_type="count" --
    a blacked-out date was never actually used, so it shouldn't
    consume one of the N runs someone asked for; only the
    caller's own single occurrences increment (done once per genuine
    finished run, before this function is ever called) affects that
    limit."""
    end_type = recurrence.get("end_type", "never")
    if end_type == "count":
        occurrences = recurrence.get("occurrences", 0)
        end_count = recurrence.get("end_count")
        if end_count is not None and occurrences >= end_count:
            return None

    excluded_dates = set(recurrence.get("excluded_dates") or [])
    candidate_start = current_start
    next_at = None
    for _ in range(MAX_FAST_FORWARD_STEPS):
        rtype = recurrence.get("type")
        if rtype == "daily":
            next_at = next_daily_occurrence(candidate_start, recurrence.get("interval_days", 1))
        elif rtype == "weekly":
            next_at = next_weekly_occurrence(
                candidate_start, recurrence.get("weekdays") or [],
                recurrence.get("interval_weeks", 1), recurrence.get("anchor_date"))
        elif rtype == "monthly":
            next_at = next_monthly_occurrence(candidate_start, recurrence["days_of_month"])
        elif rtype == "nth_weekday_of_month":
            next_at = next_nth_weekday_of_month_occurrence(
                candidate_start, recurrence["weekday"], recurrence["nth"])
        elif rtype == "yearly":
            next_at = next_yearly_occurrence(candidate_start, recurrence["month"], recurrence["day_of_month"])
        elif rtype == "interval":
            interval_minutes = interval_to_minutes(
                recurrence.get("interval_unit", "minutes"), recurrence.get("interval_value", 1))
            next_at = next_interval_occurrence(candidate_start, interval_minutes)
        else:
            raise ValueError(f"Unknown recurrence type: {rtype!r}")

        if not excluded_dates or next_at.date() not in excluded_dates:
            break
        candidate_start = next_at
    else:
        # Exhausted the safety cap -- e.g. an exclusion list that
        # (through some pathological combination) blocks every single
        # candidate this rule could ever produce. Treated the same as
        # a genuinely-ended recurrence rather than looping forever.
        return None

    if end_type == "date":
        end_date = recurrence.get("end_date")
        if end_date is not None and next_at.date() > end_date:
            return None

    return next_at


# Generous, not a realistic limit real usage should ever hit -- purely
# a last-resort safety net against fast_forward_recurrence looping
# forever if a future bug ever made compute_next_occurrence stop
# making real forward progress. An open-ended weekly schedule paused
# (or a closed app) for a full year is only ~52 steps -- comfortably
# beyond any realistic gap for daily/weekly/monthly/yearly rules,
# whose coarsest granularity is still "once a day".
#
# Interval recurrence (every N minutes/hours) is the one type that can
# actually approach this cap in a real, non-pathological scenario: at
# the finest supported grain (1 minute -- see recurrence.py's own
# MIN_INTERVAL_MINUTES), catching up a gap needs one step per missed
# minute. 200,000 steps comfortably covers multi-month app closures
# even at that finest grain (200,000 minutes is ~139 days) while still
# running well under a second (each step here is plain datetime math,
# not I/O) -- a one-time cost paid once, at app startup or resume, not
# on every worker tick.
MAX_FAST_FORWARD_STEPS = 200_000


def fast_forward_recurrence(recurrence: dict, current_start: datetime,
                             now: datetime) -> Optional[datetime]:
    """Given a recurring item's own last-known start_at and the real
    current time, steps the recurrence forward -- occurrence by
    occurrence, exactly as if each one had actually run and finished
    normally -- until it lands on a genuine future date, or the
    recurrence itself runs out somewhere in that catch-up (an
    occurrence-count or end-date limit reached). Returns the new
    future start_at, or None if the recurrence has ended.

    Shared by two callers that both face the identical underlying
    situation -- real time has passed without this item's own worker
    loop ever having gotten to check on it -- for two different
    reasons: schedule_persistence.py's own load_scheduled_items (the
    app was closed or crashed), and webui_app.py's own
    resume_scheduled_items (the item was deliberately paused). Neither
    case should silently fire the very instant it's noticed again --
    see this module's own docstring on the day-of-month clamping
    decision for the same underlying principle applied to time
    instead of calendar dates: the environment could be completely
    different from whenever this was actually due, so catching up to
    a genuine NEXT occurrence, rather than firing immediately for
    whatever's most overdue, is what stays safe either way.

    Mutates recurrence["occurrences"] in place (incrementing it once
    per stepped-through occurrence, the same bookkeeping
    compute_next_occurrence's own docstring already documents as the
    caller's job) -- callers pass in the SAME dict they intend to keep
    using afterward, not a throwaway copy."""
    for _ in range(MAX_FAST_FORWARD_STEPS):
        recurrence["occurrences"] = recurrence.get("occurrences", 0) + 1
        next_start = compute_next_occurrence(current_start, recurrence)
        if next_start is None:
            return None
        current_start = next_start
        if current_start > now:
            return current_start
    return None  # exhausted the safety cap -- treat as ended, not an infinite catch-up


def _ordinal_suffix(day: int) -> str:
    if 11 <= day % 100 <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def describe_recurrence(recurrence: Optional[dict]) -> str:
    """Human-readable summary for the Scheduled Items table -- e.g.
    "Weekly on Mon, Wed, Fri", "Monthly on the 15th", or "Monthly on
    the 31st (last day of shorter months) -- 3 of 10 runs". None (a
    plain one-shot item) describes as "Does not repeat", the same
    label the setup form itself uses for "no recurrence selected"."""
    if not recurrence:
        return "Does not repeat"

    rtype = recurrence.get("type")
    if rtype == "daily":
        interval = recurrence.get("interval_days", 1)
        base = "Daily" if interval == 1 else f"Every {interval} days"
    elif rtype == "weekly":
        names = [WEEKDAY_NAMES[d][:3] for d in sorted(recurrence.get("weekdays") or [])]
        interval = recurrence.get("interval_weeks", 1)
        prefix = "Weekly" if interval == 1 else f"Every {interval} weeks"
        base = f"{prefix} on {', '.join(names)}" if names else prefix
    elif rtype == "monthly":
        days = sorted(recurrence.get("days_of_month") or [recurrence.get("day_of_month", 1)])
        day_labels = [f"{d}{_ordinal_suffix(d)}" for d in days]
        base = f"Monthly on the {', '.join(day_labels)}"
        if any(is_day_of_month_ambiguous(d) for d in days):
            base += " (last day of shorter months)"
    elif rtype == "nth_weekday_of_month":
        weekday = recurrence.get("weekday", 0)
        nth = recurrence.get("nth", 1)
        ordinal = "last" if nth == -1 else f"{nth}{_ordinal_suffix(nth)}"
        base = f"Monthly on the {ordinal} {WEEKDAY_NAMES[weekday]}"
        if is_nth_weekday_ambiguous(nth):
            base += " (4th, if a month has no 5th)"
    elif rtype == "yearly":
        month = recurrence.get("month", 1)
        day = recurrence.get("day_of_month", 1)
        base = f"Yearly on {MONTH_NAMES[month - 1]} {day}{_ordinal_suffix(day)}"
        if is_day_of_month_ambiguous_for_month(month, day):
            base += " (Feb 29 -- leap years only)" if month == 2 else " (clamped to that month's last day)"
    elif rtype == "interval":
        unit = recurrence.get("interval_unit", "minutes")
        value = recurrence.get("interval_value", 1)
        unit_label = unit[:-1] if value == 1 else unit  # "minute" vs "minutes"
        base = f"Every {value} {unit_label}"
    else:
        return "Does not repeat"

    end_type = recurrence.get("end_type", "never")
    if end_type == "count":
        occurrences = recurrence.get("occurrences", 0)
        end_count = recurrence.get("end_count")
        base += f" -- {occurrences} of {end_count} runs"
    elif end_type == "date":
        end_date = recurrence.get("end_date")
        if end_date is not None:
            base += f" -- until {end_date.strftime('%b %d, %Y')}"

    excluded_dates = recurrence.get("excluded_dates")
    if excluded_dates:
        count = len(excluded_dates)
        base += f" ({count} date{'s' if count != 1 else ''} excluded)"

    return base
