from datetime import datetime, timedelta

from memory_asst import schedule_persistence as sp


def _sample_item(**overrides):
    item = {
        "token": "abcd1234",
        "kind": "task",
        "name": "my_task",
        "path": "/some/path/task.json",
        "repeat_count": 1,
        "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None,
        "status": "waiting",
    }
    item.update(overrides)
    return item


def test_save_and_load_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    item = _sample_item()
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert len(loaded) == 1
    assert loaded[0]["token"] == "abcd1234"
    assert loaded[0]["name"] == "my_task"
    assert loaded[0]["start_at"] == item["start_at"]
    assert loaded[0]["status"] == "waiting"


def test_load_returns_empty_list_when_no_file(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "does_not_exist.json")
    assert sp.load_scheduled_items() == []


def test_load_returns_empty_list_on_corrupt_json(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    path = tmp_path / "scheduled_items.json"
    monkeypatch.setattr(sp, "SCHEDULE_PATH", path)
    path.write_text("{not valid json")
    assert sp.load_scheduled_items() == []


def test_load_skips_malformed_entries_but_keeps_valid_ones(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    path = tmp_path / "scheduled_items.json"
    monkeypatch.setattr(sp, "SCHEDULE_PATH", path)

    valid = _sample_item(token="valid1")
    malformed = {"token": "broken", "kind": "task"}  # missing required fields
    sp.save_scheduled_items([valid])
    # Manually inject a malformed entry alongside the valid one.
    import json
    data = json.loads(path.read_text())
    data.append(malformed)
    path.write_text(json.dumps(data))

    loaded = sp.load_scheduled_items()
    assert len(loaded) == 1
    assert loaded[0]["token"] == "valid1"


def test_load_marks_past_deadline_items_as_missed_not_fired(monkeypatch, tmp_path):
    """Core safety behavior: an item whose whole window (stop_at, or
    start_at if there's no stop_at) has already passed must never be
    silently auto-fired on load -- see this module's own docstring."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    past_item = _sample_item(
        start_at=datetime.now() - timedelta(hours=2),
        stop_at=datetime.now() - timedelta(hours=1),
    )
    sp.save_scheduled_items([past_item])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["status"] == "missed"


def test_load_marks_stale_running_status_as_missed():
    """An item persisted mid-run (the app closed/crashed while it was
    actively executing) must never be trusted as still safely in
    progress -- always downgraded to "missed" on load, never resumed."""
    import json
    import tempfile
    from pathlib import Path as _Path
    tmp = _Path(tempfile.mkdtemp())
    import memory_asst.schedule_persistence as sp2
    sp2.SCHEDULE_DIR = tmp
    sp2.SCHEDULE_PATH = tmp / "scheduled_items.json"
    running_item = _sample_item(
        status="running",
        start_at=datetime.now() - timedelta(minutes=5),
    )
    sp2.save_scheduled_items([running_item])
    loaded = sp2.load_scheduled_items()
    assert loaded[0]["status"] == "missed"


def test_load_keeps_future_items_as_waiting(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    future_item = _sample_item(start_at=datetime.now() + timedelta(days=1))
    sp.save_scheduled_items([future_item])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["status"] == "waiting"


def test_load_keeps_open_ended_item_waiting_when_start_passed_but_stop_has_not(monkeypatch, tmp_path):
    """start_at already passed, but stop_at (the item's full window)
    hasn't -- the worker should still get a chance to pick this up
    normally, not have it pre-judged as missed."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    item = _sample_item(
        start_at=datetime.now() - timedelta(minutes=5),
        stop_at=datetime.now() + timedelta(hours=1),
    )
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["status"] == "waiting"


def test_stop_at_roundtrips_correctly_when_set(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stop_time = datetime.now() + timedelta(hours=2)
    item = _sample_item(stop_at=stop_time)
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["stop_at"] == stop_time


def test_clear_scheduled_items_removes_the_file(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    path = tmp_path / "scheduled_items.json"
    monkeypatch.setattr(sp, "SCHEDULE_PATH", path)
    sp.save_scheduled_items([_sample_item()])
    assert path.is_file()
    sp.clear_scheduled_items()
    assert not path.is_file()


def test_clear_scheduled_items_safe_when_file_does_not_exist(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "does_not_exist.json")
    sp.clear_scheduled_items()  # must not raise


def test_save_multiple_items_preserves_order(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    items = [_sample_item(token=f"item{i}") for i in range(5)]
    sp.save_scheduled_items(items)
    loaded = sp.load_scheduled_items()
    assert [i["token"] for i in loaded] == [f"item{i}" for i in range(5)]


# -- recurrence: roundtrip and fast-forward-on-load -----------------------------

def test_recurrence_roundtrips_including_end_date(monkeypatch, tmp_path):
    from datetime import date
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    item = _sample_item(recurrence={
        "type": "monthly", "day_of_month": 15, "end_type": "date",
        "end_date": date(2027, 6, 30), "occurrences": 2,
    })
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["recurrence"]["type"] == "monthly"
    assert loaded[0]["recurrence"]["day_of_month"] == 15
    assert loaded[0]["recurrence"]["end_date"] == date(2027, 6, 30)
    assert loaded[0]["recurrence"]["occurrences"] == 2


def test_one_shot_item_recurrence_field_is_none_after_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    sp.save_scheduled_items([_sample_item()])  # no recurrence key at all
    loaded = sp.load_scheduled_items()
    assert loaded[0]["recurrence"] is None


def test_stale_recurring_item_is_fast_forwarded_not_marked_missed(monkeypatch, tmp_path):
    """The core behavior this session added: a recurring item's own
    series is still valid even if the app was closed past one of its
    occurrences -- it gets advanced to its own next real future date,
    never marked "missed" the way a one-shot item in the same
    situation is."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(days=10)
    item = _sample_item(start_at=stale_start, recurrence={
        "type": "weekly", "weekdays": [stale_start.weekday()],
        "end_type": "never", "occurrences": 0,
    })
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert len(loaded) == 1
    assert loaded[0]["status"] == "waiting"
    assert loaded[0]["start_at"] > datetime.now()
    assert loaded[0]["recurrence"]["occurrences"] > 0


def test_stale_interval_recurring_item_fast_forwards_correctly_on_reboot(monkeypatch, tmp_path):
    """The reboot-survival scenario an interval rule is most likely to
    expose an edge case in: the app was closed for 3 hours with a
    10-minute interval rule -- must land on the next real FUTURE
    occurrence (not one still in the past, and not the very first
    stale one), never fire the ~18 missed occurrences it skipped past,
    and requires no special-casing in this module at all -- the same
    generic load_scheduled_items -> _fast_forward_recurring_item ->
    recurrence.fast_forward_recurrence path every other recurrence
    type already goes through."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(hours=3)
    item = _sample_item(start_at=stale_start, recurrence={
        "type": "interval", "interval_unit": "minutes", "interval_value": 10,
        "end_type": "never", "occurrences": 0,
    })
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert len(loaded) == 1
    assert loaded[0]["status"] == "waiting"
    assert loaded[0]["start_at"] > datetime.now()
    # Landed within one interval of "now", not overshooting far into
    # the future either -- confirms this found the very NEXT real
    # occurrence, not just some future one.
    assert loaded[0]["start_at"] - datetime.now() <= timedelta(minutes=10)
    # ~18 occurrences needed catching up over a 3-hour/10-minute gap.
    assert loaded[0]["recurrence"]["occurrences"] >= 18
    catchup = sp.pop_last_catchup()
    assert len(catchup) == 1
    assert catchup[0]["kind"] == "caught_up"


def test_stale_interval_recurring_item_with_a_multi_day_gap_fast_forwards_efficiently(monkeypatch, tmp_path):
    """A much longer real-world gap (a week) at the finest supported
    granularity (1 minute) is the case most likely to be slow if this
    were ever done in a way that cost real time per skipped occurrence
    -- confirms load_scheduled_items still resolves quickly (this is a
    one-time app-startup cost, but must not become a multi-second
    startup hang) and lands correctly."""
    import time as _time
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(days=7)
    item = _sample_item(start_at=stale_start, recurrence={
        "type": "interval", "interval_unit": "minutes", "interval_value": 1,
        "end_type": "never", "occurrences": 0,
    })
    sp.save_scheduled_items([item])
    t0 = _time.time()
    loaded = sp.load_scheduled_items()
    elapsed = _time.time() - t0
    assert len(loaded) == 1
    assert loaded[0]["start_at"] > datetime.now()
    assert loaded[0]["start_at"] - datetime.now() <= timedelta(minutes=1)
    assert elapsed < 5.0


def test_stale_interval_recurring_item_dropped_if_recurrence_ends_during_fast_forward(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(hours=3)
    item = _sample_item(start_at=stale_start, recurrence={
        "type": "interval", "interval_unit": "minutes", "interval_value": 10,
        "end_type": "count", "end_count": 2, "occurrences": 0,
    })
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert loaded == []


def test_paused_item_survives_a_restart_unchanged(monkeypatch, tmp_path):
    """Reported real bug this closes: load_scheduled_items had no
    concept of "paused" at all -- a genuinely paused item was
    unconditionally rewritten to "missed" or "waiting" on every
    restart, silently un-pausing itself. A paused item's own start_at
    (deliberately left untouched by pause_scheduled_items -- see that
    method's own docstring) must survive a reload completely as-is,
    even when it's now well in the past."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(days=5)
    item = _sample_item(start_at=stale_start, status="paused")
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert len(loaded) == 1
    assert loaded[0]["status"] == "paused"
    assert loaded[0]["start_at"] == stale_start


def test_missed_item_survives_a_restart_unchanged(monkeypatch, tmp_path):
    """Same reasoning as the paused case above -- "missed" is already
    the terminal, "something needs to look at this" state; reloading
    it must not somehow flip it back to "waiting" or re-derive
    anything about it."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(hours=3)
    item = _sample_item(start_at=stale_start, status="missed")
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["status"] == "missed"


def test_expired_item_survives_a_restart_unchanged(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(hours=2)
    item = _sample_item(start_at=stale_start, status="expired")
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["status"] == "expired"


def test_stale_recurring_item_dropped_if_recurrence_ends_during_fast_forward(monkeypatch, tmp_path):
    """If the recurrence would have genuinely finished (an occurrence-
    count limit reached) somewhere during the catch-up, the item is
    dropped on load entirely -- the same "it's actually finished"
    outcome a live-running schedule reaches on its own, not left
    behind as a dead, never-running row."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(days=30)
    item = _sample_item(start_at=stale_start, recurrence={
        "type": "weekly", "weekdays": [stale_start.weekday()],
        "end_type": "count", "end_count": 1, "occurrences": 1,
    })
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert loaded == []


def test_stale_recurring_item_shifts_stop_at_by_the_same_delta(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(days=10)
    stale_stop = stale_start + timedelta(hours=2)
    item = _sample_item(start_at=stale_start, stop_at=stale_stop, recurrence={
        "type": "weekly", "weekdays": [stale_start.weekday()],
        "end_type": "never", "occurrences": 0,
    })
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert (loaded[0]["stop_at"] - loaded[0]["start_at"]) == timedelta(hours=2)


def test_non_stale_recurring_item_is_left_alone(monkeypatch, tmp_path):
    """A recurring item whose current occurrence is still genuinely in
    the future must not be touched by the fast-forward logic at all."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    future_start = datetime.now() + timedelta(days=3)
    item = _sample_item(start_at=future_start, recurrence={
        "type": "weekly", "weekdays": [future_start.weekday()],
        "end_type": "never", "occurrences": 0,
    })
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["start_at"] == future_start
    assert loaded[0]["recurrence"]["occurrences"] == 0


# -- pop_last_catchup: what webui_app.py logs after a restart --------------

def test_pop_last_catchup_reports_a_missed_one_shot_item(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    past_item = _sample_item(
        name="my_missed_task",
        start_at=datetime.now() - timedelta(hours=2),
        stop_at=datetime.now() - timedelta(hours=1),
    )
    sp.save_scheduled_items([past_item])
    sp.load_scheduled_items()

    catchup = sp.pop_last_catchup()
    assert catchup == [{"kind": "missed", "name": "my_missed_task"}]
    # Popping clears it -- a second call with nothing new sees nothing.
    assert sp.pop_last_catchup() == []


def test_pop_last_catchup_reports_a_fast_forwarded_recurring_item(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(days=10)
    item = _sample_item(name="my_recurring_task", start_at=stale_start, recurrence={
        "type": "daily", "end_type": "never", "occurrences": 0,
    })
    sp.save_scheduled_items([item])
    sp.load_scheduled_items()

    catchup = sp.pop_last_catchup()
    assert catchup == [{"kind": "caught_up", "name": "my_recurring_task"}]


def test_pop_last_catchup_empty_when_nothing_stale(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    sp.save_scheduled_items([_sample_item()])  # start_at in the future -- see _sample_item
    sp.load_scheduled_items()
    assert sp.pop_last_catchup() == []


# -- missed_reason="interrupted_mid_run": genuinely-interrupted vs. -----------
# ordinary window-passed-while-closed (Gap 2) ---------------------------------

def test_running_one_shot_item_gets_interrupted_mid_run_missed_reason(monkeypatch, tmp_path):
    """An item found still marked "running" on disk means it was
    actually executing (clicking/typing/recording) when the app last
    closed -- almost certainly a crash or power loss, since an ordinary
    exit updates this status first. That must read very differently
    from an item that was simply never reached because its window
    passed while the app was closed -- see schedule_persistence.py's
    own new docstring section on this distinction."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    item = _sample_item(
        name="interrupted_task", status="running",
        start_at=datetime.now() - timedelta(minutes=5),
    )
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()

    assert loaded[0]["status"] == "missed"
    assert loaded[0]["missed_reason"] == "interrupted_mid_run"

    catchup = sp.pop_last_catchup()
    assert catchup == [{
        "kind": "missed", "name": "interrupted_task",
        "missed_reason": "interrupted_mid_run",
    }]


def test_ordinary_missed_one_shot_item_has_no_missed_reason(monkeypatch, tmp_path):
    """The pre-existing "window passed while the app was closed" case
    (never marked "running" in the first place) must NOT regress --
    it keeps getting the plain "missed" catchup entry, with no
    missed_reason key at all, exactly as before this feature existed."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    item = _sample_item(
        name="ordinary_missed_task",
        start_at=datetime.now() - timedelta(hours=2),
        stop_at=datetime.now() - timedelta(hours=1),
    )
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()

    assert loaded[0]["status"] == "missed"
    assert "missed_reason" not in loaded[0]

    catchup = sp.pop_last_catchup()
    assert catchup == [{"kind": "missed", "name": "ordinary_missed_task"}]


def test_running_recurring_item_fast_forwards_with_interrupted_mid_run_catchup(monkeypatch, tmp_path):
    """A RECURRING item found "running" is still fast-forwarded to its
    next real occurrence, exactly like an ordinary stale recurring
    item -- the series itself is fine, only one occurrence was ever
    actually cut off. But THAT occurrence's own catch-up log entry
    must still carry the distinct "interrupted mid-run" tag, not the
    generic "one or more occurrences were skipped" wording an ordinary
    window-passed catch-up gets."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    item = _sample_item(
        name="interrupted_recurring_task", status="running",
        start_at=datetime.now() - timedelta(minutes=5),
        recurrence={"type": "daily", "end_type": "never", "occurrences": 0},
    )
    sp.save_scheduled_items([item])
    loaded = sp.load_scheduled_items()

    # Fast-forwarded, not marked "missed" -- the series survives.
    assert loaded[0]["status"] == "waiting"
    assert loaded[0]["start_at"] > datetime.now()

    catchup = sp.pop_last_catchup()
    assert catchup == [{
        "kind": "caught_up", "name": "interrupted_recurring_task",
        "missed_reason": "interrupted_mid_run",
    }]


def test_ordinary_stale_recurring_item_catchup_has_no_missed_reason(monkeypatch, tmp_path):
    """Regression guard: an ordinary stale recurring item (never marked
    "running") must keep getting the plain "caught_up" entry with no
    missed_reason key, unchanged from before this feature existed."""
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    stale_start = datetime.now() - timedelta(days=10)
    item = _sample_item(name="ordinary_recurring_task", start_at=stale_start, recurrence={
        "type": "daily", "end_type": "never", "occurrences": 0,
    })
    sp.save_scheduled_items([item])
    sp.load_scheduled_items()

    catchup = sp.pop_last_catchup()
    assert catchup == [{"kind": "caught_up", "name": "ordinary_recurring_task"}]
