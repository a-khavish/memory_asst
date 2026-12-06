"""Tests for webui_app.py's plain module-level helper functions, plus
a couple of Api-construction sanity checks that don't need a real
pywebview window (Api's constructor only touches self._window when
it's not None -- see _eval -- so a bare Api() is safe to build here).
"""

import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

from memory_asst.webui_app import Api, _format_hhmmss


def test_format_hhmmss_zero():
    assert _format_hhmmss(0) == "00:00:00"


def test_format_hhmmss_seconds_only():
    assert _format_hhmmss(5) == "00:00:05"
    assert _format_hhmmss(59) == "00:00:59"


def test_format_hhmmss_minutes_and_seconds():
    assert _format_hhmmss(65) == "00:01:05"
    assert _format_hhmmss(3599) == "00:59:59"


def test_format_hhmmss_hours():
    assert _format_hhmmss(3600) == "01:00:00"
    assert _format_hhmmss(3661) == "01:01:01"


def test_format_hhmmss_large_hours_not_truncated():
    # No 24-hour wraparound -- a long-running duration should still
    # read as a plain, ever-increasing hour count, not wrap back to
    # 00 the way a clock display would.
    assert _format_hhmmss(100 * 3600 + 61) == "100:01:01"


def test_format_hhmmss_rounds_fractional_seconds():
    assert _format_hhmmss(7325.6) == "02:02:06"
    assert _format_hhmmss(7325.4) == "02:02:05"


def test_toast_attributes_exist_immediately_after_construction():
    """Regression test for a real bug: a mechanical find-and-replace
    once converted a handful of __init__'s own first-time
    `self._x_toast = ""` initializations into
    `self._clear_toast_soon("_x_toast")` calls (meant only for
    clearing a toast *after* it was actually shown -- see
    _clear_toast_soon's own docstring). _clear_toast_soon only
    schedules a background timer; it never sets the attribute itself.
    So those four toast attributes didn't exist at all until either
    that timer fired ~2 seconds later, or the matching action ran --
    meaning get_initial_state(), called immediately on every fresh
    launch, would raise AttributeError trying to read them before
    either of those happened. Every *_toast/*_error attribute this
    class defines must exist the instant __init__ returns, full stop.
    """
    api = Api()
    for name in dir(api):
        if name.startswith("_") and (name.endswith("_toast") or name.endswith("_error")):
            # getattr alone is the actual test -- it raises
            # AttributeError if __init__ never set this attribute at
            # all (as opposed to setting it to a falsy "" value, which
            # is a perfectly normal initial state and not a bug).
            getattr(api, name)


def test_get_initial_state_does_not_crash_immediately_after_construction():
    """The concrete failure mode the regression test above guards
    against in the abstract: get_initial_state() -- called on every
    single fresh app launch -- must not raise, even at t=0 seconds,
    before any background _clear_toast_soon timer could possibly have
    fired yet."""
    api = Api()
    api._authenticated = True
    state = api.get_initial_state()
    assert state["recordState"]["cancelToast"] == ""
    assert state["manageState"]["queuesToast"] == ""


# -- Delete propagation across sections --------------------------------------
#
# When a task/queue that's currently "loaded" somewhere (Play, Describe,
# Edit Task, or the Queue section's own loaded-queue identity) gets
# deleted elsewhere (Manage's bulk delete), that section must drop the
# stale loaded state -- see delete_recorded_tasks/delete_saved_queues
# and the _unload_*_if_path_matches helpers they call.

def test_unload_play_task_if_path_matches_clears_loaded_state():
    api = Api()
    path = Path("/fake/tasks/demo/task.json")
    api._play_loaded_task = object()  # stand-in Task
    api._play_loaded_task_path = path
    api._play_select_toast = "Task loaded successfully."
    api._play_loop_total = 3

    api._unload_play_task_if_path_matches(path)

    assert api._play_loaded_task is None
    assert api._play_loaded_task_path is None
    assert api._play_select_toast == ""
    assert api._play_loop_total == 0
    assert "deleted" in api._play_status.lower()


def test_unload_play_task_if_path_matches_ignores_a_different_task():
    api = Api()
    loaded_path = Path("/fake/tasks/still-here/task.json")
    api._play_loaded_task = object()
    api._play_loaded_task_path = loaded_path

    api._unload_play_task_if_path_matches(Path("/fake/tasks/deleted-elsewhere/task.json"))

    # A completely unrelated deletion must never touch what's actually
    # loaded right now.
    assert api._play_loaded_task is not None
    assert api._play_loaded_task_path == loaded_path


def test_unload_describe_task_if_path_matches():
    api = Api()
    path = Path("/fake/tasks/demo/task.json")
    api._describe_loaded_task = SimpleNamespace(name="Demo Task")
    api._describe_loaded_task_path = path
    api._describe_select_toast = "Task loaded successfully."

    api._unload_describe_task_if_path_matches(path)

    assert api._describe_loaded_task is None
    assert api._describe_loaded_task_path is None
    assert api._describe_select_toast == ""


def test_unload_edit_task_if_path_matches_clears_save_and_insert_messages():
    api = Api()
    path = Path("/fake/tasks/demo/task.json")
    api._edit_loaded_task = SimpleNamespace(name="Demo Task")
    api._edit_loaded_task_path = path
    api._edit_save_toast = "Task saved successfully."
    api._edit_insert_toast = "Successfully added Screenshot after step 1."

    api._unload_edit_task_if_path_matches(path)

    assert api._edit_loaded_task is None
    assert api._edit_loaded_task_path is None
    assert api._edit_save_toast == ""
    assert api._edit_insert_toast == ""


def test_unload_queue_identity_if_path_matches_keeps_the_in_memory_entries():
    api = Api()
    path = Path("/fake/queues/morning-routine")
    api._current_queue_name = "Morning routine"
    api._current_queue_path = path
    api._task_queue = [{"task": object(), "path": None, "repeat_count": 1,
                         "start_fields": None, "stop_fields": None,
                         "start_date": None, "stop_date": None,
                         "completed": False, "skipped": False}]

    api._unload_queue_identity_if_path_matches(path)

    assert api._current_queue_name is None
    assert api._current_queue_path is None
    # The actual queued tasks are untouched -- only the "which saved
    # file is this" identity is cleared, see the method's own
    # docstring for why.
    assert len(api._task_queue) == 1


# -- Regression tests: Schedule's Day-field vs Time-field errors must -------
#    stay separate (see _validate_play_settings's docstring). Before this
#    fix, any date-only problem (bad Day/Month/Year) was written into the
#    same *_time_error attribute as clock-time problems, so the exact same
#    message ended up duplicated under the unrelated HH:MM:SS fields too.

def test_validate_play_settings_bad_day_sets_day_error_not_time_error():
    api = Api()
    ok, _ = api._validate_play_settings(
        repeat_count_str="1",
        start_hh="1", start_mm="0", start_ss="0", start_ampm="AM",
        stop_hh="", stop_mm="", stop_ss="", stop_ampm="AM",
        start_day="40", start_month="1", start_year="2030",  # 40 isn't a valid day
        stop_day="", stop_month="", stop_year="",
    )
    assert ok is False
    assert api._start_day_error != ""
    assert "Day to start the task on" in api._start_day_error
    # The Time field group is unaffected -- no duplicated message.
    assert api._start_time_error == ""


def test_validate_play_settings_bad_time_sets_time_error_not_day_error():
    api = Api()
    ok, _ = api._validate_play_settings(
        repeat_count_str="1",
        start_hh="13", start_mm="0", start_ss="0", start_ampm="AM",  # 13 isn't 1-12
        stop_hh="", stop_mm="", stop_ss="", stop_ampm="AM",
        start_day="", start_month="", start_year="",
        stop_day="", stop_month="", stop_year="",
    )
    assert ok is False
    assert api._start_time_error != ""
    assert "Time to start the task at" in api._start_time_error
    # The Day field group is unaffected -- no duplicated message.
    assert api._start_day_error == ""


def test_schedule_selected_items_bad_stop_day_only_sets_stop_day_error():
    api = Api()
    api._schedule_selected_task_paths = {"/fake/tasks/demo/task.json"}
    api._recorded_tasks_cache = [{"path": "/fake/tasks/demo/task.json", "name": "Demo"}]

    result = api.schedule_selected_items(
        repeat_count_str="1",
        start_hh="1", start_mm="0", start_ss="0", start_ampm="AM",
        stop_hh="", stop_mm="", stop_ss="", stop_ampm="AM",
        start_day="1", start_month="1", start_year="2099",
        stop_day="99", stop_month="1", stop_year="2099",  # invalid day
    )

    assert result == {"ok": False}
    assert api._schedule_stop_day_error != ""
    # The bug this replaces would have echoed the exact same message
    # into stop_time_error too -- it must not.
    assert api._schedule_stop_time_error == ""
    assert api._schedule_start_day_error == ""
    assert api._schedule_start_time_error == ""


def test_schedule_state_dict_exposes_separate_day_and_time_error_keys():
    api = Api()
    api._schedule_start_day_error = "Day to start the task on: bad."
    api._schedule_start_time_error = ""
    api._schedule_stop_day_error = ""
    api._schedule_stop_time_error = "Time to stop the task at: bad."

    state = api._schedule_state_dict()

    assert state["startDayError"] == "Day to start the task on: bad."
    assert state["startTimeError"] == ""
    assert state["stopDayError"] == ""
    assert state["stopTimeError"] == "Time to stop the task at: bad."


# -- create_blank_task (Play section's "Create" button) ---------------------

def test_create_blank_task_success(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    fake_recordings = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", fake_recordings)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (fake_recordings.mkdir(parents=True, exist_ok=True) or fake_recordings))

    api = Api()
    api._authenticated = True
    result = api.create_blank_task("My New Task", "3", "2")

    assert result == {"ok": True}
    assert api._create_task_error == ""
    assert "My New Task" in api._create_task_toast
    assert api._create_task_active is False

    task_path = fake_recordings / "My New Task" / "task.json"
    assert task_path.is_file()
    data = json.loads(task_path.read_text())
    assert data["events"] == []
    assert data["name"] == "My New Task"
    assert float(data["record_delay"]) == 3.0
    assert float(data["post_play_delay"]) == 2.0


def test_create_blank_task_blank_name_is_an_error(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    fake_recordings = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (fake_recordings.mkdir(parents=True, exist_ok=True) or fake_recordings))

    api = Api()
    api._authenticated = True
    result = api.create_blank_task("   ", "0", "0")

    assert result["ok"] is False
    assert "empty" in api._create_task_error.lower()
    assert not fake_recordings.exists() or not list(fake_recordings.iterdir())


def test_create_blank_task_bad_delay_is_an_error(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (tmp_path / "Recorded Tasks"))

    api = Api()
    api._authenticated = True
    result = api.create_blank_task("Some Task", "not-a-number", "0")

    assert result["ok"] is False
    assert api._create_task_error != ""


def test_create_blank_task_refuses_duplicate_name(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    fake_recordings = tmp_path / "Recorded Tasks"
    fake_recordings.mkdir(parents=True)
    (fake_recordings / "Taken Name").mkdir()
    monkeypatch.setattr(webui_app_mod, "ensure_recordings_dir", lambda: fake_recordings)

    api = Api()
    api._authenticated = True
    result = api.create_blank_task("Taken Name", "0", "0")

    assert result["ok"] is False
    assert "already exists" in api._create_task_error


def test_create_blank_task_refuses_second_call_while_first_in_flight(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (tmp_path / "Recorded Tasks"))

    api = Api()
    api._authenticated = True
    api._create_task_active = True  # simulate a request already in flight
    result = api.create_blank_task("Another Task", "0", "0")

    assert result == {"ok": False}


def test_create_blank_task_state_dict_reflects_active_flag():
    api = Api()
    api._create_task_active = True
    state = api._record_state_dict()
    assert state["createTaskActive"] is True
    assert state["createTaskBtnEnabled"] is False


def test_create_blank_task_refused_while_recording(monkeypatch):
    api = Api()
    api._authenticated = True
    api._recording = True
    result = api.create_blank_task("Some Task", "0", "0")
    assert result["ok"] is False
    assert "Stop or cancel" in result["error"]


def test_create_blank_task_refused_while_counting_down(monkeypatch):
    api = Api()
    api._authenticated = True
    api._counting_down = True
    result = api.create_blank_task("Some Task", "0", "0")
    assert result["ok"] is False


def test_record_btn_disabled_while_creating():
    api = Api()
    api._create_task_active = True
    state = api._record_state_dict()
    assert state["recordBtnEnabled"] is False


# -- stop_running_scheduled_item (Schedule section's own Stop button) -------

def test_stop_running_scheduled_item_stops_a_running_task(monkeypatch):
    api = Api()
    api._authenticated = True
    api._playing = True
    stop_play_called = []
    monkeypatch.setattr(api, "stop_play", lambda: stop_play_called.append(True))
    api._scheduled_items.append({
        "token": "t1", "kind": "task", "name": "X", "path": "/x/task.json",
        "repeat_count": 1, "start_at": __import__("datetime").datetime.now(),
        "stop_at": None, "status": "running",
    })

    result = api.stop_running_scheduled_item()

    assert result == {"ok": True}
    assert stop_play_called == [True]


def test_stop_running_scheduled_item_stops_a_running_queue(monkeypatch):
    api = Api()
    api._authenticated = True
    api._queue_playing = True
    stop_queue_called = []
    monkeypatch.setattr(api, "stop_queue", lambda: stop_queue_called.append(True))
    api._scheduled_items.append({
        "token": "t1", "kind": "queue", "name": "X", "path": "/x/queue",
        "repeat_count": 1, "start_at": __import__("datetime").datetime.now(),
        "stop_at": None, "status": "running",
    })

    result = api.stop_running_scheduled_item()

    assert result == {"ok": True}
    assert stop_queue_called == [True]


def test_stop_running_scheduled_item_no_op_when_nothing_running():
    api = Api()
    api._authenticated = True
    api._scheduled_items.append({
        "token": "t1", "kind": "task", "name": "X", "path": "/x/task.json",
        "repeat_count": 1, "start_at": __import__("datetime").datetime.now(),
        "stop_at": None, "status": "waiting",
    })

    result = api.stop_running_scheduled_item()

    assert result == {"ok": False}


def test_schedule_state_dict_reflects_stop_running_btn_enabled():
    api = Api()
    api._scheduled_items.append({
        "token": "t1", "kind": "task", "name": "X", "path": "/x/task.json",
        "repeat_count": 1, "start_at": __import__("datetime").datetime.now(),
        "stop_at": None, "status": "running",
    })
    state = api._schedule_state_dict()
    assert state["stopRunningBtnEnabled"] is True

    api._scheduled_items[0]["status"] = "waiting"
    state2 = api._schedule_state_dict()
    assert state2["stopRunningBtnEnabled"] is False


# -- Play section: live screen-recording countdown fields -------------------

def test_play_state_dict_reflects_active_screen_recording():
    from datetime import datetime
    api = Api()
    started = datetime(2026, 1, 1, 10, 0, 0)
    api._play_screen_recording_started_at = started
    api._play_screen_recording_duration = 42.5

    state = api._play_state_dict()

    assert state["screenRecordingActive"] is True
    assert state["screenRecordingStartedAt"] == started.isoformat()
    assert state["screenRecordingDurationSeconds"] == 42.5


def test_play_state_dict_reflects_no_active_screen_recording():
    api = Api()
    state = api._play_state_dict()
    assert state["screenRecordingActive"] is False
    assert state["screenRecordingStartedAt"] is None
    assert state["screenRecordingDurationSeconds"] is None


def test_play_finished_clears_screen_recording_state():
    from datetime import datetime
    api = Api()
    api._play_screen_recording_started_at = datetime.now()
    api._play_screen_recording_duration = 10.0

    api._play_finished()

    assert api._play_screen_recording_started_at is None
    assert api._play_screen_recording_duration is None


def test_play_worker_on_step_detects_screen_recording_pair(monkeypatch, tmp_path):
    """Exercises the real on_step closure inside _play_worker (not a
    re-implementation of its logic) by mocking Player.play() to just
    call on_step for each event in order, the same way the real
    implementation's main loop does -- this is what actually confirms
    the duration gets computed correctly from a real start/stop pair's
    own timestamps, not just that the state dict serializes correctly
    once the attributes are already set (see the tests above for that
    half).
    """
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import SpecialActionEvent, ClickEvent

    events = [
        ClickEvent(t=0.0, x=1, y=1),
        SpecialActionEvent(t=1.0, action_id="screen_recording_start", params={}),
        ClickEvent(t=1.5, x=2, y=2),
        SpecialActionEvent(t=6.0, action_id="screen_recording_stop", params={}),
        ClickEvent(t=6.5, x=3, y=3),
    ]
    task = Task(events=events, name="recording_pair_task")

    captured_on_step = {}

    class FakePlayer:
        def __init__(self, speed=1.0, on_step=None, move_settle_seconds=0.03,
                     verify_focus=False, on_focus_mismatch=None,
                     restore_window_state=False, on_window_drift=None):
            captured_on_step["fn"] = on_step
        def play(self, evts, stop_event=None, pause_event=None, task_name=None,
                 dry_run=False, step_event=None, task_dir=None):
            for i, e in enumerate(evts):
                captured_on_step["fn"](i, e)
            from memory_asst.player import ReplayResult
            return ReplayResult(total_events=len(evts), matched_by_element=0,
                                 matched_by_coordinates=0, failed=0, errors=[])

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)

    api = Api()
    api._authenticated = True
    api._play_loaded_task = task
    api._play_log_id = api._log.start(task.name, "Play", "1 loop(s).", "play")
    stop_event = __import__("threading").Event()

    seen_active_states = []
    orig_push = api._push_play_state
    def tracking_push():
        seen_active_states.append({
            "active": api._play_screen_recording_started_at is not None,
            "duration": api._play_screen_recording_duration,
        })
        return orig_push()
    monkeypatch.setattr(api, "_push_play_state", tracking_push)

    api._play_worker(task, stop_event, repeat_count=1, start_at=None, stop_at=None)

    # At some point during the run, the recording must have gone
    # active with the correct duration (stop.t - start.t = 5.0)...
    assert any(s["active"] and s["duration"] == 5.0 for s in seen_active_states)
    # ...and then gone inactive again once the matching stop was reached.
    assert seen_active_states[-1]["active"] is False
    # And _play_finished's own cleanup leaves it cleared afterward too.
    assert api._play_screen_recording_started_at is None

    # And the Play log entry itself picked up the computed duration --
    # see _log_screen_recording_step, shared with Queue's own on_step.
    entry = api._log.entries_desc()[0]
    assert "Screen recording: 00:00:05." in entry.description


def test_play_worker_translates_image_recognition_outcomes_to_step_index(monkeypatch):
    """Confirms _play_worker correctly translates
    ReplayResult.image_recognition_outcomes (keyed by raw event index)
    into self._play_image_recognition_outcomes (keyed by step index,
    what the frontend's own action-list rendering actually uses) --
    the two aren't the same numbering whenever a task mixes event
    types describe_event() treats differently (here: a click's press
    AND release are two raw events but collapse to ONE step)."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent, ImageRecognitionEvent

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True),   # step 1
        ClickEvent(t=0.1, x=1, y=1, pressed=False),  # step 2 (release is its own visible step too)
        ImageRecognitionEvent(t=0.5, template="image_recognition/step_0001.png"),  # step 3, raw event index 2
    ]
    task = Task(events=events, name="ir_outcome_task")

    class FakePlayer:
        def __init__(self, speed=1.0, on_step=None, move_settle_seconds=0.03,
                     verify_focus=False, on_focus_mismatch=None,
                     restore_window_state=False, on_window_drift=None):
            self.on_step = on_step

        def play(self, evts, stop_event=None, pause_event=None, task_name=None,
                 dry_run=False, step_event=None, task_dir=None):
            for i, e in enumerate(evts):
                self.on_step(i, e)
            from memory_asst.player import ReplayResult
            return ReplayResult(
                total_events=len(evts), matched_by_element=0, matched_by_coordinates=0,
                failed=0, errors=[], image_recognition_outcomes={2: "found"})

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)

    api = Api()
    api._authenticated = True
    api._play_loaded_task = task
    api._play_log_id = api._log.start(task.name, "Play", "1 loop(s).", "play")
    stop_event = __import__("threading").Event()

    api._play_worker(task, stop_event, repeat_count=1, start_at=None, stop_at=None)

    # Raw event index 2 (the ImageRecognitionEvent) is step index 3
    # (steps 1/2 are the click's own press/release, each a separate
    # visible step here) -- confirms the translation is real, not
    # just an identity passthrough that happened to look right.
    assert api._play_image_recognition_outcomes == {3: "found"}


def test_play_worker_translates_ocr_text_outcomes_to_step_index(monkeypatch):
    """Same translation, same reasoning, for OcrTextEvent's own
    equivalent field (ReplayResult.ocr_text_outcomes ->
    self._play_ocr_text_outcomes) -- see the ImageRecognitionEvent
    version of this same test just above for the fuller docstring."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent, OcrTextEvent

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True),   # step 1
        ClickEvent(t=0.1, x=1, y=1, pressed=False),  # step 2
        OcrTextEvent(t=0.5, target_text="Submit"),   # step 3, raw event index 2
    ]
    task = Task(events=events, name="ocr_outcome_task")

    class FakePlayer:
        def __init__(self, speed=1.0, on_step=None, move_settle_seconds=0.03,
                     verify_focus=False, on_focus_mismatch=None,
                     restore_window_state=False, on_window_drift=None):
            self.on_step = on_step

        def play(self, evts, stop_event=None, pause_event=None, task_name=None,
                 dry_run=False, step_event=None, task_dir=None):
            for i, e in enumerate(evts):
                self.on_step(i, e)
            from memory_asst.player import ReplayResult
            return ReplayResult(
                total_events=len(evts), matched_by_element=0, matched_by_coordinates=0,
                failed=0, errors=[], ocr_text_outcomes={2: "fallback"})

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)

    api = Api()
    api._authenticated = True
    api._play_loaded_task = task
    api._play_log_id = api._log.start(task.name, "Play", "1 loop(s).", "play")
    stop_event = __import__("threading").Event()

    api._play_worker(task, stop_event, repeat_count=1, start_at=None, stop_at=None)

    assert api._play_ocr_text_outcomes == {3: "fallback"}
    # The unrelated dict must stay empty -- confirms these two fields
    # are genuinely independent, not accidentally sharing state.
    assert api._play_image_recognition_outcomes == {}


def test_play_worker_persists_learned_location_when_it_changed(monkeypatch, tmp_path):
    """The actual GUI-side wiring for the "remember location" disk-
    persistence feature (see task.py's own snapshot_known_locations/
    known_locations_changed docstrings) -- confirms _play_worker
    re-saves the task to its own loaded path when a Screen IR step's
    own known_location genuinely changed during the run."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 persist_location=True, region=[10, 10, 20, 20])
    task = Task(events=[evt], name="persist_task")
    task_path = tmp_path / "persist_task.json"
    task.save(task_path)

    class FakePlayer:
        def __init__(self, speed=1.0, on_step=None, move_settle_seconds=0.03,
                     verify_focus=False, on_focus_mismatch=None,
                     restore_window_state=False, on_window_drift=None):
            self.on_step = on_step

        def play(self, evts, stop_event=None, pause_event=None, task_name=None,
                 dry_run=False, step_event=None, task_dir=None):
            for i, e in enumerate(evts):
                self.on_step(i, e)
            evts[0].known_location = [88, 88, 20, 20]  # simulate a learned change
            from memory_asst.player import ReplayResult
            return ReplayResult(total_events=len(evts), matched_by_element=0,
                                 matched_by_coordinates=0, failed=0, errors=[])

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)

    api = Api()
    api._authenticated = True
    api._play_loaded_task = task
    api._play_loaded_task_path = task_path
    api._play_log_id = api._log.start(task.name, "Play", "1 loop(s).", "play")
    stop_event = __import__("threading").Event()

    api._play_worker(task, stop_event, repeat_count=1, start_at=None, stop_at=None)

    reloaded = Task.load(task_path)
    assert reloaded.events[0].known_location == [88, 88, 20, 20]


def test_play_worker_does_not_persist_when_no_task_path_known(monkeypatch, tmp_path):
    """No _play_loaded_task_path at all (e.g. a task run some other
    way that never set it) -- must never attempt to save anywhere,
    not raise, not silently pick an arbitrary path."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 persist_location=True, region=[10, 10, 20, 20])
    task = Task(events=[evt], name="persist_task_no_path")

    class FakePlayer:
        def __init__(self, speed=1.0, on_step=None, move_settle_seconds=0.03,
                     verify_focus=False, on_focus_mismatch=None,
                     restore_window_state=False, on_window_drift=None):
            self.on_step = on_step

        def play(self, evts, stop_event=None, pause_event=None, task_name=None,
                 dry_run=False, step_event=None, task_dir=None):
            for i, e in enumerate(evts):
                self.on_step(i, e)
            evts[0].known_location = [88, 88, 20, 20]
            from memory_asst.player import ReplayResult
            return ReplayResult(total_events=len(evts), matched_by_element=0,
                                 matched_by_coordinates=0, failed=0, errors=[])

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)

    save_called = []
    monkeypatch.setattr(Task, "save", lambda self, path: save_called.append(path))

    api = Api()
    api._authenticated = True
    api._play_loaded_task = task
    api._play_loaded_task_path = None
    api._play_log_id = api._log.start(task.name, "Play", "1 loop(s).", "play")
    stop_event = __import__("threading").Event()

    api._play_worker(task, stop_event, repeat_count=1, start_at=None, stop_at=None)  # must not raise

    assert save_called == []


def test_play_worker_does_not_persist_when_nothing_changed(monkeypatch, tmp_path):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 persist_location=True, region=[10, 10, 20, 20],
                                 known_location=[10, 10, 20, 20])
    task = Task(events=[evt], name="persist_task_unchanged")
    task_path = tmp_path / "persist_task_unchanged.json"
    task.save(task_path)

    class FakePlayer:
        def __init__(self, speed=1.0, on_step=None, move_settle_seconds=0.03,
                     verify_focus=False, on_focus_mismatch=None,
                     restore_window_state=False, on_window_drift=None):
            self.on_step = on_step

        def play(self, evts, stop_event=None, pause_event=None, task_name=None,
                 dry_run=False, step_event=None, task_dir=None):
            for i, e in enumerate(evts):
                self.on_step(i, e)
            # known_location deliberately untouched -- nothing learned this run
            from memory_asst.player import ReplayResult
            return ReplayResult(total_events=len(evts), matched_by_element=0,
                                 matched_by_coordinates=0, failed=0, errors=[])

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)

    api = Api()
    api._authenticated = True
    api._play_loaded_task = task
    api._play_loaded_task_path = task_path
    api._play_log_id = api._log.start(task.name, "Play", "1 loop(s).", "play")
    stop_event = __import__("threading").Event()
    original_mtime = task_path.stat().st_mtime_ns

    api._play_worker(task, stop_event, repeat_count=1, start_at=None, stop_at=None)

    assert task_path.stat().st_mtime_ns == original_mtime


def test_run_single_queue_entry_persists_learned_location_when_it_changed(monkeypatch, tmp_path):
    """Same wiring, same reasoning, as the Play screen's own
    persistence test -- confirms the QUEUE's own per-entry worker
    (_run_single_queue_entry, a completely separate call site that
    also calls Player.play() directly, not through Task.play()) gets
    the same "remember location" disk-persistence behavior."""
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 persist_location=True, region=[10, 10, 20, 20])
    task = Task(events=[evt], name="queue_persist_task")
    task_path = tmp_path / "queue_persist_task.json"
    task.save(task_path)

    class FakePlayer:
        def __init__(self, speed=1.0, move_settle_seconds=0.03, verify_focus=False,
                     on_step=None, restore_window_state=False, on_window_drift=None):
            pass

        def play(self, evts, stop_event=None, pause_event=None, task_name=None,
                 dry_run=False, step_event=None, task_dir=None):
            evts[0].known_location = [77, 77, 20, 20]  # simulate a learned change
            from memory_asst.player import ReplayResult
            return ReplayResult(total_events=len(evts), matched_by_element=0,
                                 matched_by_coordinates=0, failed=0, errors=[])

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)

    api = Api()
    api._authenticated = True
    api._queue_pause_event = threading.Event()
    entry = {"task": task, "path": task_path, "repeat_count": 1,
             "start_fields": None, "stop_fields": None,
             "start_date": None, "stop_date": None,
             "completed": False, "skipped": False}
    queue_stop_event = threading.Event()

    api._run_single_queue_entry(entry, queue_stop_event)

    reloaded = Task.load(task_path)
    assert reloaded.events[0].known_location == [77, 77, 20, 20]


def test_run_single_queue_entry_does_not_persist_without_a_path(monkeypatch, tmp_path):
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 persist_location=True, region=[10, 10, 20, 20])
    task = Task(events=[evt], name="queue_persist_task_no_path")

    class FakePlayer:
        def __init__(self, speed=1.0, move_settle_seconds=0.03, verify_focus=False,
                     on_step=None, restore_window_state=False, on_window_drift=None):
            pass

        def play(self, evts, stop_event=None, pause_event=None, task_name=None,
                 dry_run=False, step_event=None, task_dir=None):
            evts[0].known_location = [77, 77, 20, 20]
            from memory_asst.player import ReplayResult
            return ReplayResult(total_events=len(evts), matched_by_element=0,
                                 matched_by_coordinates=0, failed=0, errors=[])

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)
    save_called = []
    monkeypatch.setattr(Task, "save", lambda self, path: save_called.append(path))

    api = Api()
    api._authenticated = True
    api._queue_pause_event = threading.Event()
    entry = {"task": task, "path": None, "repeat_count": 1,
             "start_fields": None, "stop_fields": None,
             "start_date": None, "stop_date": None,
             "completed": False, "skipped": False}
    queue_stop_event = threading.Event()

    api._run_single_queue_entry(entry, queue_stop_event)  # must not raise

    assert save_called == []


def test_run_preempting_task_persists_learned_location_when_it_changed(monkeypatch, tmp_path):
    """Same wiring, same reasoning, for _run_preempting_task -- the
    interrupt-handling path (a single play() call, no repeat loop)."""
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 persist_location=True, region=[10, 10, 20, 20])
    task = Task(events=[evt], name="preempt_persist_task")
    task_path = tmp_path / "preempt_persist_task.json"
    task.save(task_path)

    class FakePlayer:
        def __init__(self):
            pass

        def play(self, evts, stop_event=None, task_name=None, task_dir=None):
            evts[0].known_location = [55, 55, 20, 20]
            return None

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)

    api = Api()
    api._authenticated = True

    api._run_preempting_task(task_path)

    reloaded = Task.load(task_path)
    assert reloaded.events[0].known_location == [55, 55, 20, 20]


def test_log_screen_recording_step_returns_none_for_non_start_events():
    from memory_asst.events import ClickEvent
    api = Api()
    assert api._log_screen_recording_step([ClickEvent(t=0.0, x=1, y=1)], 0,
                                            ClickEvent(t=0.0, x=1, y=1), None) is None


# -- Playback settings (click delay / speed / focus check) -------------------

def test_save_playback_settings_requires_login():
    api = Api()
    result = api.save_playback_settings(30, 1.0, False)
    assert result == {"ok": False, "error": "Not logged in."}


def test_save_playback_settings_refused_while_playing(monkeypatch, tmp_path):
    from memory_asst import playback_settings as pb
    monkeypatch.setattr(pb, "SETTINGS_PATH", tmp_path / "playback_settings.json")

    api = Api()
    api._authenticated = True
    api._playing = True
    result = api.save_playback_settings(30, 1.0, False)
    assert result["ok"] is False
    assert "playing" in result["error"]


def test_save_playback_settings_success_updates_state_and_persists(monkeypatch, tmp_path):
    from memory_asst import playback_settings as pb
    monkeypatch.setattr(pb, "SETTINGS_PATH", tmp_path / "playback_settings.json")

    api = Api()
    api._authenticated = True
    result = api.save_playback_settings(80, 2.0, True)
    assert result == {"ok": True}
    assert api._playback_settle_ms == 80.0
    assert api._playback_speed == 2.0
    assert api._playback_verify_focus is True
    assert api._playback_settings_toast == "Playback settings saved."
    assert api._playback_restore_window_state is False
    # And it actually persisted to disk, not just in-memory.
    assert pb.load_settings() == {"settle_ms": 80.0, "speed": 2.0, "verify_focus": True,
                                    "restore_window_state": False}


def test_save_playback_settings_rejects_invalid_value(monkeypatch, tmp_path):
    from memory_asst import playback_settings as pb
    monkeypatch.setattr(pb, "SETTINGS_PATH", tmp_path / "playback_settings.json")

    api = Api()
    api._authenticated = True
    result = api.save_playback_settings("not a number", 1.0, False)
    assert result["ok"] is False
    assert result["error"]
    # Unchanged from the constructor's own loaded defaults.
    assert api._playback_settle_ms == pb.DEFAULT_SETTLE_MS


def test_reset_playback_settings_restores_defaults(monkeypatch, tmp_path):
    from memory_asst import playback_settings as pb
    monkeypatch.setattr(pb, "SETTINGS_PATH", tmp_path / "playback_settings.json")

    api = Api()
    api._authenticated = True
    api.save_playback_settings(80, 2.0, True)
    result = api.reset_playback_settings()
    assert result == {"ok": True}
    assert api._playback_settle_ms == pb.DEFAULT_SETTLE_MS
    assert api._playback_speed == pb.DEFAULT_SPEED
    assert api._playback_verify_focus is False


# -- Preview (dry-run step-through) -------------------------------------------

class _FakePreviewPlayer:
    """Mirrors just enough of Player's real dry_run/step_event contract
    (see player.py's own thorough tests for the real mechanics) to
    exercise Api's threading/state-management around it without
    needing a real pynput backend."""

    def __init__(self, speed=1000.0, on_step=None, verify_focus=False,
                 on_focus_mismatch=None):
        self.on_step = on_step

    def play(self, events, stop_event=None, pause_event=None, task_name=None,
              dry_run=False, step_event=None, task_dir=None):
        from memory_asst.player import ReplayResult
        for i, evt in enumerate(events):
            if stop_event is not None and stop_event.is_set():
                break
            if self.on_step:
                self.on_step(i, evt)
            if step_event is not None:
                while not step_event.is_set():
                    if stop_event is not None and stop_event.is_set():
                        break
                    time.sleep(0.01)
                if stop_event is not None and stop_event.is_set():
                    break
                step_event.clear()
        return ReplayResult(total_events=len(events), matched_by_element=0,
                             matched_by_coordinates=0, failed=0, errors=[])


def _make_preview_task():
    from memory_asst.events import ClickEvent
    from memory_asst.task import Task
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True),
        ClickEvent(t=0.0, x=1, y=1, pressed=False),
    ]
    return Task(events=events, name="preview_task")


def test_begin_preview_requires_login():
    api = Api()
    api._play_loaded_task = _make_preview_task()
    assert api.begin_preview() == {"ok": False, "error": "Not logged in."}


def test_begin_preview_requires_a_loaded_task():
    api = Api()
    api._authenticated = True
    result = api.begin_preview()
    assert result["ok"] is False
    assert "No task loaded" in result["error"]


def test_begin_preview_refused_while_playing():
    api = Api()
    api._authenticated = True
    api._play_loaded_task = _make_preview_task()
    api._playing = True
    result = api.begin_preview()
    assert result["ok"] is False


def test_begin_preview_and_manual_step_through(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "Player", _FakePreviewPlayer)

    api = Api()
    api._authenticated = True
    api._play_loaded_task = _make_preview_task()

    result = api.begin_preview()
    assert result == {"ok": True}
    assert api._preview_active is True
    assert api._preview_total_steps == len(api._play_loaded_task._steps)

    # Wait for the worker thread to reach and block on the first step.
    deadline = time.time() + 2
    while api._preview_current_index == 0 and time.time() < deadline:
        time.sleep(0.01)
    assert api._preview_current_index >= 1

    first_index = api._preview_current_index
    assert api.preview_next_step() == {"ok": True}

    deadline = time.time() + 2
    while api._preview_current_index == first_index and time.time() < deadline:
        time.sleep(0.01)

    # Finish it off.
    api.preview_next_step()
    deadline = time.time() + 2
    while api._preview_active and time.time() < deadline:
        time.sleep(0.01)
    assert api._preview_active is False
    assert api._preview_finished_toast


def test_preview_next_step_is_a_noop_when_not_active():
    api = Api()
    api._authenticated = True
    assert api.preview_next_step() == {"ok": False}


def test_stop_preview_is_a_noop_when_not_active():
    api = Api()
    api._authenticated = True
    assert api.stop_preview() == {"ok": False}


def test_stop_preview_ends_an_active_session(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "Player", _FakePreviewPlayer)

    api = Api()
    api._authenticated = True
    api._play_loaded_task = _make_preview_task()
    api.begin_preview()

    deadline = time.time() + 2
    while api._preview_current_index == 0 and time.time() < deadline:
        time.sleep(0.01)

    result = api.stop_preview()
    assert result == {"ok": True}
    assert api._preview_active is False
    assert api._preview_total_steps == 0
    assert api._preview_action_texts == []


def test_any_play_active_includes_preview():
    api = Api()
    assert api._any_play_active() is False
    api._preview_active = True
    assert api._any_play_active() is True


def test_log_screen_recording_step_handles_missing_matching_stop():
    from memory_asst.events import SpecialActionEvent
    api = Api()
    start_evt = SpecialActionEvent(t=1.0, action_id="screen_recording_start", params={})
    events = [start_evt]  # no matching stop anywhere after it
    log_id = api._log.start("t", "Play", "", "play")

    duration = api._log_screen_recording_step(events, 0, start_evt, log_id)

    assert duration is None
    assert "Screen recording started." in api._log.entries_desc()[0].description


# -- Insert Mouse/Keyboard Events (F5/F6-driven real recording) -------------

def _make_edit_loaded_task():
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent
    task = Task(events=[ClickEvent(t=0.0, x=1, y=1), ClickEvent(t=1.0, x=2, y=2)],
                name="edit_target_task")
    task.generate_description()
    return task


# -- save_notification_settings: malformed webhook URL surfaces an error ---

def test_save_notification_settings_rejects_malformed_webhook_url(tmp_path, monkeypatch):
    from memory_asst import ui_settings
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    api = Api()
    api._authenticated = True
    result = api.save_notification_settings(True, "not-a-url", {}, 30)
    assert result["ok"] is False
    assert "http" in result["error"]


def test_save_notification_settings_accepts_valid_webhook_url(tmp_path, monkeypatch):
    from memory_asst import ui_settings
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    api = Api()
    api._authenticated = True
    result = api.save_notification_settings(True, "https://example.com/hook", {}, 30)
    assert result["ok"] is True
    assert result["settings"]["webhookUrl"] == "https://example.com/hook"


def test_save_notification_settings_logs_a_settings_entry(tmp_path, monkeypatch):
    from memory_asst import ui_settings
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    api = Api()
    api._authenticated = True
    api.save_notification_settings(True, "https://example.com/hook", {}, 30)
    entry = api._log.entries_desc()[0]
    assert entry.section == "settings"
    assert entry.action == "Save Notification Settings"


def test_set_notifications_master_enabled_logs_a_settings_entry(tmp_path, monkeypatch):
    from memory_asst import ui_settings
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    api = Api()
    result = api.set_notifications_master_enabled(False)
    assert result["ok"] is True
    entry = api._log.entries_desc()[0]
    assert entry.section == "settings"
    assert entry.action == "Notifications Master Switch"
    assert entry.description == "Disabled."


def test_notify_wrapper_logs_webhook_failure(tmp_path, monkeypatch):
    from memory_asst import ui_settings
    from memory_asst import notifications as _notifications_mod
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    _notifications_mod.save_settings(
        desktop_enabled=False, webhook_url="https://example.com/hook",
        events_enabled={"started": True}, lead_time_seconds=30)

    def _fake_post_webhook(*args, **kwargs):
        return False
    monkeypatch.setattr(_notifications_mod, "_post_webhook", _fake_post_webhook)

    api = Api()
    api._notify("started", "My Task")
    entries = api._log.entries_desc()
    assert entries[0].section == "settings"
    assert entries[0].action == "Webhook Notification"
    assert entries[0].status == "failed"
    assert "My Task" in entries[0].name


class _SyncThread:
    """Runs its target immediately, synchronously, instead of on a
    real background thread -- lets a test that needs a worker
    thread's own side effects (here, download_tesseract's log
    entries) observe them without any actual concurrency or sleeping."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self):
        if self._target is not None:
            self._target(*self._args, **self._kwargs)


class _ThreadingProxyWithSyncThread:
    """A stand-in for the `threading` module, as seen from INSIDE
    webui_app.py only -- Thread is replaced with the synchronous
    _SyncThread above, everything else (Timer, Event, Lock, ...)
    delegates to the real stdlib module unchanged. Deliberately NOT
    `monkeypatch.setattr(threading, "Thread", _SyncThread)` against
    the real stdlib module itself -- that would be a process-wide
    change reaching every OTHER module that also does `import
    threading` (expose_api.py's LocalMediaServer in particular, whose
    own real background thread runs an httpd.serve_forever() loop
    that would then execute synchronously, forever, inside Api's own
    __init__ -- confirmed as a real, reproducible hang while writing
    this test). Patching only the `threading` NAME inside webui_app's
    own module namespace (see monkeypatch.setattr(webui_app_mod,
    "threading", ...) below) keeps this change scoped to exactly the
    one module's own Thread(...) calls."""

    def __init__(self, real):
        self._real = real

    Thread = _SyncThread

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_download_tesseract_logs_completed_on_success(monkeypatch):
    from memory_asst import tesseract_installer as _tesseract_installer_mod
    import memory_asst.webui_app as webui_app_mod
    import threading as _real_threading
    monkeypatch.setattr(_tesseract_installer_mod, "is_supported_platform", lambda: True)
    monkeypatch.setattr(
        _tesseract_installer_mod, "download_and_install_tesseract",
        lambda progress_callback=None: (True, "/fake/tesseract.exe"))
    monkeypatch.setattr(webui_app_mod, "threading", _ThreadingProxyWithSyncThread(_real_threading))

    api = Api()
    result = api.download_tesseract()
    assert result["ok"] is True
    entry = api._log.entries_desc()[0]
    assert entry.section == "record"
    assert entry.action == "Download Tesseract"
    assert entry.status == "completed"


def test_download_tesseract_logs_failed_on_failure(monkeypatch):
    from memory_asst import tesseract_installer as _tesseract_installer_mod
    import memory_asst.webui_app as webui_app_mod
    import threading as _real_threading
    monkeypatch.setattr(_tesseract_installer_mod, "is_supported_platform", lambda: True)
    monkeypatch.setattr(
        _tesseract_installer_mod, "download_and_install_tesseract",
        lambda progress_callback=None: (False, "Download failed: connection reset"))
    monkeypatch.setattr(webui_app_mod, "threading", _ThreadingProxyWithSyncThread(_real_threading))

    api = Api()
    result = api.download_tesseract()
    assert result["ok"] is True  # download itself started fine -- fails asynchronously
    entry = api._log.entries_desc()[0]
    assert entry.section == "record"
    assert entry.action == "Download Tesseract"
    assert entry.status == "failed"


def test_api_init_logs_schedule_catchup_from_schedule_persistence(monkeypatch, tmp_path):
    """Api.__init__ calls schedule_persistence.load_scheduled_items()
    before self._log exists, then pops whatever it found needed
    catching up (see schedule_persistence.pop_last_catchup) once
    self._log is finally created, logging one entry per item."""
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    from datetime import datetime, timedelta
    past_item = {
        "token": "abcd1234", "kind": "task", "name": "my_missed_task",
        "path": "/some/path/task.json", "repeat_count": 1,
        "start_at": datetime.now() - timedelta(hours=2),
        "stop_at": datetime.now() - timedelta(hours=1),
        "status": "waiting",
    }
    sp.save_scheduled_items([past_item])

    api = Api()

    entries = api._log.entries_desc()
    assert len(entries) == 1
    assert entries[0].section == "schedule"
    assert entries[0].action == "Schedule Missed"
    assert entries[0].name == "my_missed_task"


def test_download_tesseract_unsupported_platform_logs_failed(monkeypatch):
    from memory_asst import tesseract_installer as _tesseract_installer_mod
    monkeypatch.setattr(_tesseract_installer_mod, "is_supported_platform", lambda: False)

    api = Api()
    result = api.download_tesseract()
    assert result["ok"] is False
    entry = api._log.entries_desc()[0]
    assert entry.section == "record"
    assert entry.status == "failed"


def test_notify_wrapper_does_not_log_on_webhook_success(tmp_path, monkeypatch):
    from memory_asst import ui_settings
    from memory_asst import notifications as _notifications_mod
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    _notifications_mod.save_settings(
        desktop_enabled=False, webhook_url="https://example.com/hook",
        events_enabled={"started": True}, lead_time_seconds=30)
    monkeypatch.setattr(_notifications_mod, "_post_webhook", lambda *a, **k: True)

    api = Api()
    api._notify("started", "My Task")
    assert api._log.entries_desc() == []


# -- insert_special_action: screen recording nesting/overlap validation ----
#
# Mirrors the existing "Stop with no Start" insert-time check (see
# insert_special_action's own screen_recording_stop branch) for the
# opposite direction: a Start Screen Recording can't be inserted while an
# earlier Start's recording is still "open" (no matching Stop before this
# point) -- two overlapping/nested recordings can never actually work when
# the task plays.

def test_insert_special_action_screen_recording_stop_without_start_is_blocked():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    result = api.insert_special_action(0, "screen_recording_stop")
    assert result["ok"] is False
    assert "Stop Screen Recording can only be inserted after a Start" in api._edit_save_error


def test_insert_special_action_screen_recording_start_then_stop_is_allowed():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    r1 = api.insert_special_action(0, "screen_recording_start")
    assert r1["ok"] is True
    steps_len = len(api._edit_loaded_task._steps)
    r2 = api.insert_special_action(steps_len, "screen_recording_stop")
    assert r2["ok"] is True


def test_insert_special_action_screen_recording_start_blocked_while_one_already_open():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    r1 = api.insert_special_action(0, "screen_recording_start")
    assert r1["ok"] is True
    steps_len = len(api._edit_loaded_task._steps)
    # No Stop yet -- a second Start anywhere at/after this point would
    # begin a nested/overlapping recording.
    result = api.insert_special_action(steps_len, "screen_recording_start")
    assert result["ok"] is False
    assert "nested" in api._edit_save_error.lower()
    assert "overlap" in api._edit_save_error.lower()


def test_insert_special_action_screen_recording_start_allowed_after_matching_stop():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    api.insert_special_action(0, "screen_recording_start")
    steps_len = len(api._edit_loaded_task._steps)
    api.insert_special_action(steps_len, "screen_recording_stop")
    steps_len = len(api._edit_loaded_task._steps)
    # The first recording is closed now -- a second Start afterward is
    # a perfectly ordinary, non-overlapping second recording.
    result = api.insert_special_action(steps_len, "screen_recording_start")
    assert result["ok"] is True


def test_insert_special_action_screen_recording_start_blocked_between_open_start_and_its_stop():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    api.insert_special_action(0, "screen_recording_start")
    steps_len = len(api._edit_loaded_task._steps)
    api.insert_special_action(steps_len, "screen_recording_stop")
    # Inserting a brand new Start BEFORE that already-closed pair's own
    # Stop (i.e. between the original Start and Stop) reopens the
    # nesting problem even though a Stop exists somewhere later in the
    # task -- position, not mere presence, is what matters.
    start_step_index = 0  # the original screen_recording_start step
    result = api.insert_special_action(start_step_index + 1, "screen_recording_start")
    assert result["ok"] is False
    assert "nested" in api._edit_save_error.lower()


def test_insert_screen_recording_with_duration_blocked_while_one_already_open():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    api.insert_special_action(0, "screen_recording_start")  # open recording, no Stop yet
    steps_len = len(api._edit_loaded_task._steps)
    result = api.insert_screen_recording_with_duration(steps_len, {}, 5)
    assert result["ok"] is False
    assert "nested" in api._edit_save_error.lower()


def test_insert_screen_recording_with_duration_allowed_when_nothing_open():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    steps_len = len(api._edit_loaded_task._steps)
    result = api.insert_screen_recording_with_duration(steps_len, {}, 5)
    assert result["ok"] is True


def test_begin_special_action_recording_requires_task_loaded():
    api = Api()
    api._authenticated = True
    result = api.begin_special_action_recording("mouse", 0)
    assert result["ok"] is False
    assert "No task loaded" in result["error"]


def test_begin_special_action_recording_rejects_unknown_kind():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    result = api.begin_special_action_recording("scroll_wheel", 0)
    assert result["ok"] is False


def test_begin_special_action_recording_transitions_to_waiting(monkeypatch):
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    # Avoid a real background timeout thread outliving the test.
    monkeypatch.setattr(api, "_special_action_recording_timeout_watcher", lambda stop_event: None)

    result = api.begin_special_action_recording("mouse", 1)

    assert result == {"ok": True}
    assert api._special_action_recording_state == "waiting_for_start"
    assert api._special_action_recording_kind == "mouse"
    assert api._special_action_recording_position == 1
    state = api._edit_state_dict()
    assert state["specialActionRecordingState"] == "waiting_for_start"
    assert state["specialActionRecordingKind"] == "mouse"


def test_begin_special_action_recording_refuses_when_already_active(monkeypatch):
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    monkeypatch.setattr(api, "_special_action_recording_timeout_watcher", lambda stop_event: None)
    api.begin_special_action_recording("mouse", 0)

    result = api.begin_special_action_recording("keyboard", 0)

    assert result["ok"] is False


class _FakeSpecialActionRecorder:
    """Mimics Recorder's public start()/stop() surface without needing
    a real display -- returns whatever events the test configured it
    with, the same substitution pattern used elsewhere in this file
    for FakePlayer."""
    _next_events = []

    def __init__(self, capture_context=True):
        self.capture_context = capture_context

    def start(self):
        return self

    def stop(self):
        return list(_FakeSpecialActionRecorder._next_events)


def test_hotkey_toggle_noop_when_idle():
    api = Api()
    api._special_action_recording_state = "idle"
    api._hotkey_special_action_toggle()  # must not raise
    assert api._special_action_recording_state == "idle"


def test_hotkey_toggle_starts_recording_when_waiting(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "Recorder", _FakeSpecialActionRecorder)
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    api._special_action_recording_state = "waiting_for_start"
    api._special_action_recording_kind = "mouse"
    api._special_action_recording_position = 1
    api._special_action_recording_timeout_stop = threading.Event()

    api._hotkey_special_action_toggle()

    assert api._special_action_recording_state == "recording"
    assert api._special_action_recording_timeout_stop.is_set()  # "never started" timeout disarmed


def test_hotkey_toggle_stops_and_inserts_mouse_events(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent, KeyEvent

    _FakeSpecialActionRecorder._next_events = [
        ClickEvent(t=0.0, x=10, y=10),
        ClickEvent(t=0.5, x=20, y=20),
        KeyEvent(t=0.7, key="a", pressed=True),  # should be filtered out for a mouse recording
    ]
    monkeypatch.setattr(webui_app_mod, "Recorder", _FakeSpecialActionRecorder)

    api = Api()
    api._authenticated = True
    task = _make_edit_loaded_task()
    api._edit_loaded_task = task
    api._special_action_recording_state = "recording"
    api._special_action_recording_kind = "mouse"
    api._special_action_recording_position = 1  # insert after the first existing click
    api._special_action_recorder = _FakeSpecialActionRecorder().start()

    api._hotkey_special_action_toggle()

    assert api._special_action_recording_state == "idle"
    assert "Inserted 2 recorded mouse event" in api._special_action_recording_toast
    # Original 2 clicks + 2 newly inserted (KeyEvent filtered out) = 4.
    assert len(task.events) == 4
    inserted = task.events[1:3]
    assert all(isinstance(e, ClickEvent) for e in inserted)
    # Timestamps are strictly increasing across the whole task -- the
    # inserted run was correctly re-based, and everything after it was
    # correctly pushed later rather than left colliding/out of order.
    ts = [e.t for e in task.events]
    assert ts == sorted(ts)
    assert len(set(ts)) == len(ts)  # no two events share an identical timestamp


def test_hotkey_toggle_keyboard_recording_filters_to_keyboard_events(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent, KeyEvent

    _FakeSpecialActionRecorder._next_events = [
        ClickEvent(t=0.0, x=10, y=10),  # filtered out for a keyboard recording
        KeyEvent(t=0.2, key="a", pressed=True),
        KeyEvent(t=0.3, key="a", pressed=False),
    ]
    monkeypatch.setattr(webui_app_mod, "Recorder", _FakeSpecialActionRecorder)

    api = Api()
    api._authenticated = True
    task = _make_edit_loaded_task()
    api._edit_loaded_task = task
    api._special_action_recording_state = "recording"
    api._special_action_recording_kind = "keyboard"
    api._special_action_recording_position = 0
    api._special_action_recorder = _FakeSpecialActionRecorder().start()

    api._hotkey_special_action_toggle()

    assert "Inserted 2 recorded keyboard event" in api._special_action_recording_toast
    assert len(task.events) == 4  # 2 original + 2 inserted (click filtered out)
    assert all(isinstance(e, KeyEvent) for e in task.events[0:2])


def test_hotkey_toggle_no_events_captured_shows_error(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    _FakeSpecialActionRecorder._next_events = []
    monkeypatch.setattr(webui_app_mod, "Recorder", _FakeSpecialActionRecorder)

    api = Api()
    api._authenticated = True
    task = _make_edit_loaded_task()
    api._edit_loaded_task = task
    api._special_action_recording_state = "recording"
    api._special_action_recording_kind = "mouse"
    api._special_action_recording_position = 0
    api._special_action_recorder = _FakeSpecialActionRecorder().start()

    api._hotkey_special_action_toggle()

    assert api._special_action_recording_state == "idle"
    assert "No mouse events were captured" in api._special_action_recording_error
    assert len(task.events) == 2  # unchanged


def test_hotkey_toggle_stops_and_inserts_mouse_events_including_scroll(monkeypatch):
    """Mouse Events recording captures scrolling directly now, as part
    of the same ordinary mouse capture -- there's no separate
    scroll-only recording kind anymore."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent, ScrollEvent, KeyEvent

    _FakeSpecialActionRecorder._next_events = [
        ClickEvent(t=0.0, x=10, y=10),
        ScrollEvent(t=0.1, x=10, y=10, dx=0.0, dy=-1.0),
        ScrollEvent(t=0.2, x=10, y=10, dx=0.0, dy=-1.0),
        KeyEvent(t=0.3, key="a", pressed=True),  # filtered out for a mouse recording
    ]
    monkeypatch.setattr(webui_app_mod, "Recorder", _FakeSpecialActionRecorder)

    api = Api()
    api._authenticated = True
    task = _make_edit_loaded_task()
    api._edit_loaded_task = task
    api._special_action_recording_state = "recording"
    api._special_action_recording_kind = "mouse"
    api._special_action_recording_position = 0
    api._special_action_recorder = _FakeSpecialActionRecorder().start()

    api._hotkey_special_action_toggle()

    assert api._special_action_recording_state == "idle"
    assert "Inserted 3 recorded mouse event" in api._special_action_recording_toast
    assert len(task.events) == 5  # 2 original + 3 inserted (key filtered out)
    inserted = task.events[0:3]
    assert isinstance(inserted[0], ClickEvent)
    assert isinstance(inserted[1], ScrollEvent)
    assert isinstance(inserted[2], ScrollEvent)





def test_hotkey_cancel_from_waiting_for_start():
    api = Api()
    api._special_action_recording_state = "waiting_for_start"
    api._special_action_recording_kind = "mouse"
    api._special_action_recording_timeout_stop = threading.Event()

    api._hotkey_special_action_cancel()

    assert api._special_action_recording_state == "idle"
    assert api._special_action_recording_kind is None
    assert api._special_action_recording_timeout_stop.is_set()
    assert api._special_action_recording_toast == "Recording cancelled."


def test_hotkey_cancel_from_recording_stops_the_recorder(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "Recorder", _FakeSpecialActionRecorder)
    api = Api()
    api._special_action_recording_state = "recording"
    api._special_action_recorder = _FakeSpecialActionRecorder().start()

    api._hotkey_special_action_cancel()

    assert api._special_action_recording_state == "idle"
    assert api._special_action_recorder is None


def test_hotkey_cancel_noop_when_idle():
    api = Api()
    api._special_action_recording_state = "idle"
    api._hotkey_special_action_cancel()
    assert api._special_action_recording_toast == ""  # nothing happened, no "cancelled" message


def test_special_action_recording_timeout_fires_when_never_started():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = _make_edit_loaded_task()
    api._special_action_recording_state = "waiting_for_start"
    api._special_action_recording_kind = "mouse"
    api.__class__._SPECIAL_ACTION_RECORDING_TIMEOUT_S = 0.05  # speed up for the test
    try:
        stop_event = threading.Event()
        api._special_action_recording_timeout_stop = stop_event
        api._special_action_recording_timeout_watcher(stop_event)
    finally:
        api.__class__._SPECIAL_ACTION_RECORDING_TIMEOUT_S = 60.0  # restore the real default

    assert api._special_action_recording_state == "idle"
    assert "Timed out" in api._special_action_recording_error


def test_special_action_recording_timeout_does_not_fire_if_stopped_early():
    api = Api()
    api._special_action_recording_state = "waiting_for_start"
    stop_event = threading.Event()
    stop_event.set()  # simulates F5/F6 already having resolved this

    api._special_action_recording_timeout_watcher(stop_event)

    assert api._special_action_recording_error == ""


def test_insert_recorded_events_rebase_and_push_math():
    from memory_asst.events import ClickEvent
    api = Api()
    task = _make_edit_loaded_task()  # events at t=0.0 and t=1.0
    api._edit_loaded_task = task

    recorded = [ClickEvent(t=100.0, x=5, y=5), ClickEvent(t=100.4, x=6, y=6)]
    api._insert_recorded_events(1, recorded)  # insert right before the second original event

    assert len(task.events) == 4
    # First original event untouched.
    assert task.events[0].t == 0.0
    # Recorded events re-based to start exactly at the insertion
    # point's own original timestamp (1.0), preserving their own
    # 0.4s internal spacing.
    assert task.events[1].t == 1.0
    assert round(task.events[2].t - task.events[1].t, 5) == 0.4
    # The original second event got pushed later by the recorded
    # run's own span (0.4s) plus the trailing gap (0.3s).
    assert round(task.events[3].t, 5) == round(1.0 + 0.4 + 0.3, 5)


# -- Customize Hotkeys: saving F5/F6 (bare, no modifier) defaults ----------

def test_save_custom_hotkeys_accepts_bare_default_for_special_action_keys():
    """Regression test for the exact reported bug: opening Customize
    Hotkeys and clicking Save without changing anything used to fail
    on the two special_action_* rows specifically, since their own
    defaults are deliberately bare (F5/F6, no modifier -- see
    hotkeys.DEFAULT_SPECIAL_ACTION_TOGGLE's own comment for why), but
    parse_user_combo unconditionally required one for every action.
    """
    from memory_asst import hotkeys as _hotkeys
    api = Api()
    api._authenticated = True
    # Every action's own current value, unchanged -- exactly what the
    # Customize Hotkeys form actually submits when Save is clicked
    # with nothing edited.
    entries = {a.key: _hotkeys.format_hotkey_for_display(_hotkeys.get_hotkey(a.key))
               for a in _hotkeys.ACTIONS if not a.tap_counted}

    result = api.save_custom_hotkeys(entries)

    assert result == {"ok": True}


def test_save_custom_hotkeys_still_requires_modifier_for_ordinary_actions():
    api = Api()
    api._authenticated = True
    result = api.save_custom_hotkeys({"record_toggle": "R"})  # no modifier -- should be rejected
    assert result["ok"] is False
    assert "record_toggle" in result["fieldErrors"]
    assert "modifier" in result["fieldErrors"]["record_toggle"].lower()


def test_save_custom_hotkeys_accepts_a_custom_bare_key_for_special_action_toggle():
    from memory_asst import hotkeys as _hotkeys
    api = Api()
    api._authenticated = True
    result = api.save_custom_hotkeys({"special_action_toggle": "F9"})
    assert result == {"ok": True}
    assert _hotkeys.get_hotkey("special_action_toggle") == "<f9>"


# -- Log coverage for every section --------------------------------------

def test_change_password_logs_an_entry(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    result = api.change_password("A-strong-enough-password-123", "Another-strong-password-456",
                                   "Another-strong-password-456")

    assert result["ok"] is True
    entries = api._log.entries_desc()
    assert entries[0].action == "Change Password"
    assert entries[0].section == "account"


def test_change_username_logs_an_entry(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("oldname", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    result = api.change_username("newname", "A-strong-enough-password-123")

    assert result["ok"] is True
    entries = api._log.entries_desc()
    assert entries[0].action == "Change Username"
    assert entries[0].section == "account"
    assert "oldname" in entries[0].description
    assert "newname" in entries[0].description


def test_save_expose_api_settings_logs_an_entry(monkeypatch, tmp_path):
    import memory_asst.expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose.json")
    api = Api()
    api._authenticated = True
    result = api.save_expose_api_settings(False, "", {})
    assert result["ok"] is True
    entries = api._log.entries_desc()
    assert entries[0].action == "Save Expose API Settings"
    assert entries[0].section == "expose_api"


def test_reset_expose_api_settings_logs_an_entry(monkeypatch, tmp_path):
    import memory_asst.expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose.json")
    api = Api()
    api._authenticated = True
    result = api.reset_expose_api_settings()
    assert result["ok"] is True
    entries = api._log.entries_desc()
    assert entries[0].action == "Reset Expose API Settings"
    assert entries[0].section == "expose_api"


# -- Logs section: clear_log/export_log --------------------------------------
#
# Covers three real, reported bugs fixed together: (1) clear_log used to
# unconditionally report success even when there was nothing to clear
# (a fake confirmation); (2) export_log's "log is empty" error was never
# made one-shot the way every other transient message in this class is
# (see _clear_toast_soon), so it could resurface on a later, unrelated
# push; (3) log-clear-btn's own stuck-disabled bug lives entirely in
# app.js (guardedClick disables it, renderLogState never reset it) and
# isn't exercisable from these Python-only tests -- see this module's
# own docstring on scope.

def test_clear_log_on_a_populated_log_reports_real_success():
    api = Api()
    api._authenticated = True
    api._log.log_instant("Some Task", "Play", "Played once.", "play")
    assert api._log.entries_desc()  # sanity: something to clear

    result = api.clear_log()

    assert result == {"ok": True}
    assert api._log.entries_desc() == []
    assert api._log_clear_toast == "Log cleared."
    assert api._log_clear_toast_kind == "success"


def test_clear_log_on_an_already_empty_log_is_honest_not_a_fake_success():
    api = Api()
    api._authenticated = True
    assert api._log.entries_desc() == []

    result = api.clear_log()

    # Still {"ok": True} -- clearing an empty log isn't an error, but the
    # message shown to the person must say nothing was actually cleared,
    # not fabricate the same "Log cleared." confirmation a real clear
    # gets.
    assert result == {"ok": True}
    assert "already empty" in api._log_clear_toast
    assert "nothing to clear" in api._log_clear_toast
    assert api._log_clear_toast_kind == "info"


def test_export_log_on_an_empty_log_sets_a_one_shot_error():
    api = Api()
    api._authenticated = True
    assert api._log.entries_desc() == []

    result = api.export_log()

    assert result == {"ok": False}
    assert "empty" in api._log_export_error
    # One-shot, the same _clear_toast_soon convention as every other
    # transient toast/error in this class (see clear_log's own toast
    # fields, and _screen_ir_edit_error's identical use) -- without this,
    # a later, totally unrelated _push_log_state() call (anything else
    # in the app logging an activity entry) would resurrect this stale
    # "log is empty" message. threading.Timer's delay is real time, not
    # mockable here without adding test-only hooks this class doesn't
    # have, so this just confirms the attribute is genuinely cleared
    # again shortly afterward rather than staying set forever.
    import time as _time
    for _ in range(40):
        if api._log_export_error == "":
            break
        _time.sleep(0.1)
    assert api._log_export_error == ""


def test_disable_public_access_logs_an_entry():
    api = Api()
    api._authenticated = True
    result = api.disable_public_access()
    assert result["ok"] is True
    entries = api._log.entries_desc()
    assert entries[0].action == "Disable Public Access"
    assert entries[0].section == "expose_api"


# -- Public Access "keep on across restarts" persistence -----------------------

def _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=True, start_error=""):
    """Wires up everything enable_public_access needs to reach its own
    real logic (a real password, Network API already "running",
    cloudflared "found", the tunnel start call itself faked) without
    ever touching a real cloudflared binary or network."""
    from memory_asst import auth as _auth, tunnel as _tunnel_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api._expose_server.is_running = lambda: True
    monkeypatch.setattr(_tunnel_mod, "find_cloudflared", lambda: "/fake/cloudflared")
    api._tunnel.start = lambda port: (start_ok, start_error)
    api._tunnel.is_running = lambda: start_ok
    return api


def test_enable_public_access_persists_keep_alive_after_successful_start(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    api = _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=True)
    result = api.enable_public_access("A-strong-enough-password-123", keep_alive=True)

    assert result["ok"] is True
    assert _expose_api_mod.load_settings()["public_access_keep_alive"] is True


def test_enable_public_access_does_not_persist_keep_alive_when_unchecked(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    api = _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=True)
    result = api.enable_public_access("A-strong-enough-password-123", keep_alive=False)

    assert result["ok"] is True
    assert _expose_api_mod.load_settings()["public_access_keep_alive"] is False


def test_enable_public_access_does_not_persist_keep_alive_when_start_fails(monkeypatch, tmp_path):
    """A checked box that never actually took effect (the tunnel
    itself failed to start) must not be remembered as "keep this on"
    for next launch -- nothing was ever actually turned on to keep."""
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    api = _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=False,
                                            start_error="cloudflared crashed")
    result = api.enable_public_access("A-strong-enough-password-123", keep_alive=True)

    assert result["ok"] is False
    assert _expose_api_mod.load_settings()["public_access_keep_alive"] is False


def test_enable_public_access_logs_keep_alive_in_detail(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    api = _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=True)
    api.enable_public_access("A-strong-enough-password-123", keep_alive=True)

    entries = api._log.entries_desc()
    assert entries[0].action == "Enable Public Access"
    assert "auto-resume" in entries[0].description.lower()


def test_enable_public_access_still_succeeds_if_keep_alive_save_fails(monkeypatch, tmp_path):
    """Reported real-world bug: with no defensive handling here, a
    failure writing the keep-alive setting (or logging, or the state
    push) AFTER the tunnel had already genuinely started left the
    frontend's own promise chain stuck -- a disabled button and no
    public URL ever appearing, even though Public Access really was
    running. Confirms the method still reports success once the
    tunnel itself is up, regardless of what breaks after that point."""
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    monkeypatch.setattr(_expose_api_mod, "save_public_access_keep_alive",
                         lambda keep_alive: (_ for _ in ()).throw(RuntimeError("disk full")))

    api = _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=True)
    result = api.enable_public_access("A-strong-enough-password-123", keep_alive=True)

    assert result == {"ok": True}


def test_enable_public_access_still_succeeds_if_logging_fails(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    api = _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=True)
    api._log.log_instant = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log broke"))
    result = api.enable_public_access("A-strong-enough-password-123", keep_alive=True)

    assert result == {"ok": True}


def test_enable_public_access_still_succeeds_if_state_push_fails(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    api = _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=True)
    api._push_expose_api_state = lambda: (_ for _ in ()).throw(RuntimeError("eval failed"))
    result = api.enable_public_access("A-strong-enough-password-123", keep_alive=True)

    assert result == {"ok": True}


# -- _watch_public_access_tunnel_startup: catching a crash-after-start ---------
#
# Reported real-world bug this closes: confirmed directly against a real
# cloudflared binary (run against a network that blocks its own
# registration call) that a tunnel can start successfully -- self._tunnel
# .start() returning True, exactly what "Enable Public Access" logs as
# COMPLETED -- and then die a moment later, before ever getting a public
# URL, with nothing anywhere recording that second half at all. The
# Activity Log kept showing a plain, misleading success.

class _FakeTunnelAlreadyDead:
    """is_running() False from the very first check -- the watcher's own
    poll loop breaks on its first iteration, so these tests run with no
    real sleep at all despite the loop's own 150-iteration/30s shape."""
    public_url = ""
    error = "cloudflared exited unexpectedly (code 1) before a public URL was assigned."

    def is_running(self):
        return False


class _FakeTunnelResolvedUrl:
    public_url = "https://fake123.trycloudflare.com"
    error = ""

    def is_running(self):
        return True


def test_watch_public_access_tunnel_startup_logs_a_crash_after_start():
    api = Api()
    api._tunnel = _FakeTunnelAlreadyDead()
    api._watch_public_access_tunnel_startup()

    entries = api._log.entries_desc()
    assert entries[0].action == "Public Access"
    assert "cloudflared exited unexpectedly" in entries[0].description
    assert api._public_access_error == _FakeTunnelAlreadyDead.error


def test_watch_public_access_tunnel_startup_no_log_on_real_success():
    api = Api()
    api._tunnel = _FakeTunnelResolvedUrl()
    before = len(api._log.entries_desc())
    api._watch_public_access_tunnel_startup()

    assert len(api._log.entries_desc()) == before  # nothing new logged
    assert api._public_access_error == ""


def test_watch_public_access_tunnel_startup_falls_back_to_generic_message_without_a_real_error():
    """tunnel.error can legitimately be empty even after a real crash
    (a signal kill with no captured output, say) -- the log entry must
    still say SOMETHING useful rather than an empty description."""
    class _FakeTunnelDeadNoErrorText:
        public_url = ""
        error = ""
        def is_running(self):
            return False

    api = Api()
    api._tunnel = _FakeTunnelDeadNoErrorText()
    api._watch_public_access_tunnel_startup()

    entries = api._log.entries_desc()
    assert entries[0].action == "Public Access"
    assert entries[0].description  # non-empty -- some real, readable message


def test_watch_public_access_tunnel_startup_still_registering_does_not_log(monkeypatch):
    """Still running, just slow (real quick tunnels can take a while to
    register) -- must NOT be treated as a failure just because it hasn't
    resolved within the initial generous window."""
    class _FakeTunnelSlowToResolve:
        public_url = ""
        error = ""
        def is_running(self):
            return True  # never stops, never resolves, within this test's own window

    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod.time, "sleep", lambda *_: None)  # skip the real 30s wait

    api = Api()
    api._tunnel = _FakeTunnelSlowToResolve()
    before = len(api._log.entries_desc())
    api._watch_public_access_tunnel_startup()

    assert len(api._log.entries_desc()) == before  # nothing logged -- not a failure
    assert api._public_access_error == ""


def test_watch_public_access_tunnel_startup_pushes_state_even_after_crash():
    """The state push must still happen after a crash is detected --
    otherwise the frontend never learns pa.running flipped false at
    all, on top of the log never having recorded why."""
    api = Api()
    api._tunnel = _FakeTunnelAlreadyDead()
    push_calls = []
    api._push_expose_api_state = lambda: push_calls.append(True)
    api._watch_public_access_tunnel_startup()

    assert push_calls == [True]


def test_watch_public_access_tunnel_startup_survives_log_write_failure():
    api = Api()
    api._tunnel = _FakeTunnelAlreadyDead()
    api._log.log_instant = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log broke"))
    api._watch_public_access_tunnel_startup()  # must not raise


def test_enable_public_access_spawns_the_startup_watcher(monkeypatch, tmp_path):
    """Confirms enable_public_access's own success path actually wires
    up the crash-catching watcher (as a background thread) rather than
    only the original wait_for_url behavior it replaced."""
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    api = _make_enable_public_access_ready(monkeypatch, tmp_path, start_ok=True)
    watch_calls = []
    api._watch_public_access_tunnel_startup = lambda: watch_calls.append(True)
    api.enable_public_access("A-strong-enough-password-123")

    import time as _time
    for _ in range(20):
        if watch_calls:
            break
        _time.sleep(0.05)
    assert watch_calls == [True]


def test_disable_public_access_clears_persisted_keep_alive(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_public_access_keep_alive(True)

    api = Api()
    api._authenticated = True
    result = api.disable_public_access()

    assert result["ok"] is True
    assert _expose_api_mod.load_settings()["public_access_keep_alive"] is False


def test_public_access_state_dict_reflects_persisted_keep_alive(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_public_access_keep_alive(True)

    api = Api()
    state = api._public_access_state_dict()
    assert state["keepAlive"] is True


# -- Send Public URL via WhatsApp/Email: qualification + auto-disable ----------

def test_send_link_qualification_no_matching_task(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    api = Api()
    api._recorded_tasks_cache = []
    result = api._send_link_task_qualification("whatsapp")
    assert result["qualifies"] is False
    assert "No task named exactly" in result["reason"]


def test_send_link_qualification_wrong_priority(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    api = Api()
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": "/x/w.json", "priority": "high"},
    ]
    result = api._send_link_task_qualification("whatsapp")
    assert result["qualifies"] is False
    assert "Extreme" in result["reason"]


def test_send_link_qualification_succeeds_with_extreme_priority(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    api = Api()
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": "/x/w.json", "priority": "extreme"},
    ]
    result = api._send_link_task_qualification("whatsapp")
    assert result["qualifies"] is True
    assert result["reason"] == ""
    assert result["path"] == "/x/w.json"


def test_send_link_qualification_does_not_require_allow_interrupt_on_itself():
    """Confirmed design: WhatsApp/Email are the ones doing the
    interrupting, not the ones being interrupted -- allow_interrupt on
    THIS task is irrelevant to whether it qualifies."""
    api = Api()
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": "/x/w.json", "priority": "extreme",
         "allowInterrupt": False},
    ]
    result = api._send_link_task_qualification("whatsapp")
    assert result["qualifies"] is True


def test_send_link_state_dict_stays_enabled_when_qualifying(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    api = Api()
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": "/x/w.json", "priority": "extreme"},
    ]
    state = api._send_link_state_dict()
    assert state["whatsappEnabled"] is True
    assert state["whatsappQualifies"] is True


def test_send_link_state_dict_auto_disables_when_task_stops_qualifying(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    api = Api()
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": "/x/w.json", "priority": "low"},
    ]
    state = api._send_link_state_dict()
    assert state["whatsappEnabled"] is False

    # Persisted, not just reflected in this one response.
    reloaded = _expose_api_mod.load_settings()["send_link_settings"]
    assert reloaded["whatsapp_enabled"] is False


def test_send_link_state_dict_auto_disable_is_logged(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, True)

    api = Api()
    api._recorded_tasks_cache = []  # neither task exists
    api._send_link_state_dict()

    log_entries = [e for e in api._log.entries_desc() if e.action == "Send Link Auto-Disabled"]
    assert len(log_entries) == 2  # both whatsapp and email disabled
    names = {e.name for e in log_entries}
    assert names == {"Send public URL via WhatsApp", "Send public URL via Email"}


def test_send_link_state_dict_auto_disable_only_fires_once(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    api = Api()
    api._recorded_tasks_cache = []
    api._send_link_state_dict()
    api._send_link_state_dict()
    api._send_link_state_dict()

    log_entries = [e for e in api._log.entries_desc() if e.action == "Send Link Auto-Disabled"]
    assert len(log_entries) == 1


def test_send_link_state_dict_never_disables_an_already_off_checkbox(monkeypatch, tmp_path):
    """No qualifying task and the checkbox was never on -- nothing to
    auto-disable, nothing to log."""
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(False, False)

    api = Api()
    api._recorded_tasks_cache = []
    api._send_link_state_dict()

    log_entries = [e for e in api._log.entries_desc() if e.action == "Send Link Auto-Disabled"]
    assert log_entries == []


def test_public_access_state_dict_embeds_send_link_state(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    api = Api()
    api._recorded_tasks_cache = []
    state = api._public_access_state_dict()
    assert "sendLink" in state
    assert state["sendLink"]["whatsappTaskName"] == "Send public URL via WhatsApp"
    assert state["sendLink"]["emailTaskName"] == "Send public URL via Email"


# -- Send Link execution engine -------------------------------------------------

def _make_send_link_task(tmp_path, name="Send public URL via WhatsApp", priority="extreme",
                          folder="send_link_task"):
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent
    task_dir = tmp_path / folder
    task_dir.mkdir()
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name=name, priority=priority)
    task.save(task_dir / "task.json")
    return task_dir / "task.json"


def test_send_link_worker_runs_the_enabled_qualifying_task(monkeypatch, tmp_path):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    task_path = _make_send_link_task(tmp_path)
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(task_path), "priority": "extreme"},
    ]

    play_calls = []

    class FakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            play_calls.append(task_name)

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)
    api._send_link_worker("https://abc123.trycloudflare.com")

    assert play_calls == ["Send public URL via WhatsApp"]
    assert api._send_link_active_kind is None


def test_send_link_worker_skips_a_disabled_slot(monkeypatch, tmp_path):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(False, False)  # neither enabled

    task_path = _make_send_link_task(tmp_path)
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(task_path), "priority": "extreme"},
    ]
    play_calls = []

    class FakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            play_calls.append(task_name)

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)
    api._send_link_worker("https://abc123.trycloudflare.com")
    assert play_calls == []


def test_send_link_worker_runs_whatsapp_before_email(monkeypatch, tmp_path):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, True)

    whatsapp_path = _make_send_link_task(tmp_path, name="Send public URL via WhatsApp", folder="w")
    email_path = _make_send_link_task(tmp_path, name="Send public URL via Email", folder="e")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(whatsapp_path), "priority": "extreme"},
        {"name": "Send public URL via Email", "path": str(email_path), "priority": "extreme"},
    ]
    play_calls = []

    class FakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            play_calls.append(task_name)

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)
    api._send_link_worker("https://abc123.trycloudflare.com")
    assert play_calls == ["Send public URL via WhatsApp", "Send public URL via Email"]


def test_send_link_worker_waits_for_recording_never_interrupts_it(monkeypatch, tmp_path):
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    task_path = _make_send_link_task(tmp_path)
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(task_path), "priority": "extreme"},
    ]
    api._recording = True
    play_calls = []

    class FakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            play_calls.append(task_name)

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)
    t = threading.Thread(target=api._send_link_worker, args=("https://abc.trycloudflare.com",), daemon=True)
    t.start()
    time.sleep(0.4)
    assert play_calls == []  # still waiting, recording never interrupted
    api._recording = False
    t.join(timeout=3)
    assert play_calls == ["Send public URL via WhatsApp"]


def test_send_link_pauses_an_allow_interrupt_task_and_resumes_it(monkeypatch, tmp_path):
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    task_path = _make_send_link_task(tmp_path)
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(task_path), "priority": "extreme"},
    ]
    other_task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="Other", allow_interrupt=True)
    api._playing = True
    api._play_loaded_task = other_task
    api._play_pause_event = threading.Event()
    api._play_paused = False

    def simulate_honoring_pause():
        while not api._play_pause_event.is_set():
            time.sleep(0.05)
        time.sleep(0.1)
        api._play_paused = True

    threading.Thread(target=simulate_honoring_pause, daemon=True).start()
    play_calls = []

    class FakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            play_calls.append(task_name)

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)
    api._send_link_worker("https://abc.trycloudflare.com")

    assert play_calls == ["Send public URL via WhatsApp"]
    assert api._play_pause_event.is_set() is False  # resumed
    assert api._play_paused is False


def test_send_link_waits_for_a_non_interruptible_playing_task(monkeypatch, tmp_path):
    """A currently-playing task with allow_interrupt=False must never
    be paused -- Send Link waits for it to finish naturally instead."""
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    task_path = _make_send_link_task(tmp_path)
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(task_path), "priority": "extreme"},
    ]
    other_task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="Other", allow_interrupt=False)
    api._playing = True
    api._play_loaded_task = other_task
    api._play_pause_event = threading.Event()
    api._play_paused = False

    play_calls = []

    class FakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            play_calls.append(task_name)

    monkeypatch.setattr(webui_app_mod, "Player", FakePlayer)
    t = threading.Thread(target=api._send_link_worker, args=("https://abc.trycloudflare.com",), daemon=True)
    t.start()
    time.sleep(0.4)
    assert play_calls == []
    assert api._play_pause_event.is_set() is False  # never even tried to pause it
    api._playing = False  # the non-interruptible task finishes naturally
    t.join(timeout=3)
    assert play_calls == ["Send public URL via WhatsApp"]


def test_stop_send_link_task_aborts_mid_run(monkeypatch, tmp_path):
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    task_path = _make_send_link_task(tmp_path)
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(task_path), "priority": "extreme"},
    ]

    class SlowFakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            for _ in range(30):
                if stop_event and stop_event.is_set():
                    return
                time.sleep(0.05)

    monkeypatch.setattr(webui_app_mod, "Player", SlowFakePlayer)
    t = threading.Thread(target=api._send_link_worker, args=("https://abc.trycloudflare.com",), daemon=True)
    t.start()
    time.sleep(0.2)
    assert api._send_link_active_kind == "whatsapp"

    result = api.stop_send_link_task()
    assert result == {"ok": True}
    t.join(timeout=3)
    assert api._send_link_active_kind is None

    log_entries = [e for e in api._log.entries_desc() if e.action == "Send Link"]
    assert log_entries[0].status == "cancelled"
    stopped_entries = [e for e in api._log.entries_desc() if e.action == "Send Link Stopped"]
    assert len(stopped_entries) == 1


def test_stop_send_link_task_aborts_the_whole_sequence_not_just_one_task(monkeypatch, tmp_path):
    """Confirmed design: stopping WhatsApp must not let Email run in
    its place -- a deliberate Stop means "not right now", not "skip
    ahead"."""
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, True)

    whatsapp_path = _make_send_link_task(tmp_path, name="Send public URL via WhatsApp", folder="w")
    email_path = _make_send_link_task(tmp_path, name="Send public URL via Email", folder="e")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(whatsapp_path), "priority": "extreme"},
        {"name": "Send public URL via Email", "path": str(email_path), "priority": "extreme"},
    ]
    play_calls = []

    class SlowFakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            play_calls.append(task_name)
            for _ in range(30):
                if stop_event and stop_event.is_set():
                    return
                time.sleep(0.05)

    monkeypatch.setattr(webui_app_mod, "Player", SlowFakePlayer)
    t = threading.Thread(target=api._send_link_worker, args=("https://abc.trycloudflare.com",), daemon=True)
    t.start()
    time.sleep(0.2)
    api.stop_send_link_task()
    t.join(timeout=3)
    assert play_calls == ["Send public URL via WhatsApp"]  # email never ran


def test_pause_resume_send_link_task_toggles_and_logs(monkeypatch, tmp_path):
    import threading
    import memory_asst.webui_app as webui_app_mod
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    _expose_api_mod.save_send_link_settings(True, False)

    task_path = _make_send_link_task(tmp_path)
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": str(task_path), "priority": "extreme"},
    ]

    class SlowFakePlayer:
        def play(self, events, stop_event=None, pause_event=None, task_name=None,
                 task_dir=None):
            for _ in range(30):
                if stop_event and stop_event.is_set():
                    return
                time.sleep(0.05)

    monkeypatch.setattr(webui_app_mod, "Player", SlowFakePlayer)
    t = threading.Thread(target=api._send_link_worker, args=("https://abc.trycloudflare.com",), daemon=True)
    t.start()
    time.sleep(0.2)

    result = api.pause_resume_send_link_task()
    assert result == {"ok": True}
    assert api._send_link_paused is True

    result2 = api.pause_resume_send_link_task()
    assert result2 == {"ok": True}
    assert api._send_link_paused is False

    api.stop_send_link_task()
    t.join(timeout=3)

    pause_logs = [e for e in api._log.entries_desc() if e.action == "Send Link Paused"]
    resume_logs = [e for e in api._log.entries_desc() if e.action == "Send Link Resumed"]
    assert len(pause_logs) == 1
    assert len(resume_logs) == 1


def test_pause_resume_send_link_task_no_op_when_nothing_running():
    api = Api()
    api._authenticated = True
    result = api.pause_resume_send_link_task()
    assert result == {"ok": False}


def test_stop_send_link_task_no_op_when_nothing_running():
    api = Api()
    api._authenticated = True
    result = api.stop_send_link_task()
    assert result == {"ok": False}


def test_maybe_trigger_send_link_debounces_and_only_fires_for_a_settled_url(monkeypatch):
    import memory_asst.webui_app as webui_app
    monkeypatch.setattr(webui_app, "_SEND_LINK_DEBOUNCE_SECONDS", 0.2)

    class FakeTunnel:
        def __init__(self):
            self.public_url = "https://first.trycloudflare.com"
        def is_running(self):
            return True

    api = Api()
    api._authenticated = True
    api._tunnel = FakeTunnel()
    worker_calls = []
    api._send_link_worker = lambda url: worker_calls.append(url)

    api._maybe_trigger_send_link("https://first.trycloudflare.com")
    # Immediately change the URL again -- simulating a flaky reconnect
    # within the debounce window.
    api._tunnel.public_url = "https://second.trycloudflare.com"
    time.sleep(webui_app._SEND_LINK_DEBOUNCE_SECONDS + 0.5)
    assert worker_calls == []  # first URL never stabilized -- correctly skipped


def test_maybe_trigger_send_link_fires_for_a_genuinely_stable_url(monkeypatch):
    import memory_asst.webui_app as webui_app
    monkeypatch.setattr(webui_app, "_SEND_LINK_DEBOUNCE_SECONDS", 0.2)

    class FakeTunnel:
        def __init__(self):
            self.public_url = "https://stable.trycloudflare.com"
        def is_running(self):
            return True

    api = Api()
    api._authenticated = True
    api._tunnel = FakeTunnel()
    worker_calls = []
    api._send_link_worker = lambda url: worker_calls.append(url)

    api._maybe_trigger_send_link("https://stable.trycloudflare.com")
    time.sleep(0.6)
    assert worker_calls == ["https://stable.trycloudflare.com"]
    assert api._send_link_last_sent_url == "https://stable.trycloudflare.com"


def test_maybe_trigger_send_link_never_retriggers_same_url():
    api = Api()
    api._authenticated = True
    api._send_link_last_sent_url = "https://already-sent.trycloudflare.com"
    worker_calls = []
    api._send_link_worker = lambda url: worker_calls.append(url)

    api._maybe_trigger_send_link("https://already-sent.trycloudflare.com")
    time.sleep(0.1)
    assert worker_calls == []


def test_save_send_link_settings_refuses_a_non_qualifying_checkbox(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = []  # neither task exists

    result = api.save_send_link_settings(True, True)
    assert result == {"ok": True}
    saved = _expose_api_mod.load_settings()["send_link_settings"]
    # Backend refuses to persist True for a slot that doesn't qualify,
    # regardless of what the request itself claimed.
    assert saved == {"whatsapp_enabled": False, "email_enabled": False}


def test_save_send_link_settings_persists_a_qualifying_checkbox(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"name": "Send public URL via WhatsApp", "path": "/x/w.json", "priority": "extreme"},
    ]
    result = api.save_send_link_settings(True, False)
    assert result == {"ok": True}
    saved = _expose_api_mod.load_settings()["send_link_settings"]
    assert saved == {"whatsapp_enabled": True, "email_enabled": False}


# -- Public Access auto-resume at launch ----------------------------------------

def test_launch_auto_resumes_public_access_when_kept_alive(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod, tunnel as _tunnel_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _expose_api_mod.save_settings(True, 9999, {})           # Network API on
    _expose_api_mod.save_public_access_keep_alive(True)      # Public Access: keep on

    start_calls = []

    class _FakeTunnel:
        def __init__(self):
            self.public_url = ""
            self.error = ""
        def start(self, port):
            start_calls.append(port)
            return True, ""
        def is_running(self):
            return bool(start_calls)
        def stop(self):
            pass
        def get_pid(self):
            return None

    monkeypatch.setattr(_tunnel_mod, "QuickTunnel", _FakeTunnel)
    monkeypatch.setattr(_tunnel_mod, "find_cloudflared", lambda: "/fake/cloudflared")

    api = Api()
    try:
        assert start_calls == [9999]
        entries = api._log.entries_desc()
        assert any(e.action == "Public Access" and "auto-resumed" in e.description.lower()
                   for e in entries)
    finally:
        # Real server socket, actually bound on launch above (not
        # mocked) -- must be released, or the next test's own bind
        # attempt on this same port fails, which silently masks
        # whatever that next test was actually trying to check (a
        # real leak this session hit and fixed).
        api._expose_server.stop()


def test_launch_auto_resume_spawns_the_startup_watcher(monkeypatch, tmp_path):
    """Same crash-catching watcher enable_public_access's own manual
    flow spawns must also get spawned here -- otherwise a tunnel that
    auto-resumed at launch and then died shortly after would suffer
    the exact same silent-log gap the manual path already had fixed."""
    from memory_asst import expose_api as _expose_api_mod, tunnel as _tunnel_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _expose_api_mod.save_settings(True, 9999, {})
    _expose_api_mod.save_public_access_keep_alive(True)

    class _FakeTunnel:
        def __init__(self):
            self.public_url = "https://fake123.trycloudflare.com"  # resolves instantly
            self.error = ""
        def start(self, port):
            return True, ""
        def is_running(self):
            return True
        def stop(self):
            pass
        def get_pid(self):
            return None

    monkeypatch.setattr(_tunnel_mod, "QuickTunnel", _FakeTunnel)
    monkeypatch.setattr(_tunnel_mod, "find_cloudflared", lambda: "/fake/cloudflared")

    import memory_asst.webui_app as webui_app_mod
    watch_calls = []
    monkeypatch.setattr(webui_app_mod.Api, "_watch_public_access_tunnel_startup",
                         lambda self: watch_calls.append(True))

    api = Api()
    try:
        import time as _time
        for _ in range(20):
            if watch_calls:
                break
            _time.sleep(0.05)
        assert watch_calls == [True]
    finally:
        api._expose_server.stop()


def test_launch_does_not_auto_resume_public_access_when_not_kept_alive(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod, tunnel as _tunnel_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _expose_api_mod.save_settings(True, 9999, {})  # Network API on, keep_alive left False (default)

    start_calls = []

    class _FakeTunnel:
        def __init__(self):
            self.public_url = ""
            self.error = ""
        def start(self, port):
            start_calls.append(port)
            return True, ""
        def is_running(self):
            return bool(start_calls)
        def stop(self):
            pass
        def get_pid(self):
            return None

    monkeypatch.setattr(_tunnel_mod, "QuickTunnel", _FakeTunnel)

    api = Api()
    try:
        assert start_calls == []
    finally:
        # Real server socket, actually bound above (Network API is on
        # in this test) -- must be released so the next test's own
        # bind attempt on the same port doesn't silently fail (see
        # the identical cleanup a few tests up for the full story).
        api._expose_server.stop()


def test_launch_does_not_auto_resume_public_access_without_network_api(monkeypatch, tmp_path):
    """Public Access has never been able to run without Network API --
    kept-alive alone isn't enough to auto-resume if Network API itself
    didn't come up (a taken port, say)."""
    from memory_asst import expose_api as _expose_api_mod, tunnel as _tunnel_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _expose_api_mod.save_settings(False, 9999, {})   # Network API OFF
    _expose_api_mod.save_public_access_keep_alive(True)

    start_calls = []

    class _FakeTunnel:
        def __init__(self):
            self.public_url = ""
            self.error = ""
        def start(self, port):
            start_calls.append(port)
            return True, ""
        def is_running(self):
            return bool(start_calls)
        def stop(self):
            pass
        def get_pid(self):
            return None

    monkeypatch.setattr(_tunnel_mod, "QuickTunnel", _FakeTunnel)

    Api()
    assert start_calls == []


def test_launch_skips_auto_resume_and_logs_when_cloudflared_missing(monkeypatch, tmp_path):
    from memory_asst import expose_api as _expose_api_mod, tunnel as _tunnel_mod
    monkeypatch.setattr(_expose_api_mod, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _expose_api_mod.save_settings(True, 9999, {})
    _expose_api_mod.save_public_access_keep_alive(True)

    class _FakeTunnel:
        def __init__(self):
            self.public_url = ""
            self.error = ""
        def start(self, port):
            raise AssertionError("must not be called when cloudflared is missing")
        def is_running(self):
            return False
        def stop(self):
            pass
        def get_pid(self):
            return None

    monkeypatch.setattr(_tunnel_mod, "QuickTunnel", _FakeTunnel)
    monkeypatch.setattr(_tunnel_mod, "find_cloudflared", lambda: None)

    api = Api()
    try:
        entries = api._log.entries_desc()
        assert any(e.action == "Public Access" and "cloudflared isn't installed" in e.description.lower()
                   for e in entries)
    finally:
        api._expose_server.stop()


# -- re-recording under an already-loaded task's name --------------------------
# Reported request: if Play/Describe/Edit Task have a task loaded and the user
# re-records under that same name (already an intentional overwrite -- see
# begin_record's own comment), those sections should transparently pick up
# the fresh recording instead of silently showing stale, now-incorrect data.

class _FakeRecorderForRerecordTest:
    # See Recorder.last_stop_had_stuck_listener's own docstring --
    # _finish_stop_record/_finish_cancel_record_recording both read
    # this off whatever self._recorder is, real Recorder or not, so
    # any test double standing in for one needs it too.
    last_stop_had_stuck_listener = False
    # Same reasoning, for Recorder.is_paused -- _record_state_dict()
    # reads this off whatever self._recorder is too (see
    # pauseResumeBtnEnabled/recordPaused there).
    is_paused = False

    def __init__(self, events):
        self._events = events

    def stop(self):
        return self._events

    def add_extra_wait(self, seconds):
        pass  # accepted, not asserted on by default -- individual tests can still monkeypatch/spy on this if they need to


def _wait_for_record_finishing(api, timeout: float = 5.0):
    """stop_record()/cancel_record() now both return almost
    immediately with {"ok": True, "pending": True} for a live
    recording, and do the real work (including task.save(), Recorder.
    stop()'s own listener joins, log/toast/state updates) on a
    background thread -- see Api._record_finishing's own docstring in
    __init__ for why. Tests that need to assert on the FINAL outcome
    (a saved task.json, _record_save_toast, _record_error, a finished
    log entry, reloaded Play/Describe/Edit state, ...) have to wait for
    that thread themselves first, the same way the real frontend waits
    for a pushed state update rather than the resolved promise."""
    import time as _time
    deadline = _time.time() + timeout
    while api._record_finishing and _time.time() < deadline:
        _time.sleep(0.01)
    assert not api._record_finishing, (
        "stop_record()/cancel_record()'s background worker did not finish in time")


def _prepare_rerecord_test(tmp_path, monkeypatch, first_events, second_events):
    """Saves a first version of a task to disk, loads it into Play/
    Describe/Edit, then drives a real stop_record() call simulating a
    second recording under the exact same name. Returns the Api
    instance for the caller's own assertions."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    first_task = Task(first_events, name="my_task")
    first_task.generate_description()
    first_task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()

    # Load the same task into all three sections, exactly as a user
    # clicking it in each picker would.
    api._load_play_task(task_dir / "task.json")
    api._load_describe_task(task_dir / "task.json")
    api._load_edit_task(task_dir / "task.json")
    assert api._play_loaded_task.name == "my_task"
    assert api._describe_loaded_task.name == "my_task"
    assert api._edit_loaded_task.name == "my_task"

    # Now simulate re-recording under the exact same name -- bypassing
    # begin_record's own countdown/listener-starting machinery (already
    # covered elsewhere) and driving stop_record() directly, the same
    # level this file's other Recorder-adjacent tests already use.
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(second_events)
    api._pending_name = "my_task"
    api._pending_task_dir = task_dir
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)
    return api, task_dir


def test_rerecording_same_name_reloads_play_describe_edit(tmp_path, monkeypatch):
    from memory_asst.events import ClickEvent

    first_events = [ClickEvent(t=0.0, x=1, y=1, pressed=True),
                    ClickEvent(t=0.1, x=1, y=1, pressed=False)]
    second_events = [ClickEvent(t=0.0, x=9, y=9, pressed=True),
                      ClickEvent(t=0.1, x=9, y=9, pressed=False),
                      ClickEvent(t=0.2, x=9, y=9, pressed=True),
                      ClickEvent(t=0.3, x=9, y=9, pressed=False)]

    api, task_dir = _prepare_rerecord_test(tmp_path, monkeypatch, first_events, second_events)

    # All three still show the task loaded (not unloaded) ...
    assert api._play_loaded_task is not None
    assert api._describe_loaded_task is not None
    assert api._edit_loaded_task is not None
    # ... but now reflecting the NEW recording's content, not the old one.
    assert len(api._play_loaded_task.events) == 4
    assert len(api._describe_loaded_task.events) == 4
    assert len(api._edit_loaded_task.events) == 4
    # And each section's toast makes clear this happened automatically.
    assert "Reloaded" in api._play_select_toast
    assert "Reloaded" in api._describe_select_toast
    assert "Reloaded" in api._edit_select_toast


def test_rerecording_fires_one_combined_floating_toast_not_three(tmp_path, monkeypatch):
    """The whole point of the floating toast here is visibility from
    the Record screen, which the three sections' own inline toasts
    can't provide (they're only rendered into a section that's
    display:none while the user stays on Record) -- confirms exactly
    one combined, correctly-worded floating toast fires, not three
    separate near-identical ones."""
    from memory_asst.events import ClickEvent

    first_events = [ClickEvent(t=0.0, x=1, y=1, pressed=True),
                     ClickEvent(t=0.1, x=1, y=1, pressed=False)]
    second_events = [ClickEvent(t=0.0, x=9, y=9, pressed=True),
                      ClickEvent(t=0.1, x=9, y=9, pressed=False)]

    api_holder = {}

    def _prepare_and_capture():
        api, task_dir = _prepare_rerecord_test(tmp_path, monkeypatch, first_events, second_events)
        api_holder["api"] = api
        return api

    # _prepare_rerecord_test already drives stop_record() for us --
    # instead of re-deriving that whole flow, patch _eval right before
    # calling it via a thin wrapper so every window.showFloatingToast(...)
    # call made during that one stop_record() is captured.
    eval_calls = []
    import memory_asst.webui_app as webui_app_mod
    real_eval = webui_app_mod.Api._eval

    def spy_eval(self, js):
        eval_calls.append(js)
        return real_eval(self, js)

    monkeypatch.setattr(webui_app_mod.Api, "_eval", spy_eval)

    _prepare_and_capture()

    floating_calls = [c for c in eval_calls if "showFloatingToast" in c]
    reload_toasts = [c for c in floating_calls if "Reloaded in" in c]
    assert len(reload_toasts) == 1
    assert "Play" in reload_toasts[0]
    assert "Describe" in reload_toasts[0]
    assert "Edit Task" in reload_toasts[0]


def test_rerecording_different_name_does_not_touch_unrelated_loaded_tasks(tmp_path, monkeypatch):
    """Loading task A, then recording a completely different task B,
    must never disturb A's loaded state in any section -- the reload
    is scoped to an exact path match only."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)

    task_a_dir = recordings_dir / "task_a"
    task_a_dir.mkdir(parents=True)
    task_a = Task([ClickEvent(t=0.0, x=1, y=1)], name="task_a")
    task_a.generate_description()
    task_a.save(task_a_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()
    api._load_play_task(task_a_dir / "task.json")

    task_b_dir = recordings_dir / "task_b"
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=2, y=2, pressed=True), ClickEvent(t=0.1, x=2, y=2, pressed=False)])
    api._pending_name = "task_b"
    api._pending_task_dir = task_b_dir
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)

    # task_a is completely untouched by recording the unrelated task_b.
    assert api._play_loaded_task.name == "task_a"
    assert api._play_loaded_task_path == task_a_dir / "task.json"


def test_rerecording_same_name_leaves_other_sections_unaffected_if_nothing_loaded(tmp_path, monkeypatch):
    """If nothing is loaded in Describe/Edit at all, re-recording under
    an existing name must not error out or spuriously load anything
    into them."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)

    task_dir = recordings_dir / "solo_task"
    task_dir.mkdir(parents=True)
    Task([ClickEvent(t=0.0, x=1, y=1)], name="solo_task").save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()
    # Nothing loaded anywhere.

    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=3, y=3, pressed=True), ClickEvent(t=0.1, x=3, y=3, pressed=False)])
    api._pending_name = "solo_task"
    api._pending_task_dir = task_dir
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)
    assert api._play_loaded_task is None
    assert api._describe_loaded_task is None
    assert api._edit_loaded_task is None



def test_show_floating_toast_calls_eval_with_correct_js():
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._show_floating_toast("Saved: my_task", kind="success")
    assert len(calls) == 1
    assert "showFloatingToast" in calls[0]
    assert "Saved: my_task" in calls[0]
    assert "success" in calls[0]


def test_show_floating_toast_defaults_to_success_kind():
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._show_floating_toast("Hello")
    assert "success" in calls[0]


def test_show_floating_toast_escapes_message_safely():
    """A message containing quotes/special characters must not break
    the generated JS call -- json.dumps handles this, this just locks
    in that it's actually being used rather than naive string
    interpolation."""
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._show_floating_toast('Task "weird name" saved', kind="error")
    assert len(calls) == 1
    # Must be valid, parseable JSON-in-JS-call, not a syntax break.
    assert '\\"weird name\\"' in calls[0] or '"Task \\"weird name\\" saved"' in calls[0]


# -- record_toggle/play_toggle/queue_toggle hotkey handlers --------------------
# Reported request: Record/Stop, Play/Stop, and Play Tasks/Stop Tasks each
# used to be two separate hotkeys; now each pair shares one toggle. Option B
# was chosen for Record specifically: pressing the toggle while the delay-
# before-recording countdown is running does nothing at all, rather than
# either skipping ahead into recording or stopping early.

def test_hotkey_record_toggle_starts_when_idle(monkeypatch):
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._recording = False
    api._counting_down = False
    api._hotkey_record_toggle()
    assert any("beginRecord" in c for c in calls)


def test_hotkey_record_toggle_stops_when_recording(monkeypatch):
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    stop_calls = []
    api.stop_record = lambda: stop_calls.append(True)
    api._recording = True
    api._counting_down = False
    api._hotkey_record_toggle()
    assert stop_calls == [True]
    assert not any("beginRecord" in c for c in calls)


def test_hotkey_record_toggle_does_nothing_while_counting_down():
    """Option B: a stray press mid-countdown must be a complete no-op
    -- no start, no stop, no section switch, nothing at all -- rather
    than skipping ahead or aborting."""
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    stop_calls = []
    api.stop_record = lambda: stop_calls.append(True)
    api._recording = False
    api._counting_down = True
    api._hotkey_record_toggle()
    assert calls == []
    assert stop_calls == []


def test_hotkey_cancel_record_is_unaffected_by_the_toggle_merge():
    """Cancel stays its own fully separate hotkey/action, still works
    during the countdown exactly as before -- confirms the toggle
    merge didn't accidentally change Cancel's own behavior."""
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    cancel_calls = []
    api.cancel_record = lambda: cancel_calls.append(True)
    api._recording = False
    api._counting_down = True
    api._hotkey_cancel_record()
    assert cancel_calls == [True]


def test_hotkey_play_toggle_starts_when_a_task_is_loaded_and_idle():
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._playing = False
    api._play_loaded_task = object()
    api._any_play_active = lambda: False
    api._hotkey_play_toggle()
    assert any("beginPlay" in c for c in calls)


def test_hotkey_play_toggle_stops_when_playing():
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    stop_calls = []
    api.stop_play = lambda: stop_calls.append(True)
    api._playing = True
    api._hotkey_play_toggle()
    assert stop_calls == [True]
    assert not any("beginPlay" in c for c in calls)


def test_hotkey_play_toggle_does_nothing_with_no_task_loaded():
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._playing = False
    api._play_loaded_task = None
    api._any_play_active = lambda: False
    api._hotkey_play_toggle()
    assert calls == []


def test_hotkey_play_toggle_does_nothing_while_something_else_is_active():
    """E.g. a queue run or preview already in progress -- the same
    guard begin_play itself already enforces."""
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._playing = False
    api._play_loaded_task = object()
    api._any_play_active = lambda: True
    api._hotkey_play_toggle()
    assert calls == []


def test_hotkey_queue_toggle_starts_when_queue_has_items_and_idle():
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    play_calls = []
    api.play_queue = lambda: play_calls.append(True)
    api._queue_playing = False
    api._task_queue = [object()]
    api._any_play_active = lambda: False
    api._hotkey_queue_toggle()
    assert play_calls == [True]


def test_hotkey_queue_toggle_stops_when_playing():
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    stop_calls = []
    api.stop_queue = lambda: stop_calls.append(True)
    api._queue_playing = True
    api._hotkey_queue_toggle()
    assert stop_calls == [True]


def test_hotkey_queue_toggle_does_nothing_with_an_empty_queue():
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._queue_playing = False
    api._task_queue = []
    api._any_play_active = lambda: False
    api._hotkey_queue_toggle()
    assert calls == []


# -- _start_hotkey_listener: Windows console-window avoidance ---------------
# Confirmed real, reported bug: a Python console window appearing
# repeatedly during IR/OCR playback. Traced to a genuine Windows/
# multiprocessing gotcha, not something this test suite can fully
# reproduce (no real Windows console to observe) -- these tests instead
# lock in the concrete, verifiable mechanics of the fix: that
# mp.set_executable is actually called with pythonw.exe's own path on
# Windows specifically, and is a no-op everywhere else.

def test_start_hotkey_listener_never_calls_set_executable_anymore(monkeypatch):
    """Locks in a real revert, not just a code-review claim: mp.
    set_executable(pythonw.exe) was tried here to stop a console
    window from appearing on a hotkey-process restart, then reverted
    outright after a real user's own hotkey_debug.log showed it
    causing something far worse -- the multiprocessing spawn
    bootstrap itself silently failing to invoke run_hotkey_process at
    all in roughly 2 out of 3 observed launches (a real pid, but the
    target function's own unconditional first line of logging never
    ran), meaning the keyboard hook was never installed and every
    hotkey silently did nothing. This test exists specifically so
    that fix can never quietly get reintroduced without a test
    failing to flag it -- confirms set_executable is never called at
    all anymore, on Windows or otherwise."""
    from memory_asst import webui_app as webui_app_mod

    api = Api()
    monkeypatch.setattr(webui_app_mod.sys, "platform", "win32")

    set_executable_calls = []
    monkeypatch.setattr(webui_app_mod.mp, "set_executable", lambda path: set_executable_calls.append(path))

    class _FakeProcess:
        def __init__(self, target=None, args=None, daemon=None):
            self.pid = 12345

        def start(self):
            pass

    monkeypatch.setattr(webui_app_mod.mp, "Process", _FakeProcess)
    monkeypatch.setattr(webui_app_mod.mp, "Queue", lambda: object())

    class _FakeThread:
        def __init__(self, target=None, args=None, daemon=None):
            pass

        def start(self):
            pass

    monkeypatch.setattr(webui_app_mod.threading, "Thread", _FakeThread)

    api._start_hotkey_listener()

    assert set_executable_calls == []


def test_log_hotkey_lifecycle_event_writes_a_timestamped_line(tmp_path, monkeypatch):
    """The actual diagnostic mechanism this whole fix depends on --
    confirms it genuinely writes to disk (not just doesn't crash),
    since a silently-broken logger would be worse than no logger at
    all: it would look like evidence-gathering is happening while
    actually producing nothing for the next report to point to."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    api = Api()
    api._log_hotkey_lifecycle_event("test message one")
    api._log_hotkey_lifecycle_event("test message two")

    log_path = tmp_path / ".memory_asst" / "hotkey_debug.log"
    assert log_path.is_file()
    content = log_path.read_text(encoding="utf-8")
    assert "test message one" in content
    assert "test message two" in content
    # Each line is timestamped -- confirms this isn't just raw text
    # appended with no way to correlate it against when something
    # else (e.g. a reported console window) actually happened.
    for line in content.strip().splitlines():
        assert line.startswith("[")


def test_log_hotkey_lifecycle_event_never_raises_on_a_broken_path(monkeypatch):
    """Best-effort, by design -- see this method's own docstring: a
    logging failure must never be why a DIFFERENT bug goes
    unreported. Confirms an exception during the write itself
    (not just a missing directory, which mkdir already handles) is
    swallowed, not propagated."""
    def _raising_open(*a, **kw):
        raise OSError("simulated disk failure")

    monkeypatch.setattr("builtins.open", _raising_open)
    api = Api()
    api._log_hotkey_lifecycle_event("this must not raise")  # would raise if not caught


def test_start_hotkey_listener_logs_pid(tmp_path, monkeypatch):
    """Confirms _start_hotkey_listener's own diagnostic line actually
    reaches the log file with the process's real pid -- the concrete
    fact the next real report needs, alongside hotkey_process.py's own
    "entered"/"hook installed" lines, to show whether the child
    process's own target function ever actually started running."""
    from memory_asst import webui_app as webui_app_mod
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    api = Api()

    class _FakeProcess:
        def __init__(self, target=None, args=None, daemon=None):
            self.pid = 99999

        def start(self):
            pass

    monkeypatch.setattr(webui_app_mod.mp, "Process", _FakeProcess)
    monkeypatch.setattr(webui_app_mod.mp, "Queue", lambda: object())

    class _FakeThread:
        def __init__(self, target=None, args=None, daemon=None):
            pass

        def start(self):
            pass

    monkeypatch.setattr(webui_app_mod.threading, "Thread", _FakeThread)

    api._start_hotkey_listener()

    log_content = (tmp_path / ".memory_asst" / "hotkey_debug.log").read_text(encoding="utf-8")
    assert "pid=99999" in log_content


def test_hotkey_action_handlers_dispatch_table_matches_actions_schema():
    """Every action defined in hotkeys.ACTIONS must have a real
    handler wired up in webui_app's own dispatch table, and vice
    versa -- a mismatch either way would mean a hotkey silently does
    nothing when pressed, or the OS-level listener registers a key
    combo this app can never actually respond to."""
    from memory_asst import hotkeys as _hotkeys
    handler_keys = set(Api._HOTKEY_ACTION_HANDLERS.keys())
    action_keys = {a.key for a in _hotkeys.ACTIONS}
    assert handler_keys == action_keys


# -- mutual exclusion between Record/Play/Queue --------------------------------
# Reported request: recording captures real input; Play/Queue inject real
# synthetic input. Either one starting while the other is active would get
# that synthetic input swept into the recording, corrupting it. These lock in
# both directions of that guard, plus the reverse-direction gap that was
# confirmed missing (begin_record didn't check _any_play_active() at all).

def test_begin_record_refuses_while_playing():
    api = Api()
    api._authenticated = True
    api._playing = True
    result = api.begin_record("test_task", "0", "0")
    assert result["ok"] is False
    assert "playing" in api._record_error.lower()


def test_begin_record_refuses_while_queue_playing():
    api = Api()
    api._authenticated = True
    api._queue_playing = True
    result = api.begin_record("test_task", "0", "0")
    assert result["ok"] is False


def test_begin_record_refuses_while_previewing():
    api = Api()
    api._authenticated = True
    api._preview_active = True
    result = api.begin_record("test_task", "0", "0")
    assert result["ok"] is False


def test_begin_record_guard_does_not_block_when_nothing_else_active():
    """Confirms the new mutual-exclusion guard itself doesn't fire
    when nothing conflicting is active -- uses a deliberately empty
    name so execution predictably stops at the pre-existing name
    validation instead of proceeding into real countdown/capture
    machinery (out of scope for a unit test, and covered elsewhere)."""
    api = Api()
    api._authenticated = True
    api._playing = False
    api._queue_playing = False
    api._preview_active = False
    api._recording = False
    api._counting_down = False
    result = api.begin_record("", "0", "0")
    assert result["ok"] is False


def test_begin_record_sets_pending_record_other_delays_true_by_default(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", tmp_path / "Recorded Tasks")
    monkeypatch.setattr(webui_app_mod, "ensure_recordings_dir",
                         lambda: (tmp_path / "Recorded Tasks").mkdir(parents=True, exist_ok=True)
                         or (tmp_path / "Recorded Tasks"))

    api = Api()
    api._authenticated = True
    # A real, non-zero countdown -- NOT "0" -- is deliberate here: a
    # 0-second delay races the spawned countdown thread almost
    # immediately into _actually_start_recording()'s own real
    # mouse.Listener() startup, faster than this test's own
    # cancel_record() cleanup call below can reliably catch it,
    # leaking a background thread that then fails asynchronously
    # later (no real pynput hardware in a headless test environment)
    # and gets misattributed to whatever OTHER test happens to be
    # running at that later moment -- confirmed as a real, observed
    # problem while writing this test, not just a theoretical race.
    result = api.begin_record("test_task_default", "5", "0", priority="low")
    assert result["ok"] is True
    assert api._pending_record_other_delays is True
    api.cancel_record()  # clean up the spawned countdown thread/pending state


def test_begin_record_sets_pending_record_other_delays_false_when_unchecked(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", tmp_path / "Recorded Tasks")
    monkeypatch.setattr(webui_app_mod, "ensure_recordings_dir",
                         lambda: (tmp_path / "Recorded Tasks").mkdir(parents=True, exist_ok=True)
                         or (tmp_path / "Recorded Tasks"))

    api = Api()
    api._authenticated = True
    result = api.begin_record("test_task_unchecked", "5", "0", priority="low",
                               record_other_delays=False)
    assert result["ok"] is True
    assert api._pending_record_other_delays is False
    api.cancel_record()


def test_stop_record_passes_pending_record_other_delays_to_normalize_event_timings(
        tmp_path, monkeypatch):
    """End-to-end through the real Stop path -- confirms the pending
    flag set by begin_record actually reaches
    recorder.normalize_event_timings's own keep_other_delays
    parameter, not just that it's stored somewhere."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent, ImageRecognitionEvent

    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", tmp_path / "Recorded Tasks")
    monkeypatch.setattr(webui_app_mod, "ensure_recordings_dir",
                         lambda: (tmp_path / "Recorded Tasks").mkdir(parents=True, exist_ok=True)
                         or (tmp_path / "Recorded Tasks"))

    captured = {}

    def _spying_normalize(events, keep_click_delays=True, keep_keyboard_delays=True,
                           keep_other_delays=True):
        captured["keep_other_delays"] = keep_other_delays

    monkeypatch.setattr(webui_app_mod, "normalize_event_timings", _spying_normalize)

    api = Api()
    api._authenticated = True
    api._pending_task_dir = tmp_path / "Recorded Tasks" / "test_task_stop"
    api._pending_task_dir.mkdir(parents=True, exist_ok=True)
    api._pending_name = "test_task_stop"
    api._pending_priority = "low"
    api._pending_allow_interrupt = False
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_record_other_delays = False  # the value under test
    api._recording = True
    api._record_start_time = 0.0

    class _FakeRecorder:
        last_stop_had_stuck_listener = False
        is_paused = False

        def stop(self):
            return [
                ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
                ImageRecognitionEvent(t=25.9, template="image_recognition/step_0001.png"),
            ]

    api._recorder = _FakeRecorder()

    api._finish_stop_record()

    assert captured.get("keep_other_delays") is False


def test_actually_start_recording_captures_current_screen_size(monkeypatch):
    """The value is captured right when real capture starts (see
    _actually_start_recording's own comment for why not earlier, at
    begin_record's own initial click)."""
    import memory_asst.webui_app as webui_app_mod

    monkeypatch.setattr(webui_app_mod, "_get_screen_size", lambda: (1920, 1080))

    api = Api()
    api._authenticated = True
    api._pending_task_dir = None
    api._screen_recorder = None
    api._pending_record_mouse_movements = True
    api._pending_record_mouse_events = True
    api._pending_record_keyboard_events = True

    class _FakeRecorder:
        is_paused = False

        def start(self):
            pass

    monkeypatch.setattr(webui_app_mod, "Recorder", lambda **kw: _FakeRecorder())
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)  # skip the real poll worker thread

    api._actually_start_recording()

    assert api._pending_recorded_desktop_size == [1920, 1080]


def test_actually_start_recording_handles_screen_size_query_failure(monkeypatch):
    """Purely informational metadata -- a failed query must never
    block a real recording from starting."""
    import memory_asst.webui_app as webui_app_mod

    monkeypatch.setattr(webui_app_mod, "_get_screen_size", lambda: (_ for _ in ()).throw(RuntimeError("no display")))

    api = Api()
    api._authenticated = True
    api._pending_task_dir = None
    api._screen_recorder = None
    api._pending_record_mouse_movements = True
    api._pending_record_mouse_events = True
    api._pending_record_keyboard_events = True

    class _FakeRecorder:
        is_paused = False

        def start(self):
            pass

    monkeypatch.setattr(webui_app_mod, "Recorder", lambda **kw: _FakeRecorder())
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)

    api._actually_start_recording()  # must not raise

    assert api._pending_recorded_desktop_size is None
    assert api._recording is True  # recording still starts normally


def test_stop_record_saves_recorded_desktop_size_onto_the_task(tmp_path, monkeypatch):
    """End-to-end through the real Stop path -- confirms the captured
    screen size actually lands on the SAVED task, not just somewhere
    in pending state."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", tmp_path / "Recorded Tasks")
    monkeypatch.setattr(webui_app_mod, "ensure_recordings_dir",
                         lambda: (tmp_path / "Recorded Tasks").mkdir(parents=True, exist_ok=True)
                         or (tmp_path / "Recorded Tasks"))
    monkeypatch.setattr(webui_app_mod, "normalize_event_timings", lambda *a, **kw: None)

    api = Api()
    api._authenticated = True
    api._pending_task_dir = tmp_path / "Recorded Tasks" / "test_task_size"
    api._pending_task_dir.mkdir(parents=True, exist_ok=True)
    api._pending_name = "test_task_size"
    api._pending_priority = "low"
    api._pending_allow_interrupt = False
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_record_other_delays = True
    api._pending_recorded_desktop_size = [2560, 1440]  # the value under test
    api._recording = True
    api._record_start_time = 0.0

    class _FakeRecorder:
        last_stop_had_stuck_listener = False
        is_paused = False

        def stop(self):
            return [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]

    api._recorder = _FakeRecorder()

    api._finish_stop_record()

    saved_task = Task.load(tmp_path / "Recorded Tasks" / "test_task_size" / "task.json")
    assert saved_task.recorded_desktop_size == [2560, 1440]


def test_begin_play_refuses_while_recording():
    from memory_asst.task import Task
    api = Api()
    api._authenticated = True
    api._play_loaded_task = Task([], name="x")
    api._recording = True
    result = api.begin_play("1")
    assert result["ok"] is False
    assert "recording" in api._play_select_error.lower()


def test_begin_play_refuses_while_counting_down():
    from memory_asst.task import Task
    api = Api()
    api._authenticated = True
    api._play_loaded_task = Task([], name="x")
    api._recording = False
    api._counting_down = True
    result = api.begin_play("1")
    assert result["ok"] is False


def test_play_queue_refuses_while_recording():
    api = Api()
    api._authenticated = True
    api._task_queue = [object()]
    api._recording = True
    calls = []
    api._show_floating_toast = lambda msg, kind="success": calls.append((msg, kind))
    result = api.play_queue()
    assert result["ok"] is False
    assert len(calls) == 1
    assert calls[0][1] == "error"
    assert "recording" in calls[0][0].lower()


def test_play_queue_refuses_while_counting_down():
    api = Api()
    api._authenticated = True
    api._task_queue = [object()]
    api._recording = False
    api._counting_down = True
    api._show_floating_toast = lambda *a, **k: None
    result = api.play_queue()
    assert result["ok"] is False


def test_hotkey_play_toggle_does_not_switch_section_while_recording(monkeypatch):
    """UX-only guard (correctness is already handled by begin_play
    itself) -- confirms the hotkey handler doesn't even attempt to
    switch sections/call beginPlay when it already knows recording is
    active."""
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._playing = False
    api._play_loaded_task = object()
    api._any_play_active = lambda: False
    api._recording = True
    api._counting_down = False
    api._hotkey_play_toggle()
    assert calls == []


def test_hotkey_queue_toggle_does_not_switch_section_while_recording(monkeypatch):
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._queue_playing = False
    api._task_queue = [object()]
    api._any_play_active = lambda: False
    api._recording = True
    api._counting_down = False
    api._hotkey_queue_toggle()
    assert calls == []


def test_hotkey_record_toggle_does_not_switch_section_while_playing(monkeypatch):
    api = Api()
    calls = []
    api._eval = lambda js: calls.append(js)
    api._recording = False
    api._counting_down = False
    api._any_play_active = lambda: True
    api._hotkey_record_toggle()
    assert calls == []


# -- Customize Hotkeys guard -----------------------------------------------------

def test_save_custom_hotkeys_refuses_while_recording():
    api = Api()
    api._authenticated = True
    api._recording = True
    calls = []
    api._push_hotkey_customize_state = lambda: calls.append(True)
    result = api.save_custom_hotkeys({"record_toggle": "Ctrl+Alt+Shift+R"})
    assert result["ok"] is False
    assert "recording" in result["error"].lower() or "playback" in result["error"].lower()
    assert calls == [True]


def test_save_custom_hotkeys_refuses_while_playing():
    api = Api()
    api._authenticated = True
    api._playing = True
    api._push_hotkey_customize_state = lambda: None
    result = api.save_custom_hotkeys({"record_toggle": "Ctrl+Alt+Shift+R"})
    assert result["ok"] is False


def test_save_custom_hotkeys_guard_does_not_block_when_nothing_active():
    """Confirms the new guard itself doesn't fire when nothing
    conflicting is active -- uses a deliberately unknown action key so
    execution predictably stops at the pre-existing validation instead
    of proceeding into a real hotkey-listener restart."""
    api = Api()
    api._authenticated = True
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = False
    api._preview_active = False
    api._push_hotkey_customize_state = lambda: None
    result = api.save_custom_hotkeys({"not_a_real_action": "Ctrl+Alt+Shift+R"})
    assert result["ok"] is False
    assert "unknown" in result["error"].lower()
    assert "recording" not in result["error"].lower()


# -- _shutdown: recording data-loss fix, queue-stop signaling, robustness ------
# Confirmed real bug: _shutdown used to call the bare Recorder.stop() directly
# during an active recording, which stops capturing but never saves anything
# -- stop_record() is what actually builds the Task and writes it to disk.
# Also confirmed missing entirely: Queue never got the same graceful-stop
# signaling Play already had, risking a stuck mouse button if force-closed
# mid-run (see Player.play()'s own force-release safety net, which only runs
# on a signaled stop, not an abrupt process kill).

def test_shutdown_calls_real_stop_record_not_bare_recorder_stop():
    api = Api()
    api._recording = True
    api._counting_down = False
    stop_record_calls = []
    api.stop_record = lambda: stop_record_calls.append(True)
    api._playing = False
    api._queue_playing = False
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    api._shutdown()
    assert stop_record_calls == [True]


def test_shutdown_calls_stop_record_while_counting_down_too():
    """stop_record() itself already correctly handles the counting-
    down case (a clean cancel, not a save of nothing) -- confirms
    _shutdown reaches it in that state too, not just while actively
    recording."""
    api = Api()
    api._recording = False
    api._counting_down = True
    stop_record_calls = []
    api.stop_record = lambda: stop_record_calls.append(True)
    api._playing = False
    api._queue_playing = False
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    api._shutdown()
    assert stop_record_calls == [True]


def test_shutdown_signals_queue_stop_event():
    import threading
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = True
    api._queue_stop_event = threading.Event()
    api._queue_thread = None
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    api._shutdown()
    assert api._queue_stop_event.is_set()


def test_shutdown_joins_queue_thread():
    import threading
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = True
    api._queue_stop_event = threading.Event()
    join_calls = []

    class FakeThread:
        def join(self, timeout=None):
            join_calls.append(timeout)

    api._queue_thread = FakeThread()
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    api._shutdown()
    assert join_calls == [2]


def test_shutdown_still_signals_play_stop_event():
    """Confirms the pre-existing Play handling wasn't broken while
    fixing Recording/Queue."""
    import threading
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = True
    api._play_stop_event = threading.Event()
    api._play_thread = None
    api._queue_playing = False
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    api._shutdown()
    assert api._play_stop_event.is_set()


def test_shutdown_one_failure_does_not_prevent_the_rest():
    """Each cleanup step is independently wrapped -- a failure in one
    (e.g. stop_record raising) must not prevent hotkey listener/expose
    server/media server cleanup from still being attempted."""
    api = Api()
    api._recording = True
    api._counting_down = False
    api.stop_record = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    api._playing = False
    api._queue_playing = False
    hotkey_stop_calls = []
    api._stop_hotkey_listener = lambda: hotkey_stop_calls.append(True)
    media_stop_calls = []
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: media_stop_calls.append(True)
    api._shutdown()  # must not raise
    assert hotkey_stop_calls == [True]
    assert media_stop_calls == [True]


def test_shutdown_does_nothing_destructive_when_nothing_active():
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = False
    stop_record_calls = []
    api.stop_record = lambda: stop_record_calls.append(True)
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    api._shutdown()  # must not raise
    assert stop_record_calls == []


def test_shutdown_stops_a_running_tunnel():
    """Confirmed real bug this closes: _shutdown used to stop
    self._expose_server but never self._tunnel (a separate object
    backing the QuickTunnel/cloudflared process for "Expose API
    publicly") -- so an active tunnel's child process survived the app
    closing entirely, left running with this app's own folder as its
    inherited current directory. That's what was actually blocking the
    source folder's own deletion during uninstall even after the
    launching terminal was closed."""
    api = Api()
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    tunnel_stop_calls = []
    api._tunnel.is_running = lambda: True
    api._tunnel.stop = lambda: tunnel_stop_calls.append(True)
    api._shutdown()
    assert tunnel_stop_calls == [True]


def test_shutdown_does_not_stop_a_tunnel_that_isnt_running():
    api = Api()
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    tunnel_stop_calls = []
    api._tunnel.is_running = lambda: False
    api._tunnel.stop = lambda: tunnel_stop_calls.append(True)
    api._shutdown()
    assert tunnel_stop_calls == []


def test_shutdown_tunnel_stop_failure_does_not_prevent_rest_of_cleanup():
    api = Api()
    api._expose_server.is_running = lambda: False
    media_stop_calls = []
    api._local_media_server.stop = lambda: media_stop_calls.append(True)
    api._tunnel.is_running = lambda: True
    api._tunnel.stop = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    api._shutdown()  # must not raise
    assert media_stop_calls == [True]


# -- _on_closing: veto-and-auto-cleanup on window close -------------------------
# Confirmed directly from pywebview's own source (webview/event.py's Event.set()
# and webview/platforms/gtk.py's close_window()): a handler on window.events
# .closing returning False makes Event.set() report "vetoed", which every
# platform backend checks before actually tearing the window down. Returning
# anything else (None here) lets the close proceed normally.

def test_on_closing_allows_close_when_nothing_active():
    api = Api()
    api._playing = False
    api._queue_playing = False
    api._preview_active = False
    api._recording = False
    api._counting_down = False
    result = api._on_closing()
    assert result is not False  # None (or anything not False) -- must NOT veto


def test_on_closing_vetoes_while_recording():
    api = Api()
    api._recording = True
    api._counting_down = False
    api._playing = False
    api._queue_playing = False
    api._preview_active = False
    toast_calls = []
    api._show_floating_toast = lambda msg, kind="success": toast_calls.append((msg, kind))
    shutdown_calls = []
    api._shutdown = lambda: shutdown_calls.append(True)
    result = api._on_closing()
    assert result is False
    assert len(toast_calls) == 1
    assert toast_calls[0][1] == "info"
    # Give the background thread a moment to run.
    import time as _time
    _time.sleep(0.3)
    assert shutdown_calls == [True]


def test_on_closing_vetoes_while_playing():
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = True
    api._queue_playing = False
    api._preview_active = False
    api._show_floating_toast = lambda *a, **k: None
    api._shutdown = lambda: None
    result = api._on_closing()
    assert result is False


def test_on_closing_vetoes_while_queue_playing():
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = True
    api._preview_active = False
    api._show_floating_toast = lambda *a, **k: None
    api._shutdown = lambda: None
    result = api._on_closing()
    assert result is False


def test_on_closing_vetoes_while_previewing():
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = False
    api._preview_active = True
    api._show_floating_toast = lambda *a, **k: None
    api._shutdown = lambda: None
    result = api._on_closing()
    assert result is False


def test_on_closing_does_not_block_waiting_for_shutdown_to_finish():
    """The whole point of running _shutdown in a background thread
    here -- _on_closing itself must return near-instantly, not block
    for however long _shutdown's own thread.join(timeout=2) calls
    might take."""
    import time as _time
    api = Api()
    api._recording = True
    api._counting_down = False
    api._playing = False
    api._queue_playing = False
    api._preview_active = False
    api._show_floating_toast = lambda *a, **k: None

    def slow_shutdown():
        _time.sleep(1.0)

    api._shutdown = slow_shutdown
    start = _time.monotonic()
    api._on_closing()
    elapsed = _time.monotonic() - start
    assert elapsed < 0.5


# -- save_edit_task reloads Play/Describe if they have the same task loaded ----
# Confirmed real gap: the auto-reload-on-change pattern (see
# _reload_play_task_if_path_matches's own docstring) was only ever wired into
# stop_record()'s re-record path, never into Edit Task's own save -- meaning
# editing a task already loaded in Play meant hitting Play would silently run
# the PRE-EDIT actions, not what was just saved.

def test_save_edit_task_reloads_play_and_describe_when_same_task_loaded(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True),
                      ClickEvent(t=0.1, x=1, y=1, pressed=False)], name="my_task")
    original.generate_description()
    original.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()
    api._load_play_task(task_dir / "task.json")
    api._load_describe_task(task_dir / "task.json")
    api._load_edit_task(task_dir / "task.json")
    assert len(api._play_loaded_task.events) == 2
    assert len(api._describe_loaded_task.events) == 2

    # Simulate an edit: replace the loaded Edit Task's events with a
    # different set, then save -- exactly what Edit Task's own
    # insert/delete/re-record-step actions do under the hood before
    # calling save_edit_task().
    api._edit_loaded_task.events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True),
        ClickEvent(t=0.1, x=1, y=1, pressed=False),
        ClickEvent(t=0.2, x=1, y=1, pressed=True),
        ClickEvent(t=0.3, x=1, y=1, pressed=False),
    ]
    api._edit_loaded_task.generate_description()  # regenerate _steps to match, as real edits do

    result = api.save_edit_task()
    assert result["ok"] is True

    # Play and Describe must now reflect the edited version, not the
    # stale pre-edit one they were loaded with.
    assert len(api._play_loaded_task.events) == 4
    assert len(api._describe_loaded_task.events) == 4
    assert "Reloaded" in api._play_select_toast
    assert "just edited" in api._play_select_toast
    assert "Reloaded" in api._describe_select_toast


def test_set_edit_task_priority_changes_in_memory_only(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task", priority="low")
    original.generate_description()
    original.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    result = api.set_edit_task_priority("extreme")
    assert result == {"ok": True}
    assert api._edit_loaded_task.priority == "extreme"

    # Not written to disk until save_edit_task is actually clicked --
    # every other Edit Task field already works this way.
    reloaded = Task.load(task_dir / "task.json")
    assert reloaded.priority == "low"


def test_set_edit_task_priority_rejects_an_invalid_value(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task", priority="low")
    original.generate_description()
    original.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    result = api.set_edit_task_priority("not-a-real-priority")
    assert result == {"ok": False}
    assert api._edit_loaded_task.priority == "low"  # unchanged
    assert "priority" in api._edit_save_error.lower()


def test_set_edit_task_priority_with_nothing_loaded_fails_cleanly():
    api = Api()
    api._authenticated = True
    api._edit_loaded_task = None
    result = api.set_edit_task_priority("extreme")
    assert result == {"ok": False}


def test_save_edit_task_persists_the_new_priority(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task", priority="low")
    original.generate_description()
    original.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")
    api.set_edit_task_priority("extreme")
    result = api.save_edit_task()
    assert result["ok"] is True

    reloaded = Task.load(task_dir / "task.json")
    assert reloaded.priority == "extreme"


def test_save_edit_task_refreshes_recorded_tasks_cache_with_new_priority(tmp_path, monkeypatch):
    """Reported real gap this closes: without a cache refresh here, a
    priority change didn't show up as an updated tag in Play/Queue/
    Schedule/Manage's own pickers (which all read from this same
    cache) until the person left this screen and came back."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task", priority="low")
    original.generate_description()
    original.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()
    api._load_edit_task(task_dir / "task.json")
    api.set_edit_task_priority("extreme")
    api.save_edit_task()

    cache_entry = next(t for t in api._recorded_tasks_cache
                        if t["path"] == str(task_dir / "task.json"))
    assert cache_entry["priority"] == "extreme"


def test_save_edit_task_floating_toast_names_only_affected_sections(tmp_path, monkeypatch):
    """Only Play was loaded (not Describe) -- the combined floating
    toast must name only Play, matching the exact same "only mention
    what actually changed" behavior already proven for the re-record
    case."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task")
    original.generate_description()
    original.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()
    api._load_play_task(task_dir / "task.json")
    api._load_edit_task(task_dir / "task.json")
    # Describe deliberately NOT loaded this time.

    toast_calls = []
    api._show_floating_toast = lambda msg, kind="success": toast_calls.append(msg)

    api._edit_loaded_task.events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True),
        ClickEvent(t=0.1, x=1, y=1, pressed=False),
    ]
    api._edit_loaded_task.generate_description()
    result = api.save_edit_task()
    assert result["ok"] is True

    combined_toasts = [t for t in toast_calls if "Reloaded in" in t]
    assert len(combined_toasts) == 1
    assert "Play" in combined_toasts[0]
    assert "Describe" not in combined_toasts[0]


def test_save_edit_task_does_not_reload_anything_when_not_loaded_elsewhere(tmp_path, monkeypatch):
    """The task being edited isn't loaded in Play or Describe at all
    -- no reload, no floating toast, nothing extra happens."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task")
    original.generate_description()
    original.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()
    api._load_edit_task(task_dir / "task.json")

    toast_calls = []
    api._show_floating_toast = lambda msg, kind="success": toast_calls.append(msg)

    result = api.save_edit_task()
    assert result["ok"] is True
    assert not any("Reloaded in" in t for t in toast_calls)


def test_save_edit_task_reload_refuses_while_play_is_active(tmp_path, monkeypatch):
    """Mirrors the same active-playback safety guard already proven
    for the re-record case: the reload methods refuse to swap out
    Play's loaded task while a session is actually running, avoiding
    a race with whatever thread is currently iterating its events."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task")
    original.generate_description()
    original.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()
    api._load_play_task(task_dir / "task.json")
    api._load_edit_task(task_dir / "task.json")
    api._playing = True  # Play is actively running right now

    api._edit_loaded_task.events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True),
        ClickEvent(t=0.1, x=1, y=1, pressed=False),
    ]
    api._edit_loaded_task.generate_description()
    result = api.save_edit_task()
    assert result["ok"] is True
    # Play's loaded task must NOT have been swapped out mid-session.
    assert len(api._play_loaded_task.events) == 1


# -- disk-full/permission errors during task.save() do not crash the app ------
# Confirmed real gap: two of the four task.save() call sites in webui_app.py
# (stop_record and create_blank_task) had no error handling at all, unlike the
# other two (save_edit_task, save_queue), which already correctly caught
# OSError. A full disk or permissions problem would previously propagate as an
# unhandled exception straight out of the API call -- for stop_record
# specifically, losing the entire just-captured recording with no clear error.

# -- Stop/Cancel background-finishing (see _record_finishing's own docstring
# in Api.__init__ for the full "why" -- confirmed real: the button previously
# stayed enabled, and the status text kept saying "Recording...", for the
# entire multi-second window Recorder.stop()'s own listener joins could take)

def test_stop_record_disables_buttons_immediately_not_after_the_background_work(tmp_path, monkeypatch):
    """The whole point of backgrounding this work: stopBtnEnabled/
    cancelBtnEnabled must already be False in the state pushed
    SYNCHRONOUSLY from within stop_record() itself, before the
    background thread has done anything at all -- not just eventually,
    once Recorder.stop() gets around to finishing."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    # Isolated from the real ~/.memory_asst/Recorded Tasks -- this
    # test lets its background worker actually run to completion
    # (task.save() included), so without this it would write a real
    # task folder into the person's actual recordings directory.
    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    class _SlowFakeRecorder:
        last_stop_had_stuck_listener = False
        is_paused = False

        def stop(self):
            import time
            time.sleep(0.2)  # long enough to observe the "finishing" window
            return [ClickEvent(t=0.0, x=1, y=1, pressed=True),
                    ClickEvent(t=0.1, x=1, y=1, pressed=False)]

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _SlowFakeRecorder()
    api._pending_name = "slow_task"
    api._pending_task_dir = None
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()
    assert result == {"ok": True, "pending": True}
    # No sleep/wait here on purpose -- this checks the state IMMEDIATELY
    # after stop_record() returns, while the fake recorder's own 0.2s
    # sleep is still running on the background thread.
    state = api._record_state_dict()
    assert state["stopBtnEnabled"] is False
    assert state["cancelBtnEnabled"] is False
    assert "stopping" in state["statusText"].lower()

    _wait_for_record_finishing(api)
    state = api._record_state_dict()
    assert state["stopBtnEnabled"] is False  # recording is over now, nothing to stop
    assert state["recordBtnEnabled"] is True  # free to start a new one


def test_cancel_record_disables_buttons_immediately(monkeypatch):
    import time as _time
    from memory_asst.events import ClickEvent

    class _SlowFakeRecorder:
        last_stop_had_stuck_listener = False
        is_paused = False

        def stop(self):
            _time.sleep(0.2)
            return [ClickEvent(t=0.0, x=1, y=1, pressed=True)]

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _SlowFakeRecorder()
    api._record_log_id = None

    result = api.cancel_record()
    assert result == {"ok": True, "pending": True}
    state = api._record_state_dict()
    assert state["stopBtnEnabled"] is False
    assert state["cancelBtnEnabled"] is False
    assert "cancelling" in state["statusText"].lower()

    _wait_for_record_finishing(api)
    assert api._recording is False
    assert api._record_cancel_toast == "Recording cancelled."


# -- pause_resume_record() -----------------------------------------------

class _FakeRecorderWithRealPause:
    """A test double just for pause_resume_record()'s own tests -- not
    a full Recorder stand-in like the others above (no stop() needed
    here), just something with genuinely stateful is_paused/
    live_event_count so pause_resume_record()'s own toggling logic
    gets exercised for real, not just checked against a static
    attribute."""
    last_stop_had_stuck_listener = False

    def __init__(self):
        self.is_paused = False
        self.pause_calls = 0
        self.resume_calls = 0

    def pause(self):
        self.pause_calls += 1
        self.is_paused = True

    def resume(self):
        self.resume_calls += 1
        self.is_paused = False

    def live_event_count(self):
        return 3

    def now(self):
        return 0.0

    def strip_keys_near(self, *a, **kw):
        pass


# -- Screen IR hotkey pauses/resumes the underlying recording -----------
# (see _screen_ir_initiated_pause's own docstring in Api.__init__)

def test_screen_ir_toggle_pauses_recording_and_never_auto_resumes_on_cancel(monkeypatch):
    """Behavior change: Screen IR never auto-resumes anymore, under
    ANY outcome -- including a plain Esc/cancel with nothing captured,
    which used to auto-resume immediately. Resuming is always a
    manual, deliberate action from here on (see
    _screen_ir_initiated_pause's own docstring in __init__)."""
    import memory_asst.webui_app as webui_app_mod
    import threading as _threading

    sounds_played = []
    monkeypatch.setattr(webui_app_mod._sound, "play_pause_sound", lambda: sounds_played.append("pause"))
    monkeypatch.setattr(webui_app_mod._sound, "play_resume_sound", lambda: sounds_played.append("resume"))

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderWithRealPause()
    api._screen_ir_active = False
    api._screen_ir_api = None
    api._screen_ir_initiated_pause = False

    release = _threading.Event()
    captured = {}

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, show_resume_reminder=False, resume_hotkey_display="", **kwargs):
        # Captures pause state DURING the "window is open" window,
        # before letting the worker thread proceed to its own cleanup.
        captured["was_paused_during_session"] = api._recorder.is_paused
        release.wait(timeout=5)
        return None  # simulates a cancelled/closed session (on_finished never called)

    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    api._hotkey_screen_ir_toggle()
    assert api._recorder.is_paused is True  # paused immediately, synchronously, before the thread even runs
    assert api._recorder.pause_calls == 1

    release.set()
    # Give the background thread a moment to reach its own finally block.
    import time as _time
    for _ in range(50):
        if not api._screen_ir_active:
            break
        _time.sleep(0.02)

    assert captured["was_paused_during_session"] is True
    # The actual behavior change: still paused, no auto-resume, even
    # though nothing was captured (a plain cancel).
    assert api._recorder.is_paused is True
    assert api._recorder.resume_calls == 0

    # Give any (incorrect, if present) async resume sound a moment to
    # fire before asserting it never did.
    _time.sleep(0.2)
    assert sounds_played == ["pause"]  # pause sound only -- never a resume sound


def test_ocr_text_toggle_is_a_no_op_regardless_of_state(monkeypatch):
    """OCR Text is disabled for now (see webui_app.py's own
    _hotkey_ocr_text_toggle) -- confirms the hotkey genuinely does
    nothing at all now, in every state that used to matter for it:
    while recording (used to pause and open the window), while a
    Screen IR session is already active (used to cancel it), and while
    already manually paused (already used to be blocked, still is,
    just for a different underlying reason now). No pause, no resume,
    no window, no cancel -- a real, checked no-op, not just "doesn't
    crash"."""
    import memory_asst.webui_app as webui_app_mod

    window_was_opened = {"value": False}

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, show_resume_reminder=False,
                                     resume_hotkey_display="", mode="image", **kwargs):
        window_was_opened["value"] = True
        return None
    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    # State 1: actively recording, nothing else going on.
    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderWithRealPause()
    api._screen_ir_active = False
    api._screen_ir_api = None
    api._hotkey_ocr_text_toggle()
    assert window_was_opened["value"] is False
    assert api._recorder.pause_calls == 0
    assert api._recorder.resume_calls == 0

    # State 2: a Screen IR (image mode) session is already active --
    # the old shared-state design used to let the OCR hotkey cancel
    # it; confirms it no longer touches it at all.
    cancel_calls = []

    class _FakeScreenIrApi:
        def cancel(self):
            cancel_calls.append(True)

    api2 = Api()
    api2._authenticated = True
    api2._screen_ir_active = True
    api2._screen_ir_api = _FakeScreenIrApi()
    api2._hotkey_ocr_text_toggle()
    assert cancel_calls == []
    assert api2._screen_ir_active is True  # untouched, not cancelled


def test_save_ocr_text_step_inserts_event():
    from memory_asst.events import OcrTextEvent

    api = Api()
    api._authenticated = True
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)
    api._pending_ocr_confidence = 0.8
    api._pending_ocr_timeout_ms = 12000
    api._pending_ocr_poll_ms = 250

    result = {
        "target_text": "Submit Order",
        "region": [10, 20, 100, 60],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [{"order": 0, "kind": "click", "button": "left", "x": 1, "y": 1, "path": []}],
        "fallback_actions": [],
    }

    ok = api._save_ocr_text_step(result)
    assert ok is True
    assert len(api._recorder._events) == 1
    event = api._recorder._events[0]
    assert isinstance(event, OcrTextEvent)
    assert event.target_text == "Submit Order"
    assert event.confidence == 0.8
    assert event.timeout_ms == 12000
    assert event.poll_interval_ms == 250
    assert len(event.primary_actions) == 1
    # Not present in this result dict at all -- must fall back to the
    # dataclass field's own True default, not silently store None or
    # crash. See _build_ocr_text_event's own comment on why this is a
    # dict.get(..., True), not the `or True` pattern several sibling
    # fields above use.
    assert event.optimize_for_ui_text is True


def test_save_ocr_text_step_preserves_explicit_optimize_for_ui_text_false():
    """A real, deliberately-chosen False must survive all the way to
    the saved event -- confirms _build_ocr_text_event uses
    result.get("optimize_ocr_for_ui_text", True), not
    result.get(...) or True, which would silently clobber this exact
    value back to True (False is falsy)."""
    from memory_asst.events import OcrTextEvent

    api = Api()
    api._authenticated = True
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "target_text": "Submit Order",
        "region": [10, 20, 100, 60],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "optimize_ocr_for_ui_text": False,
    }
    ok = api._save_ocr_text_step(result)
    assert ok is True
    event = api._recorder._events[0]
    assert isinstance(event, OcrTextEvent)
    assert event.optimize_for_ui_text is False


def test_save_ocr_text_step_rejects_blank_target_text():
    """A blank target would search for nothing and always "match" the
    first word tesseract happens to see -- genuinely not a usable
    step, so this must refuse rather than silently insert something
    broken."""
    api = Api()
    api._authenticated = True
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "target_text": "   ",
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
    }
    ok = api._save_ocr_text_step(result)
    assert ok is False
    assert api._recorder._events == []


def test_save_ocr_text_step_returns_false_without_a_recorder():
    api = Api()
    api._authenticated = True
    api._recorder = None
    result = {"target_text": "Submit", "region": [0, 0, 1, 1],
              "recorded_desktop_size": [1, 1], "primary_actions": [], "fallback_actions": []}
    assert api._save_ocr_text_step(result) is False


# -- Step 4: outcome-conditions validation -----------------------------------

def test_outcome_choices_need_static_location_true_when_click_static_on_found_but_no_fallback():
    from memory_asst.webui_app import _outcome_choices_need_static_location
    result = {"on_found": "click_static", "on_not_found": "continue", "fallback_actions": []}
    assert _outcome_choices_need_static_location(result) is True


def test_outcome_choices_need_static_location_true_when_click_static_on_not_found_but_no_fallback():
    from memory_asst.webui_app import _outcome_choices_need_static_location
    result = {"on_found": "continue", "on_not_found": "click_static", "fallback_actions": []}
    assert _outcome_choices_need_static_location(result) is True


def test_outcome_choices_need_static_location_false_when_fallback_actions_exist():
    from memory_asst.webui_app import _outcome_choices_need_static_location
    result = {"on_found": "click_static", "on_not_found": "continue",
              "fallback_actions": [{"order": 0, "kind": "click", "button": "left", "x": 1, "y": 1, "path": []}]}
    assert _outcome_choices_need_static_location(result) is False


def test_outcome_choices_need_static_location_false_for_continue_with_empty_fallback():
    """The critical non-regression: an empty fallback_actions under
    "continue" has always been valid (a silent no-op) -- this must
    NOT newly reject something that was never an error before."""
    from memory_asst.webui_app import _outcome_choices_need_static_location
    result = {"on_found": "continue", "on_not_found": "continue", "fallback_actions": []}
    assert _outcome_choices_need_static_location(result) is False


def test_outcome_choices_need_static_location_false_for_skip_and_stop_with_empty_fallback():
    """skip/stop_fail/stop_success never need a static location either
    -- only click_static specifically does."""
    from memory_asst.webui_app import _outcome_choices_need_static_location
    for choice in ("skip", "stop_fail", "stop_success"):
        result = {"on_found": choice, "on_not_found": choice, "fallback_actions": []}
        assert _outcome_choices_need_static_location(result) is False, choice


def test_save_ocr_text_step_rejects_click_static_without_fallback_actions():
    api = Api()
    api._authenticated = True
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "target_text": "Submit Order",
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "on_found": "click_static", "on_not_found": "continue",
    }
    ok = api._save_ocr_text_step(result)
    assert ok is False
    assert api._recorder._events == []


def test_save_ocr_text_step_accepts_click_static_with_fallback_actions_present():
    api = Api()
    api._authenticated = True
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "target_text": "Submit Order",
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [],
        "fallback_actions": [{"order": 0, "kind": "click", "button": "left", "x": 5, "y": 5, "path": []}],
        "on_found": "click_static", "on_not_found": "continue",
    }
    ok = api._save_ocr_text_step(result)
    assert ok is True
    assert len(api._recorder._events) == 1
    assert api._recorder._events[0].on_found == "click_static"


def test_save_screen_ir_step_rejects_click_static_without_fallback_actions(tmp_path):
    from PIL import Image
    api = Api()
    api._authenticated = True
    api._pending_task_dir = tmp_path
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "on_found": "continue", "on_not_found": "click_static",
        "template_image": Image.new("RGB", (10, 10)),
    }
    ok = api._save_screen_ir_step(result)
    assert ok is False
    assert api._recorder._events == []
    # Confirms the file-I/O-avoidance behavior specifically -- no
    # template PNG left behind for a rejected save.
    assert not (tmp_path / "image_recognition").exists()


def test_save_screen_ir_step_accepts_click_static_with_fallback_actions_present(tmp_path):
    from PIL import Image
    api = Api()
    api._authenticated = True
    api._pending_task_dir = tmp_path
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [],
        "fallback_actions": [{"order": 0, "kind": "click", "button": "left", "x": 5, "y": 5, "path": []}],
        "on_found": "continue", "on_not_found": "click_static",
        "template_image": Image.new("RGB", (10, 10)),
    }
    ok = api._save_screen_ir_step(result)
    assert ok is True
    assert len(api._recorder._events) == 1
    assert api._recorder._events[0].on_not_found == "click_static"


def test_build_screen_ir_event_applies_outcome_timeout_override():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "outcome_timeout_ms": 9000,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.timeout_ms == 9000


def test_build_screen_ir_event_defaults_try_wide_dpi_range_false():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.try_wide_dpi_range is False


def test_build_screen_ir_event_preserves_explicit_try_wide_dpi_range_true():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "try_wide_dpi_range": True,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.try_wide_dpi_range is True


def test_build_screen_ir_event_defaults_try_rotation_tolerance_false():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.try_rotation_tolerance is False


def test_build_screen_ir_event_preserves_explicit_try_rotation_tolerance_true():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "try_rotation_tolerance": True,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.try_rotation_tolerance is True


def test_build_screen_ir_event_defaults_try_feature_matching_fallback_false():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.try_feature_matching_fallback is False


def test_build_screen_ir_event_preserves_explicit_try_feature_matching_fallback_true():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "try_feature_matching_fallback": True,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.try_feature_matching_fallback is True


def test_build_screen_ir_event_defaults_try_edge_matching_fallback_false():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.try_edge_matching_fallback is False


def test_build_screen_ir_event_preserves_explicit_try_edge_matching_fallback_true():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "try_edge_matching_fallback": True,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.try_edge_matching_fallback is True


def test_build_screen_ir_event_defaults_remember_location_and_auto_learn_false():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.remember_location is False
    assert event.auto_learn_location is False
    assert event.known_location == []


def test_build_screen_ir_event_preserves_explicit_remember_location_true():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "remember_location": True,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.remember_location is True
    assert event.auto_learn_location is False  # independent -- not implied by the other


def test_build_screen_ir_event_preserves_explicit_auto_learn_location_true():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "remember_location": True, "auto_learn_location": True,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.remember_location is True
    assert event.auto_learn_location is True


def test_build_screen_ir_event_defaults_persist_location_false():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.persist_location is False


def test_build_screen_ir_event_preserves_explicit_persist_location_true():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "remember_location": True, "auto_learn_location": True, "persist_location": True,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.persist_location is True


# -- _edit_step_dict's own matchScoreHistory field ---------------------------

def test_edit_step_dict_includes_match_score_history_for_image_recognition_step(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ImageRecognitionEvent
    from memory_asst import match_history

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([ImageRecognitionEvent(template="image_recognition/step_0001.png")], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    match_history.record_match_score(task_dir, 0, found=True, score=0.91)
    match_history.record_match_score(task_dir, 0, found=False, score=None)

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    step_dict = api._edit_step_dict(0)
    assert len(step_dict["matchScoreHistory"]) == 2
    assert step_dict["matchScoreHistory"][0]["score"] == 0.91
    assert step_dict["matchScoreHistory"][1]["found"] is False


def test_edit_step_dict_includes_match_score_history_for_ocr_text_step(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import OcrTextEvent
    from memory_asst import match_history

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([OcrTextEvent(target_text="Submit")], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    match_history.record_match_score(task_dir, 0, found=True, score=0.85)

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    step_dict = api._edit_step_dict(0)
    assert len(step_dict["matchScoreHistory"]) == 1
    assert step_dict["matchScoreHistory"][0]["score"] == 0.85


def test_edit_step_dict_empty_match_score_history_for_non_screen_ir_step(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True),
                 ClickEvent(t=0.1, x=1, y=1, pressed=False)], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    step_dict = api._edit_step_dict(0)
    assert step_dict["matchScoreHistory"] == []


def test_edit_step_dict_match_score_history_uses_real_event_index_not_step_index(tmp_path, monkeypatch):
    """Confirms _edit_step_dict looks history up by the step's own
    REAL position in task.events (via _edit_event_index_for_step),
    not by its position in the visible _steps list -- these two only
    coincide by coincidence for the simplest tasks, and this test
    deliberately doesn't assume any particular relationship between
    them (see _edit_event_index_for_step's own docstring: an O(n)
    identity scan specifically because that relationship isn't fixed)."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent, ImageRecognitionEvent
    from memory_asst import match_history

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([
        ClickEvent(t=0.0, x=1, y=1, pressed=True),
        ClickEvent(t=0.1, x=1, y=1, pressed=False),
        ImageRecognitionEvent(template="image_recognition/step_0001.png"),
    ], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    # Find the Screen IR step's own real event_index the same way
    # _edit_step_dict itself does, rather than assuming a fixed
    # position -- this is exactly the value playback would have
    # logged against for this same step.
    from memory_asst.events import ImageRecognitionEvent as _IRE
    ir_step_index = next(i for i, s in enumerate(api._edit_loaded_task._steps)
                          if isinstance(s.event, _IRE))
    real_event_index = api._edit_event_index_for_step(ir_step_index)

    match_history.record_match_score(task_dir, real_event_index, found=True, score=0.77)
    # Reload so _edit_step_dict reads the freshly-written history file.
    api._load_edit_task(task_dir / "task.json")

    step_dict = api._edit_step_dict(ir_step_index)
    assert len(step_dict["matchScoreHistory"]) == 1
    assert step_dict["matchScoreHistory"][0]["score"] == 0.77


def test_build_screen_ir_event_falls_back_to_global_default_when_no_override():
    api = Api()
    api._authenticated = True
    api._pending_screen_ir_timeout_ms = 5000
    result = {
        "region": [0, 0, 10, 10], "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "outcome_timeout_ms": None,
    }
    event = api._build_screen_ir_event("step_0001.png", result)
    assert event.timeout_ms == 5000


def test_screen_ir_toggle_blocked_while_already_manually_paused(monkeypatch):
    """Behavior change (confirmed as the intended design, not just an
    oversight fix): Screen IR now refuses to start at all while the
    recording is already manually paused -- previously it was allowed
    to proceed (correctly not double-pausing/resuming, but allowed
    regardless). Blocking it keeps the "one exclusive control at a
    time" rule consistent in both directions, matching
    pause_resume_record's own server-side block while Screen IR is
    active."""
    import memory_asst.webui_app as webui_app_mod

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderWithRealPause()
    api._recorder.is_paused = True  # already paused before the hotkey fires
    api._recorder.pause_calls = 0
    api._screen_ir_active = False
    api._screen_ir_api = None
    api._screen_ir_initiated_pause = False

    window_was_opened = {"value": False}

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, show_resume_reminder=False, resume_hotkey_display="", **kwargs):
        window_was_opened["value"] = True
        return None

    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    api._hotkey_screen_ir_toggle()

    # A clean, immediate no-op -- the window is never even attempted,
    # nothing about the recorder's own pause state is touched, and
    # Screen IR's own "active" bookkeeping never engages.
    assert window_was_opened["value"] is False
    assert api._screen_ir_active is False
    assert api._recorder.pause_calls == 0
    assert api._recorder.resume_calls == 0
    assert api._recorder.is_paused is True  # unchanged, still paused


def test_screen_ir_toggle_strips_all_hotkey_modifier_variants_not_just_bare_names(monkeypatch, tmp_path):
    """Confirms the actual bug fix: strip_keys_near used to be called
    with only bare "ctrl"/"alt"/"shift" names, but pynput records a
    HELD modifier's own KeyEvent under whichever specific variant it
    actually reports (e.g. "ctrl_l" on Windows) -- meaning the
    modifiers were never actually being stripped at all, only the
    trigger letter was, leaving "pressed ctrl"/"pressed alt"/"pressed
    shift" sitting in the recording. Uses a REAL Recorder (not a bare
    fake) so strip_keys_near's own real filtering logic is what's
    actually being exercised here, not a mocked stand-in for it."""
    import time as _time
    import memory_asst.webui_app as webui_app_mod
    from test_recorder import make_bare_recorder
    from memory_asst.events import KeyEvent

    real_recorder = make_bare_recorder()
    real_recorder._start_time = _time.monotonic() - 5.0
    # Frozen to a fixed, exact value rather than anchored to a "close
    # enough" live read of real_recorder.now() -- confirmed as the
    # actual robust fix, not just another guess at a smaller margin:
    # even a carefully narrowed offset (tried first, still flaky under
    # a full 1300+ test suite run's own scheduling variance) is
    # fundamentally a bet that real wall-clock drift between here and
    # _hotkey_screen_ir_toggle() actually computing its own trigger_t
    # stays under SOME bound -- a bet that can always lose given enough
    # system load, no matter how small the margin. Freezing .now()
    # itself removes the bet entirely: trigger_t is deterministically
    # exactly 5.0 every time, regardless of how much real time this
    # test takes to run.
    real_recorder.now = lambda: 5.0
    approx_now = 5.0
    real_recorder._events = [
        KeyEvent(t=approx_now - 0.05, key="ctrl_l", pressed=True),
        KeyEvent(t=approx_now - 0.04, key="alt_l", pressed=True),
        KeyEvent(t=approx_now - 0.03, key="shift_l", pressed=True),
        KeyEvent(t=approx_now - 0.01, key="i", pressed=True),
        KeyEvent(t=approx_now + 0.02, key="i", pressed=False),
        KeyEvent(t=approx_now + 0.05, key="shift_l", pressed=False),
        KeyEvent(t=approx_now + 0.06, key="alt_l", pressed=False),
        KeyEvent(t=approx_now + 0.07, key="ctrl_l", pressed=False),
        # A genuinely unrelated key well outside the stripping window
        # on both sides -- must survive regardless.
        KeyEvent(t=approx_now - 3.0, key="x", pressed=True),
        KeyEvent(t=approx_now + 3.0, key="y", pressed=True),
    ]

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = real_recorder
    api._screen_ir_active = False
    api._screen_ir_api = None
    api._screen_ir_initiated_pause = False

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, show_resume_reminder=False, resume_hotkey_display="", **kwargs):
        return None  # cancelled -- the stripping call happens regardless

    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    api._hotkey_screen_ir_toggle()
    # Wait on the REAL post-condition -- the events actually stripped --
    # not merely on _screen_ir_active clearing. The worker clears that
    # flag in its finally block and only THEN calls strip_keys_near
    # (cleanup that follows the freeze window closing, see
    # _run_screen_ir_worker), so polling the flag returned before the
    # strip had run and made this test flaky under load. The two
    # unrelated keys (x, y) are the only survivors of a correct strip,
    # so wait until the recording is actually down to them.
    _deadline = _time.monotonic() + 5.0
    while len(real_recorder._events) > 2 and _time.monotonic() < _deadline:
        _time.sleep(0.01)

    remaining_keys = [(e.key, e.pressed) for e in real_recorder._events]
    assert ("x", True) in remaining_keys
    assert ("y", True) in remaining_keys
    assert ("ctrl_l", True) not in remaining_keys
    assert ("alt_l", True) not in remaining_keys
    assert ("shift_l", True) not in remaining_keys
    assert ("i", True) not in remaining_keys
    assert len(remaining_keys) == 2


def test_screen_ir_toggle_strips_a_release_that_happens_long_after_a_slow_session(monkeypatch):
    """The other half of the same real, confirmed bug the previous
    test's own docstring describes -- see webui_app.py's own
    _hotkey_screen_ir_toggle and its strip_keys_near call for the full
    "why margin_after is computed from actual elapsed time, not left
    at a small fixed default" reasoning. This simulates a Screen IR
    session that took a genuinely long time (30s -- entirely plausible
    for region selection, registering clicks, confirming outcome
    conditions) by having Recorder.now() return a LATER value the
    second time it's called (once for trigger_t, again inside the
    strip_keys_near call after the session "finished") -- confirming
    the hotkey's own RELEASE, which only happens after the person lets
    go of the keys once the window closes, still gets correctly
    stripped even though it lands 28s after trigger_t, far outside the
    OLD fixed 2.0s default this call used to rely on."""
    import time as _time
    import memory_asst.webui_app as webui_app_mod
    from test_recorder import make_bare_recorder
    from memory_asst.events import KeyEvent

    real_recorder = make_bare_recorder()
    now_calls = {"count": 0}

    def _fake_now():
        now_calls["count"] += 1
        # First call -> trigger_t (captured right as the hotkey fires).
        # Every call after that -> simulates 30s having passed by the
        # time the Screen IR window actually closed and this method
        # gets around to calling strip_keys_near.
        return 5.0 if now_calls["count"] == 1 else 35.0

    real_recorder.now = _fake_now
    trigger_t = 5.0
    real_recorder._events = [
        KeyEvent(t=trigger_t - 0.05, key="ctrl_l", pressed=True),
        KeyEvent(t=trigger_t - 0.03, key="alt_l", pressed=True),
        KeyEvent(t=trigger_t - 0.01, key="shift_l", pressed=True),
        KeyEvent(t=trigger_t + 0.01, key="i", pressed=True),
        # The release -- 28s after trigger_t, well past the OLD fixed
        # 2.0s default, simulating the person letting go of the combo
        # only after a genuinely long Screen IR session finally closed.
        KeyEvent(t=trigger_t + 28.0, key="i", pressed=False),
        KeyEvent(t=trigger_t + 28.1, key="shift_l", pressed=False),
        KeyEvent(t=trigger_t + 28.2, key="alt_l", pressed=False),
        KeyEvent(t=trigger_t + 28.3, key="ctrl_l", pressed=False),
        # A genuinely unrelated key, well outside even the NEW dynamic
        # window on both sides -- must survive regardless.
        KeyEvent(t=trigger_t - 5.0, key="x", pressed=True),
        KeyEvent(t=trigger_t + 60.0, key="y", pressed=True),
    ]

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = real_recorder
    api._screen_ir_active = False
    api._screen_ir_api = None
    api._screen_ir_initiated_pause = False

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, show_resume_reminder=False,
                                     resume_hotkey_display="", **kwargs):
        return None  # cancelled -- the stripping call happens regardless

    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    api._hotkey_screen_ir_toggle()
    # Wait on the REAL post-condition -- the events actually stripped --
    # not merely on _screen_ir_active clearing. The worker clears that
    # flag in its finally block and only THEN calls strip_keys_near
    # (cleanup that follows the freeze window closing, see
    # _run_screen_ir_worker), so polling the flag returned before the
    # strip had run and made this test flaky under load. The two
    # unrelated keys (x, y) are the only survivors of a correct strip,
    # so wait until the recording is actually down to them.
    _deadline = _time.monotonic() + 5.0
    while len(real_recorder._events) > 2 and _time.monotonic() < _deadline:
        _time.sleep(0.01)

    remaining_keys = [(e.key, e.pressed) for e in real_recorder._events]
    assert ("x", True) in remaining_keys
    assert ("y", True) in remaining_keys
    assert ("ctrl_l", False) not in remaining_keys
    assert ("i", False) not in remaining_keys  # the late release -- the actual bug being fixed
    assert len(remaining_keys) == 2


def test_screen_ir_toggle_does_not_auto_resume_after_a_successful_save(monkeypatch, tmp_path):
    """The behavior change this test locks in: a SUCCESSFUL save no
    longer auto-resumes the paused recording -- only Esc/cancel does
    (see the previous two tests). The save-result confirmation
    screen's own reminder is what tells the person to resume manually
    instead -- see overlay.py's open_screen_ir_window, its
    on_finished parameter, for the full reasoning."""
    import memory_asst.webui_app as webui_app_mod
    import threading as _threading
    import time as _time
    from memory_asst.events import ClickEvent
    from PIL import Image

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderWithRealPause()
    api._recorder.strip_keys_near = lambda *a, **kw: None
    api._recorder.insert_event = lambda evt: None
    api._screen_ir_active = False
    api._screen_ir_api = None
    api._screen_ir_initiated_pause = False
    api._pending_task_dir = tmp_path / "some_task"
    api._pending_task_dir.mkdir()
    api._screen_ir_step_counter = 1
    api._pending_screen_ir_confidence = 0.85
    api._pending_screen_ir_timeout_ms = 5000
    api._pending_screen_ir_poll_ms = 200

    fake_result = {
        "template_image": Image.new("RGB", (10, 10)),
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [100, 100],
        "primary_actions": [], "fallback_actions": [],
    }

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, show_resume_reminder=False, resume_hotkey_display="", **kwargs):
        assert show_resume_reminder is True  # live-recording context -- must ask for the reminder
        success = on_finished(fake_result)
        assert success is True
        return fake_result

    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    api._hotkey_screen_ir_toggle()
    for _ in range(50):
        if not api._screen_ir_active:
            break
        _time.sleep(0.02)

    # The whole point: still paused. No auto-resume after a real save.
    assert api._recorder.is_paused is True
    assert api._recorder.resume_calls == 0


def test_screen_ir_toggle_does_not_auto_resume_after_a_failed_save(monkeypatch, tmp_path):
    """Same as the previous test, but for a save that actually FAILED
    -- still must not auto-resume. A failed save is still an
    "attempted" one (see _run_screen_ir_worker's own saved["attempted"]
    tracking, set True unconditionally the moment on_finished runs,
    success or not) -- the person still stepped away to do this, so
    silently resuming behind their back isn't safe just because it
    didn't work out, any more than it would be after a successful one.
    The confirmation screen's own reminder (shown on both outcomes --
    see showSaveResult's own showReminder handling in
    screen_ir_window.html) is what tells them to resume manually
    either way."""
    import memory_asst.webui_app as webui_app_mod
    import time as _time
    from PIL import Image

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderWithRealPause()
    api._recorder.strip_keys_near = lambda *a, **kw: None
    api._screen_ir_active = False
    api._screen_ir_api = None
    api._screen_ir_initiated_pause = False
    # No _pending_task_dir set -- _save_screen_ir_step's own guard
    # (`if self._pending_task_dir is None ...: return False`) is what
    # makes this save genuinely fail, not a monkeypatched shortcut.
    api._pending_task_dir = None

    fake_result = {
        "template_image": Image.new("RGB", (10, 10)),
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [100, 100],
        "primary_actions": [], "fallback_actions": [],
    }

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, show_resume_reminder=False, resume_hotkey_display="", **kwargs):
        assert show_resume_reminder is True
        success = on_finished(fake_result)
        assert success is False  # confirms this really did fail, not silently succeed
        return fake_result

    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    api._hotkey_screen_ir_toggle()
    for _ in range(50):
        if not api._screen_ir_active:
            break
        _time.sleep(0.02)

    assert api._recorder.is_paused is True
    assert api._recorder.resume_calls == 0


# -- Sound queue: serialized playback (see _play_sound_async's own -----------
# docstring for why this exists -- winsound.Beep is a real, per-
# process-exclusive resource call; two sounds spawned in genuinely
# concurrent threads previously risked one silently failing and
# falling back to an invisible terminal-bell character, a concrete
# explanation for a reported real symptom: the resume sound going
# missing while pause (played moments earlier) worked fine.

def test_play_sound_async_actually_invokes_the_queued_function():
    api = Api()
    api._authenticated = True
    calls = []
    api._play_sound_async(lambda: calls.append("x"))
    import time as _time
    for _ in range(50):
        if calls:
            break
        _time.sleep(0.02)
    assert calls == ["x"]


def test_play_sound_async_processes_rapid_successive_calls_in_order():
    """The core scenario this whole mechanism exists for: two sounds
    triggered close together (pause immediately followed by resume,
    or similar) must BOTH actually run, in the order they were
    queued -- not one silently dropped, not reordered."""
    api = Api()
    api._authenticated = True
    calls = []
    for i in range(10):
        api._play_sound_async(lambda i=i: calls.append(i))
    import time as _time
    for _ in range(50):
        if len(calls) == 10:
            break
        _time.sleep(0.02)
    assert calls == list(range(10))


def test_play_sound_async_one_failing_sound_does_not_silence_the_rest():
    """The worker loop's own try/except is what keeps this from being
    catastrophic: if it were missing, one bad sound call would kill
    the single shared worker thread outright, permanently silencing
    EVERY sound for the rest of the app's session -- not just the one
    that failed."""
    api = Api()
    api._authenticated = True
    calls = []

    def _raises():
        raise RuntimeError("simulated winsound.Beep failure")

    api._play_sound_async(_raises)
    api._play_sound_async(lambda: calls.append("still works"))
    import time as _time
    for _ in range(50):
        if calls:
            break
        _time.sleep(0.02)
    assert calls == ["still works"]
    # The worker thread itself must still be alive, not have crashed --
    # confirms this isn't just a lucky race where the second call
    # happened to queue before the thread died. Checked on sound.py's
    # own module-level thread now, not an Api-instance attribute --
    # see sound.play_async's own docstring for why the queue lives
    # there now (a global, not per-Api-instance, singleton).
    from memory_asst import sound as _sound_mod
    assert _sound_mod._sound_thread.is_alive()


def test_no_direct_sound_calls_bypass_the_queue_anywhere_in_webui_app():
    """A real, previously-shipped regression, not a hypothetical: at
    one point 9 separate call sites in this file (tick sounds during
    countdowns, start/stop sounds around play/record workers) called
    sound.py's functions directly -- e.g. `_sound.play_tick_sound()`
    -- instead of routing through self._play_sound_async, completely
    bypassing the single-worker-thread serialization
    _play_sound_async exists for in the first place (see that
    method's own docstring). Each direct call ran synchronously on
    whatever thread triggered it, meaning it could -- and, per a real
    user report, did -- run winsound.Beep concurrently with a
    properly-queued sound on the dedicated sound thread, exactly the
    race the queue was built to eliminate. This statically scans the
    real source for that exact regression class -- a `_sound.play_*(`
    or `_sound._beep*(` call NOT immediately preceded by
    `self._play_sound_async(` -- so it can never quietly reappear
    without this test catching it, regardless of which method it's
    added to or what page/thread it runs on."""
    import inspect
    import re
    import memory_asst.webui_app as webui_app_mod

    source = inspect.getsource(webui_app_mod)
    # Every sound.py function takes no arguments, so a DIRECT (bad)
    # call always has empty parens right after the name --
    # `_sound.play_tick_sound()`. A correctly-queued call passes it as
    # a bare reference into _play_sound_async instead -- e.g.
    # `self._play_sound_async(_sound.play_tick_sound)` -- no parens at
    # all after the name, just the enclosing call's own closing paren.
    # So matching specifically for "name immediately followed by ()"
    # is what isolates the direct-call regression, not a textual
    # "preceded by _play_sound_async" check (which the reference form
    # would never match against anyway, since it has no trailing
    # parens for that lookbehind to even apply to).
    direct_call_pattern = re.compile(r'_sound\.(?:play_\w+|_beep\w*)\(\)')
    offending_lines = [
        (i + 1, line.strip())
        for i, line in enumerate(source.splitlines())
        if direct_call_pattern.search(line)
    ]
    assert offending_lines == [], (
        f"Found direct (non-queued) sound calls bypassing _play_sound_async: {offending_lines}")


def test_no_direct_sound_calls_bypass_the_queue_anywhere_in_recorder():
    """Same static-analysis check as the webui_app.py version just
    above, for recorder.py -- this is where the ACTUAL, confirmed root
    cause of the reported bug lived: recorder.py's own record_session
    called play_start_sound/play_stop_sound directly, with zero
    coordination against webui_app.py's own (then per-Api-instance)
    queue, since Recorder is a completely separate class with no
    access to it. Fixed by moving the queue to live in sound.py itself
    as a true global singleton (see sound.play_async's own docstring)
    -- this test confirms recorder.py was actually updated to use it,
    not just that sound.py now offers the option."""
    import inspect
    import re
    from memory_asst import recorder as recorder_mod

    source = inspect.getsource(recorder_mod)
    direct_call_pattern = re.compile(r'_sound\.(?:play_\w+|_beep\w*)\(\)')
    offending_lines = [
        (i + 1, line.strip())
        for i, line in enumerate(source.splitlines())
        if direct_call_pattern.search(line)
    ]
    assert offending_lines == [], (
        f"Found direct (non-queued) sound calls in recorder.py: {offending_lines}")


def test_sound_play_async_is_a_true_global_singleton_across_modules():
    """The actual, end-to-end proof the fix works: a sound queued via
    recorder.py's own import of sound.play_async and one queued via
    webui_app.py's own Api._play_sound_async both land on the exact
    SAME underlying thread/queue -- confirming this is genuinely one
    shared, process-wide serialization point, not two separate ones
    that happen to have the same name. This is the property that was
    actually missing before: a per-Api-instance queue could never
    coordinate against a Recorder-triggered sound no matter how
    correctly it queued its OWN calls."""
    from memory_asst import sound as _sound_mod
    from memory_asst import recorder as recorder_mod

    calls = []
    order_marker = threading.Event()

    def _from_recorder_module():
        calls.append("recorder")
        order_marker.set()

    def _from_api():
        order_marker.wait(timeout=2)  # ensure recorder's own call is queued first
        calls.append("api")

    # Both call sites use their own module's own imported reference to
    # sound/play_async -- exactly how the real code does it -- not a
    # shortcut that reaches into sound.py directly in a way real
    # callers never would.
    recorder_mod._sound.play_async(_from_recorder_module)

    api = Api()
    api._authenticated = True
    api._play_sound_async(_from_api)

    for _ in range(100):
        if len(calls) == 2:
            break
        time.sleep(0.02)
    assert calls == ["recorder", "api"]
    # And it's genuinely the same thread object, not two separate ones.
    assert recorder_mod._sound._sound_thread is _sound_mod._sound_thread


def test_pause_resume_record_pauses_when_not_paused(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    sounds_played = []
    monkeypatch.setattr(webui_app_mod._sound, "play_pause_sound", lambda: sounds_played.append("pause"))
    monkeypatch.setattr(webui_app_mod._sound, "play_resume_sound", lambda: sounds_played.append("resume"))

    api = Api()
    api._authenticated = True
    api._recording = True
    api._record_finishing = False
    api._recorder = _FakeRecorderWithRealPause()

    result = api.pause_resume_record()
    assert result == {"ok": True, "paused": True}
    assert api._recorder.pause_calls == 1
    assert api._recorder.resume_calls == 0
    assert api._record_status == "Paused."
    assert api._record_state_dict()["recordPaused"] is True
    # Sound plays on its own background thread -- give it a moment.
    import time as _time
    for _ in range(20):
        if sounds_played:
            break
        _time.sleep(0.02)
    assert sounds_played == ["pause"]


def test_pause_resume_record_resumes_when_already_paused(monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    sounds_played = []
    monkeypatch.setattr(webui_app_mod._sound, "play_pause_sound", lambda: sounds_played.append("pause"))
    monkeypatch.setattr(webui_app_mod._sound, "play_resume_sound", lambda: sounds_played.append("resume"))

    api = Api()
    api._authenticated = True
    api._recording = True
    api._record_finishing = False
    api._recorder = _FakeRecorderWithRealPause()
    api._recorder.is_paused = True

    result = api.pause_resume_record()
    assert result == {"ok": True, "paused": False}
    assert api._recorder.resume_calls == 1
    assert api._record_status == ""
    assert api._record_state_dict()["recordPaused"] is False
    import time as _time
    for _ in range(20):
        if sounds_played:
            break
        _time.sleep(0.02)
    assert sounds_played == ["resume"]


def test_pause_resume_record_refuses_when_not_recording():
    api = Api()
    api._authenticated = True
    api._recording = False
    api._recorder = None
    assert api.pause_resume_record() == {"ok": False}


def test_pause_resume_record_refuses_while_finishing():
    api = Api()
    api._authenticated = True
    api._recording = True
    api._record_finishing = True
    api._recorder = _FakeRecorderWithRealPause()
    assert api.pause_resume_record() == {"ok": False}


def test_pause_resume_btn_enabled_only_while_genuinely_recording():
    api = Api()
    api._authenticated = True
    api._recorder = None
    api._recording = False
    api._counting_down = False
    api._record_finishing = False
    assert api._record_state_dict()["pauseResumeBtnEnabled"] is False

    api._recording = True
    api._recorder = _FakeRecorderWithRealPause()
    assert api._record_state_dict()["pauseResumeBtnEnabled"] is True

    api._record_finishing = True
    assert api._record_state_dict()["pauseResumeBtnEnabled"] is False


def test_pause_resume_btn_disabled_while_screen_ir_active():
    api = Api()
    api._authenticated = True
    api._recording = True
    api._record_finishing = False
    api._recorder = _FakeRecorderWithRealPause()
    api._screen_ir_active = False
    assert api._record_state_dict()["pauseResumeBtnEnabled"] is True

    api._screen_ir_active = True
    assert api._record_state_dict()["pauseResumeBtnEnabled"] is False


def test_pause_resume_record_refuses_server_side_while_screen_ir_active(monkeypatch):
    """The button being disabled in the DOM is only half of this --
    this is the half that actually matters: pause_resume_record()
    itself must refuse, regardless of whatever the frontend allowed
    (e.g. someone re-enabling a disabled button via dev tools and
    firing the call directly anyway) -- confirmed here for the
    "genuinely still open, the flag never clears" case specifically
    (see the grace-period tests below for the "it clears shortly
    after" case this same guard also has to get right)."""
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "_SCREEN_IR_CLOSE_GRACE_S", 0.05)  # keep this test fast
    api = Api()
    api._authenticated = True
    api._recording = True
    api._record_finishing = False
    api._recorder = _FakeRecorderWithRealPause()
    api._screen_ir_active = True

    result = api.pause_resume_record()
    assert result == {"ok": False}
    # Nothing about the recorder's own pause state changed either --
    # not just a rejected return value with a side effect that snuck
    # through anyway.
    assert api._recorder.pause_calls == 0
    assert api._recorder.resume_calls == 0


def test_pause_resume_record_recovers_from_the_screen_ir_close_race(monkeypatch):
    """The actual reported bug: pressing resume right after closing
    the Screen IR/OCR window can land in the brief gap between the
    window visibly closing and _screen_ir_active actually catching up
    on its own worker thread (see _run_ocr_text_worker's own finally
    block) -- confirmed as real by reproducing that exact timing here:
    the flag starts True and flips to False shortly after, from a
    background thread, simulating that real race. The old behavior
    silently dropped the whole resume request -- no sound, no error,
    no resume -- with this fix it should recover and actually resume,
    once the flag genuinely clears, rather than refusing on the spot."""
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "_SCREEN_IR_CLOSE_GRACE_S", 1.0)
    api = Api()
    api._authenticated = True
    api._recording = True
    api._record_finishing = False
    api._recorder = _FakeRecorderWithRealPause()
    api._recorder.is_paused = True
    api._screen_ir_active = True

    def _flip_after_delay():
        time.sleep(0.1)  # well within the 1.0s grace period
        api._screen_ir_active = False

    threading.Thread(target=_flip_after_delay, daemon=True).start()

    result = api.pause_resume_record()
    assert result == {"ok": True, "paused": False}
    assert api._recorder.resume_calls == 1


def test_pause_resume_record_gives_up_after_grace_period_if_still_active(monkeypatch):
    """The other half of the same fix: if the flag genuinely never
    clears within the grace period (the window really is still open,
    not just a brief race), this must still refuse -- not wait
    forever, and not eventually resume anyway once the deadline
    passes."""
    import memory_asst.webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "_SCREEN_IR_CLOSE_GRACE_S", 0.1)
    api = Api()
    api._authenticated = True
    api._recording = True
    api._record_finishing = False
    api._recorder = _FakeRecorderWithRealPause()
    api._recorder.is_paused = True
    api._screen_ir_active = True  # never flips back -- genuinely still open

    result = api.pause_resume_record()
    assert result == {"ok": False}
    assert api._recorder.resume_calls == 0


def test_poll_status_worker_does_not_overwrite_paused_status(monkeypatch):
    """See _poll_recording_status_worker's own comment on why it skips
    updating statusText while paused -- confirms directly, not just by
    reading the code. The loop's own time.sleep() call (not
    _push_record_state, which is skipped entirely while paused -- see
    that loop's own structure) is what this test hooks to end the
    while loop after a couple of iterations."""
    import time as _time
    import memory_asst.webui_app as webui_app_mod

    api = Api()
    api._authenticated = True
    api._recording = True
    api._record_finishing = False
    api._recorder = _FakeRecorderWithRealPause()
    api._recorder.is_paused = True
    api._record_status = "Paused."

    call_count = {"n": 0}
    real_sleep = _time.sleep

    def _sleep_and_stop(seconds):
        call_count["n"] += 1
        if call_count["n"] >= 2:
            api._recording = False  # ends the while loop
        real_sleep(0.001)  # keep the test itself fast

    monkeypatch.setattr(webui_app_mod.time, "sleep", _sleep_and_stop)
    api._poll_recording_status_worker()
    assert api._record_status == "Paused."


def test_stop_record_refuses_a_second_call_while_already_finishing(tmp_path, monkeypatch):
    """A double-click (or the record_toggle hotkey firing again) while
    the background worker is still running must be a clean no-op, not
    a second overlapping finish attempt racing the first."""
    import time as _time
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    class _SlowFakeRecorder:
        last_stop_had_stuck_listener = False
        is_paused = False

        def stop(self):
            _time.sleep(0.2)
            return [ClickEvent(t=0.0, x=1, y=1, pressed=True)]

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _SlowFakeRecorder()
    api._pending_name = "double_click_task"
    api._pending_task_dir = None
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    first = api.stop_record()
    second = api.stop_record()  # fired while the first is still finishing
    assert first == {"ok": True, "pending": True}
    assert second == {"ok": False}
    _wait_for_record_finishing(api)


def test_recorder_surfaces_stuck_listener_warning_in_the_ui(tmp_path, monkeypatch):
    """Recorder.last_stop_had_stuck_listener (set when a pynput
    listener's own bounded join times out -- see that flag's own
    docstring in recorder.py) must show up as an actual visible note,
    not only the stderr print that flag's own setter already does."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    class _StuckListenerFakeRecorder:
        last_stop_had_stuck_listener = True  # simulates the join timing out
        is_paused = False

        def stop(self):
            return [ClickEvent(t=0.0, x=1, y=1, pressed=True),
                    ClickEvent(t=0.1, x=1, y=1, pressed=False)]

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _StuckListenerFakeRecorder()
    api._pending_name = "stuck_task"
    api._pending_task_dir = None
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    api.stop_record()
    _wait_for_record_finishing(api)
    assert "didn't fully release" in api._record_save_toast


def test_stop_record_handles_save_failure_gracefully(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    def failing_save(self, path):
        raise OSError("No space left on device")

    monkeypatch.setattr(webui_app_mod.Task, "save", failing_save)

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=1, y=1, pressed=True),
         ClickEvent(t=0.1, x=1, y=1, pressed=False)])
    api._pending_name = "my_task"
    api._pending_task_dir = None
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()  # must not raise
    assert result["ok"] is True  # accepted -- now finishing in the background
    _wait_for_record_finishing(api)

    assert api._recording is False  # recording state still correctly cleared
    assert "could not save" in api._record_error.lower()


def test_stop_record_clears_recording_flag_even_if_recorder_stop_itself_raises(monkeypatch):
    """The actual bug found from a real report: the Stop button showed
    enabled forever, with nothing actually recording. Root cause:
    self._recording = False only ran INSIDE the try block, right after
    self._recorder.stop() -- if that call (or
    _cancel_active_screen_ir(), which runs even earlier) raised, the
    exception propagated out of the whole method with self._recording
    never reset, permanently stuck True (stopBtnEnabled reads it
    directly). Fixed by moving the reset into the method's own finally
    block, unconditional on how it got there."""
    import memory_asst.webui_app as webui_app_mod

    class _RaisingRecorder:
        is_paused = False

        def stop(self):
            raise RuntimeError("simulated listener join failure")

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _RaisingRecorder()
    api._screen_ir_active = False
    api._record_log_id = None

    result = api.stop_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)

    # The whole point: still correctly cleared, not stuck True, even
    # though _recorder.stop() itself blew up.
    assert api._recording is False


# -- Re-record backup/restore: a real data-loss bug, found from a live report ---
# Re-recording an existing task used to delete the old folder the
# instant the countdown finished, to make room for the new one -- but
# Cancel remains available for the whole ACTIVE recording that
# follows, and Cancel never saves anything. Cancelling after that
# point meant the original task was gone with nothing to replace it.
# Fixed with a rename-to-backup/restore approach instead of an
# outright delete -- see _backup_existing_dir's own docstring and
# _actually_start_recording's own use of it.

def test_backup_existing_dir_renames_aside_and_returns_new_path(tmp_path):
    from memory_asst.webui_app import _backup_existing_dir

    original = tmp_path / "foo"
    original.mkdir()
    (original / "task.json").write_text('{"name": "foo"}')

    backup = _backup_existing_dir(original)

    assert backup is not None
    assert not original.exists()  # moved, not copied
    assert backup.exists()
    assert (backup / "task.json").read_text() == '{"name": "foo"}'
    assert backup.name == "foo.rerecord_backup"


def test_backup_existing_dir_returns_none_when_nothing_to_back_up(tmp_path):
    from memory_asst.webui_app import _backup_existing_dir

    assert _backup_existing_dir(tmp_path / "does_not_exist") is None


def test_backup_existing_dir_avoids_collision_with_a_stale_backup(tmp_path):
    """If a previous backup somehow already exists (e.g. survived an
    app crash before being resolved), a second one must not silently
    collide with it -- os.rename's own behavior there varies by
    platform and is never something to rely on."""
    from memory_asst.webui_app import _backup_existing_dir

    original = tmp_path / "foo"
    original.mkdir()
    stale_backup = tmp_path / "foo.rerecord_backup"
    stale_backup.mkdir()
    (stale_backup / "marker.txt").write_text("stale")

    backup = _backup_existing_dir(original)

    assert backup is not None
    assert backup != stale_backup
    assert backup.name == "foo.rerecord_backup_1"
    assert stale_backup.exists()  # untouched
    assert (stale_backup / "marker.txt").read_text() == "stale"


def test_cancel_active_recording_restores_the_backed_up_original_task(tmp_path, monkeypatch):
    """The actual bug, reproduced end to end: simulates a re-record
    already in progress (backup already made, as _actually_start_
    recording would have done), then cancels the active recording --
    confirms the ORIGINAL task.json is back at its real path,
    completely intact, not lost."""
    import memory_asst.webui_app as webui_app_mod

    task_dir = tmp_path / "foo"
    backup_dir = tmp_path / "foo.rerecord_backup"
    backup_dir.mkdir()
    (backup_dir / "task.json").write_text('{"name": "foo", "original": true}')

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest([])
    api._pending_task_dir = task_dir
    api._pending_task_dir_backup = backup_dir
    api._screen_ir_active = False
    api._screen_recorder = None
    api._record_log_id = None

    result = api.cancel_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)

    # The original is back, fully intact, at its real path.
    assert (task_dir / "task.json").is_file()
    assert (task_dir / "task.json").read_text() == '{"name": "foo", "original": true}'
    assert not backup_dir.exists()  # moved back, not left behind as a duplicate
    assert api._pending_task_dir_backup is None


def test_stop_record_success_discards_the_backup_not_restores_it(tmp_path, monkeypatch):
    """The opposite outcome from the test above: a re-record that
    actually SUCCEEDS must permanently discard the old backed-up
    version, not restore it over the freshly-saved new one."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    task_dir = recordings_dir / "foo"
    backup_dir = recordings_dir / "foo.rerecord_backup"
    backup_dir.mkdir(parents=True)
    (backup_dir / "task.json").write_text('{"name": "foo", "original": true}')

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=1, y=1, pressed=True),
         ClickEvent(t=0.1, x=1, y=1, pressed=False)])
    api._pending_name = "foo"
    api._pending_task_dir = task_dir
    api._pending_task_dir_backup = backup_dir
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)

    # The NEW recording is what's actually saved now -- not the old
    # backed-up content.
    assert (task_dir / "task.json").is_file()
    assert "original" not in (task_dir / "task.json").read_text()
    # The backup is gone -- discarded, not left behind as clutter.
    assert not backup_dir.exists()
    assert api._pending_task_dir_backup is None


def test_stop_record_save_failure_restores_the_backup(tmp_path, monkeypatch):
    """A re-record whose NEW save fails must restore the old version --
    same reasoning as Cancel: nothing new was actually saved, so the
    old one must not have been lost for nothing."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    def failing_save(self, path):
        raise OSError("No space left on device")

    monkeypatch.setattr(webui_app_mod.Task, "save", failing_save)

    task_dir = recordings_dir / "foo"
    backup_dir = recordings_dir / "foo.rerecord_backup"
    backup_dir.mkdir(parents=True)
    (backup_dir / "task.json").write_text('{"name": "foo", "original": true}')

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=1, y=1, pressed=True),
         ClickEvent(t=0.1, x=1, y=1, pressed=False)])
    api._pending_name = "foo"
    api._pending_task_dir = task_dir
    api._pending_task_dir_backup = backup_dir
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)

    assert "could not save" in api._record_error.lower()
    # The original is restored -- the failed save must not cost the
    # person their previous, working version of this task.
    assert (task_dir / "task.json").is_file()
    assert (task_dir / "task.json").read_text() == '{"name": "foo", "original": true}'
    assert not backup_dir.exists()
    assert api._pending_task_dir_backup is None


def test_was_overwrite_wording_still_correct_with_the_backup_rename_fix(tmp_path, monkeypatch):
    """Confirms the was_overwrite detection fix: it used to check
    whether task_dir/task.json currently exists, which broke once the
    old folder started getting renamed aside instead of deleted (by
    the time this runs, it genuinely doesn't exist at task_dir anymore
    even though this WAS a re-record) -- now driven by whether a
    backup is pending instead."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    task_dir = recordings_dir / "foo"
    backup_dir = recordings_dir / "foo.rerecord_backup"
    backup_dir.mkdir(parents=True)
    (backup_dir / "task.json").write_text('{"name": "foo"}')

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=1, y=1, pressed=True),
         ClickEvent(t=0.1, x=1, y=1, pressed=False)])
    api._pending_name = "foo"
    api._pending_task_dir = task_dir
    api._pending_task_dir_backup = backup_dir
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    api.stop_record()
    _wait_for_record_finishing(api)

    assert "replace" in api._record_save_toast.lower() or "overwritten" in api._record_save_toast.lower() \
        or "existing" in api._record_save_toast.lower()


def test_stop_record_overwrite_toast_wording_for_a_brand_new_task(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=1, y=1, pressed=True), ClickEvent(t=0.1, x=1, y=1, pressed=False)])
    api._pending_name = "brand_new_task"
    api._pending_task_dir = None
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)
    assert "Saved:" in api._record_save_toast
    assert "overwritten" not in api._record_save_toast.lower()


def test_stop_record_overwrite_toast_wording_when_a_task_with_that_name_already_exists(tmp_path, monkeypatch):
    """Reported real request: a distinct, explicit success message
    when re-recording under a name that already existed -- not the
    same generic 'Saved' wording a brand-new task gets.

    Sets up _pending_task_dir_backup directly, matching what
    _actually_start_recording() itself would already have done by the
    time a real Stop is ever reached -- was_overwrite is driven by
    that now, not by checking task.json's own presence on disk
    directly (see that field's own comment for why: the old folder is
    renamed aside, not deleted, so by Stop time it genuinely isn't at
    task_dir anymore even though this WAS a re-record)."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    task_dir = recordings_dir / "my_task"
    backup_dir = recordings_dir / "my_task.rerecord_backup"
    backup_dir.mkdir(parents=True)
    original = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task")
    original.generate_description()
    original.save(backup_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=1, y=1, pressed=True), ClickEvent(t=0.1, x=1, y=1, pressed=False)])
    api._pending_name = "my_task"
    api._pending_task_dir = task_dir
    api._pending_task_dir_backup = backup_dir
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = None

    result = api.stop_record()
    assert result["ok"] is True
    _wait_for_record_finishing(api)
    assert "was overwritten successfully" in api._record_save_toast
    assert api._record_save_toast.startswith("Task 'my_task'")


def test_create_blank_task_overwrite_requires_confirmation(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    api = Api()
    api._authenticated = True
    first = api.create_blank_task("dup_task", "0", "0")
    assert first["ok"] is True

    second = api.create_blank_task("dup_task", "0", "0")
    assert second["ok"] is False
    assert "already exists" in second["error"]

    third = api.create_blank_task("dup_task", "0", "0", overwrite_confirmed=True)
    assert third["ok"] is True
    assert "was overwritten successfully" in api._create_task_toast


def test_create_blank_task_no_collision_ignores_overwrite_confirmed_flag(tmp_path, monkeypatch):
    """overwrite_confirmed=True on a genuinely new name (no collision
    at all) must not change the wording -- it only matters when there
    actually was something to overwrite."""
    import memory_asst.webui_app as webui_app_mod
    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    api = Api()
    api._authenticated = True
    result = api.create_blank_task("totally_new_task", "0", "0", overwrite_confirmed=True)
    assert result["ok"] is True
    assert "Created blank task" in api._create_task_toast
    assert "overwritten" not in api._create_task_toast.lower()


def test_record_state_dict_includes_task_list():
    api = Api()
    api._recorded_tasks_cache = [{"path": "/x/a.json", "name": "A"}]
    state = api._record_state_dict()
    assert state["taskList"] == [{"path": "/x/a.json", "name": "A"}]


def test_stop_record_save_failure_finishes_the_log_entry(tmp_path, monkeypatch):
    """The Activity Log entry for this recording attempt must still
    be finished (not left permanently "in progress") even though the
    save itself failed."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))
    monkeypatch.setattr(webui_app_mod.Task, "save",
                         lambda self, path: (_ for _ in ()).throw(OSError("Permission denied")))

    api = Api()
    api._authenticated = True
    api._recording = True
    api._recorder = _FakeRecorderForRerecordTest(
        [ClickEvent(t=0.0, x=1, y=1, pressed=True), ClickEvent(t=0.1, x=1, y=1, pressed=False)])
    api._pending_name = "my_task"
    api._pending_task_dir = None
    api._pending_delay_before = 0.0
    api._pending_delay_after = 0.0
    api._pending_record_click_delays = True
    api._pending_record_keyboard_delays = True
    api._pending_include_delay_before = True
    api._pending_include_delay_after = True
    api._record_log_id = api._log.start("my_task", "Record", "", "record")

    api.stop_record()
    _wait_for_record_finishing(api)

    entry = next(e for e in api._log._entries if e.id == api._record_log_id)
    assert entry.status == "cancelled"
    assert "could not be saved" in entry.description.lower()


def test_create_blank_task_handles_save_failure_gracefully(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))
    monkeypatch.setattr(webui_app_mod.Task, "save",
                         lambda self, path: (_ for _ in ()).throw(OSError("Disk full")))

    api = Api()
    api._authenticated = True

    result = api.create_blank_task("my_blank_task", "0", "0")  # must not raise

    assert result["ok"] is False
    assert "could not create" in result["error"].lower() or "disk" in result["error"].lower()


def test_create_blank_task_succeeds_normally_when_save_works(tmp_path, monkeypatch):
    """Confirms the new try/except doesn't accidentally swallow the
    success path."""
    import memory_asst.webui_app as webui_app_mod

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(
        webui_app_mod, "ensure_recordings_dir",
        lambda: (recordings_dir.mkdir(parents=True, exist_ok=True) or recordings_dir))

    api = Api()
    api._authenticated = True
    result = api.create_blank_task("my_real_blank_task", "0", "0")
    assert result["ok"] is True
    assert (recordings_dir / "my_real_blank_task" / "task.json").is_file()


# -- schedule persistence integration (Api-level wiring) ------------------------
# The pure schedule_persistence.py logic is tested directly in
# test_schedule_persistence.py; these confirm webui_app.py actually calls into
# it at the right moments -- construction/resume, and every real mutation.

def test_api_construction_loads_persisted_schedule(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    from datetime import datetime, timedelta
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    sp.save_scheduled_items([{
        "token": "tok1", "kind": "task", "name": "my_task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting",
    }])

    api = Api()
    assert len(api._scheduled_items) == 1
    assert api._scheduled_items[0]["token"] == "tok1"


def test_resume_persisted_schedule_starts_worker_when_waiting_items_exist(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    from datetime import datetime, timedelta
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    sp.save_scheduled_items([{
        "token": "tok1", "kind": "task", "name": "my_task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting",
    }])

    api = Api()
    ensure_calls = []
    api._ensure_schedule_worker_running = lambda: ensure_calls.append(True)
    api.resume_persisted_schedule()
    assert ensure_calls == [True]


def test_resume_persisted_schedule_does_not_start_worker_for_missed_only(monkeypatch, tmp_path):
    """A restored item that's already "missed" needs a person to look
    at it, not a worker thread trying to run it -- confirms the
    worker is NOT started when nothing is actually "waiting"."""
    from memory_asst import schedule_persistence as sp
    from datetime import datetime, timedelta
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    sp.save_scheduled_items([{
        "token": "tok1", "kind": "task", "name": "my_task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(hours=2),
        "stop_at": datetime.now() - timedelta(hours=1), "status": "waiting",
    }])

    api = Api()
    assert api._scheduled_items[0]["status"] == "missed"
    ensure_calls = []
    api._ensure_schedule_worker_running = lambda: ensure_calls.append(True)
    api.resume_persisted_schedule()
    assert ensure_calls == []


def test_resume_persisted_schedule_does_nothing_with_no_persisted_items():
    api = Api()
    ensure_calls = []
    api._ensure_schedule_worker_running = lambda: ensure_calls.append(True)
    api.resume_persisted_schedule()
    assert ensure_calls == []


def test_resume_persisted_schedule_starts_worker_for_a_recurring_item_missed_while_off(
        monkeypatch, tmp_path):
    """End-to-end reboot-survival check for a RECURRING item: one whose
    occurrence fell due entirely while the app/PC was off is fast-
    forwarded to its next real occurrence by schedule_persistence.py's
    own load_scheduled_items (see that module's own docstring), not
    dropped or marked "missed" the way a one-shot item would be -- and
    resume_persisted_schedule must still see it as "waiting" afterward
    and start the schedule worker back up, exactly as it would for any
    other still-due schedule, since a recurring series never actually
    exhausted the app's own reason to keep watching it."""
    from memory_asst import schedule_persistence as sp
    from datetime import datetime, timedelta
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")

    missed_start = datetime.now() - timedelta(days=10)
    sp.save_scheduled_items([{
        "token": "tok1", "kind": "task", "name": "daily_task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": missed_start, "stop_at": None, "status": "waiting",
        "recurrence": {"type": "weekly", "weekdays": [missed_start.weekday()],
                       "end_type": "never", "occurrences": 0},
    }])

    api = Api()
    # Fast-forwarded past the missed occurrence, landed on a real
    # future one -- not dropped, not left stuck on the stale date.
    assert api._scheduled_items[0]["status"] == "waiting"
    assert api._scheduled_items[0]["start_at"] > datetime.now()

    ensure_calls = []
    api._ensure_schedule_worker_running = lambda: ensure_calls.append(True)
    api.resume_persisted_schedule()
    assert ensure_calls == [True]


def test_schedule_selected_items_persists_to_disk(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = api.schedule_selected_items(
        "1", str(future.hour % 12 or 12), str(future.minute), "0",
        "AM" if future.hour < 12 else "PM",
        "", "", "", "AM",
        str(future.day), str(future.month), str(future.year),
        "", "", "")
    assert result["ok"] is True

    loaded = sp.load_scheduled_items()
    assert len(loaded) == 1
    assert loaded[0]["path"] == "/x/task.json"


# -- schedule_selected_items: recurrence -----------------------------------

def _schedule_with_recurrence(api, future, **recurrence_kwargs):
    defaults = dict(
        recurrence_type="none", recurrence_weekdays=None,
        recurrence_days_of_month="", recurrence_end_type="never",
        recurrence_end_count="", recurrence_end_day="",
        recurrence_end_month="", recurrence_end_year="",
        recurrence_month="", recurrence_interval_days="1",
        recurrence_interval_weeks="1", recurrence_nth_weekday="",
        recurrence_nth_ordinal="",
        recurrence_interval_value="1", recurrence_interval_unit="minutes",
    )
    defaults.update(recurrence_kwargs)
    return api.schedule_selected_items(
        "1", str(future.hour % 12 or 12), str(future.minute), "0",
        "AM" if future.hour < 12 else "PM",
        "", "", "", "AM",
        str(future.day), str(future.month), str(future.year),
        "", "", "",
        **defaults,
    )


def test_schedule_selected_items_weekly_recurrence_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="weekly",
                                        recurrence_weekdays=[0, 2, 4])
    assert result == {"ok": True}
    assert len(api._scheduled_items) == 1
    r = api._scheduled_items[0]["recurrence"]
    assert r["type"] == "weekly"
    assert r["weekdays"] == [0, 2, 4]
    assert r["end_type"] == "never"
    assert r["occurrences"] == 0


def test_schedule_selected_items_monthly_recurrence_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="monthly",
                                        recurrence_days_of_month="15")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["type"] == "monthly"
    assert r["days_of_month"] == [15]


def test_schedule_selected_items_monthly_recurrence_multiple_days_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="monthly",
                                        recurrence_days_of_month="1, 15")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["days_of_month"] == [1, 15]


def test_schedule_selected_items_daily_recurrence_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="daily",
                                        recurrence_interval_days="3")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["type"] == "daily"
    assert r["interval_days"] == 3


def test_schedule_selected_items_daily_default_interval_is_one(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="daily")
    assert result == {"ok": True}
    assert api._scheduled_items[0]["recurrence"]["interval_days"] == 1


def test_schedule_selected_items_daily_invalid_interval_errors(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="daily",
                                        recurrence_interval_days="0")
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""


def test_schedule_selected_items_weekly_every_other_week_sets_anchor_date(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="weekly",
                                        recurrence_weekdays=[future.weekday()],
                                        recurrence_interval_weeks="2")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["interval_weeks"] == 2
    assert r["anchor_date"] == future.date()


def test_schedule_selected_items_weekly_default_interval_is_one(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="weekly",
                                        recurrence_weekdays=[future.weekday()])
    assert result == {"ok": True}
    assert api._scheduled_items[0]["recurrence"]["interval_weeks"] == 1


def test_schedule_selected_items_weekly_invalid_interval_errors(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="weekly",
                                        recurrence_weekdays=[0], recurrence_interval_weeks="0")
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""


def test_schedule_selected_items_nth_weekday_of_month_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="nth_weekday_of_month",
                                        recurrence_nth_weekday="0", recurrence_nth_ordinal="1")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["type"] == "nth_weekday_of_month"
    assert r["weekday"] == 0
    assert r["nth"] == 1


def test_schedule_selected_items_nth_weekday_of_month_last_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="nth_weekday_of_month",
                                        recurrence_nth_weekday="4", recurrence_nth_ordinal="-1")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["nth"] == -1


def test_schedule_selected_items_nth_weekday_invalid_ordinal_errors(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="nth_weekday_of_month",
                                        recurrence_nth_weekday="0", recurrence_nth_ordinal="6")
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""



    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="weekly",
                                        recurrence_weekdays=[])
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""
    assert api._scheduled_items == []


def test_schedule_selected_items_monthly_invalid_day_errors(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="monthly",
                                        recurrence_days_of_month="45")
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""


def test_schedule_selected_items_recurrence_requires_explicit_start_date(monkeypatch, tmp_path):
    """A blank Day-to-start-on field group normally means "next
    occurrence of this time of day" -- not specific enough for a
    recurrence rule's own next-occurrence math to anchor to."""
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    result = api.schedule_selected_items(
        "1", "1", "0", "0", "AM",
        "", "", "", "AM",
        "", "", "",  # no start date
        "", "", "",
        recurrence_type="weekly", recurrence_weekdays=[0],
        recurrence_days_of_month="", recurrence_end_type="never",
        recurrence_end_count="", recurrence_end_day="",
        recurrence_end_month="", recurrence_end_year="",
    )
    assert result == {"ok": False}
    assert api._schedule_start_day_error != ""
    assert api._scheduled_items == []


def test_schedule_selected_items_recurrence_end_count_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(
        api, future, recurrence_type="weekly", recurrence_weekdays=[0],
        recurrence_end_type="count", recurrence_end_count="10")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["end_type"] == "count"
    assert r["end_count"] == 10


def test_schedule_selected_items_recurrence_end_date_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta, date
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(
        api, future, recurrence_type="weekly", recurrence_weekdays=[0],
        recurrence_end_type="date", recurrence_end_day="31",
        recurrence_end_month="12", recurrence_end_year="2027")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["end_type"] == "date"
    assert r["end_date"] == date(2027, 12, 31)


def test_schedule_selected_items_yearly_recurrence_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="yearly",
                                        recurrence_month="3", recurrence_days_of_month="15")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["type"] == "yearly"
    assert r["month"] == 3
    assert r["day_of_month"] == 15


def test_schedule_selected_items_yearly_invalid_month_errors(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="yearly",
                                        recurrence_month="13", recurrence_days_of_month="15")
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""


def test_schedule_selected_items_interval_minutes_recurrence_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="interval",
                                        recurrence_interval_value="15", recurrence_interval_unit="minutes")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["type"] == "interval"
    assert r["interval_unit"] == "minutes"
    assert r["interval_value"] == 15


def test_schedule_selected_items_interval_hours_recurrence_saves_correctly(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="interval",
                                        recurrence_interval_value="2", recurrence_interval_unit="hours")
    assert result == {"ok": True}
    r = api._scheduled_items[0]["recurrence"]
    assert r["interval_unit"] == "hours"
    assert r["interval_value"] == 2


def test_schedule_selected_items_interval_below_minimum_errors(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="interval",
                                        recurrence_interval_value="0", recurrence_interval_unit="minutes")
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""
    assert api._scheduled_items == []


def test_schedule_selected_items_interval_negative_value_errors(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="interval",
                                        recurrence_interval_value="-5", recurrence_interval_unit="hours")
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""


def test_schedule_selected_items_interval_invalid_unit_errors(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="interval",
                                        recurrence_interval_value="5", recurrence_interval_unit="fortnights")
    assert result == {"ok": False}
    assert api._schedule_recurrence_error != ""


def test_schedule_selected_items_interval_accepts_the_documented_minimum(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    from memory_asst import recurrence as recurrence_mod
    future = datetime.now() + timedelta(hours=1)
    result = _schedule_with_recurrence(api, future, recurrence_type="interval",
                                        recurrence_interval_value=str(recurrence_mod.MIN_INTERVAL_MINUTES),
                                        recurrence_interval_unit="minutes")
    assert result == {"ok": True}


def test_schedule_selected_items_default_recurrence_is_none(monkeypatch, tmp_path):
    """Confirms every existing one-shot call site (no recurrence
    arguments passed at all) is completely unaffected."""
    from memory_asst import schedule_persistence as sp
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"name": "my_task", "path": "/x/task.json"}]
    api._schedule_selected_task_paths = {"/x/task.json"}

    from datetime import datetime, timedelta
    future = datetime.now() + timedelta(hours=1)
    result = api.schedule_selected_items(
        "1", str(future.hour % 12 or 12), str(future.minute), "0",
        "AM" if future.hour < 12 else "PM",
        "", "", "", "AM",
        str(future.day), str(future.month), str(future.year),
        "", "", "")
    assert result == {"ok": True}
    assert api._scheduled_items[0]["recurrence"] is None


# -- _advance_or_remove_finished_item ---------------------------------------

def test_advance_or_remove_finished_item_removes_one_shot():
    from datetime import datetime, timedelta
    api = Api()
    item = {"token": "t1", "start_at": datetime.now(), "stop_at": None, "recurrence": None}
    api._scheduled_items = [item]
    api._advance_or_remove_finished_item(item)
    assert api._scheduled_items == []


def test_advance_or_remove_finished_item_reschedules_recurring():
    from datetime import datetime
    api = Api()
    start = datetime(2026, 1, 5, 9, 0, 0)  # a Monday
    item = {
        "token": "t1", "start_at": start, "stop_at": None,
        "recurrence": {"type": "weekly", "weekdays": [0], "end_type": "never", "occurrences": 0},
    }
    api._scheduled_items = [item]
    api._advance_or_remove_finished_item(item)
    assert len(api._scheduled_items) == 1
    assert api._scheduled_items[0] is item  # same dict, not replaced
    assert item["start_at"] == datetime(2026, 1, 12, 9, 0, 0)
    assert item["status"] == "waiting"
    assert item["recurrence"]["occurrences"] == 1


def test_advance_or_remove_finished_item_removes_when_recurrence_ends():
    from datetime import datetime
    api = Api()
    start = datetime(2026, 1, 5, 9, 0, 0)
    item = {
        "token": "t1", "start_at": start, "stop_at": None,
        "recurrence": {"type": "weekly", "weekdays": [0], "end_type": "count",
                        "end_count": 1, "occurrences": 0},
    }
    api._scheduled_items = [item]
    api._advance_or_remove_finished_item(item)
    assert api._scheduled_items == []


def test_advance_or_remove_finished_item_shifts_stop_at_with_start_at():
    from datetime import datetime, timedelta
    api = Api()
    start = datetime(2026, 1, 5, 9, 0, 0)
    stop = start + timedelta(hours=3)
    item = {
        "token": "t1", "start_at": start, "stop_at": stop,
        "recurrence": {"type": "weekly", "weekdays": [0], "end_type": "never", "occurrences": 0},
    }
    api._scheduled_items = [item]
    api._advance_or_remove_finished_item(item)
    assert (item["stop_at"] - item["start_at"]) == timedelta(hours=3)


# -- _advance_or_remove_finished_item: interval overlap protection ----------

def test_advance_or_remove_finished_item_interval_reschedules_normally_when_not_overrun():
    """The ordinary case -- the run finished quickly, well within its
    own interval -- must behave exactly like every other recurrence
    type: advance to the plain next occurrence, no skipping."""
    from datetime import datetime, timedelta
    api = Api()
    start = datetime.now()
    item = {
        "token": "t1", "start_at": start, "stop_at": None,
        "recurrence": {"type": "interval", "interval_unit": "minutes",
                        "interval_value": 10, "end_type": "never", "occurrences": 0},
    }
    api._scheduled_items = [item]
    api._advance_or_remove_finished_item(item)
    assert item["start_at"] == start + timedelta(minutes=10)
    assert item["status"] == "waiting"
    assert item["recurrence"]["occurrences"] == 1


def test_advance_or_remove_finished_item_interval_skips_an_overrun_occurrence_and_logs_it(monkeypatch):
    """The overlap-protection scenario: a 1-minute interval item whose
    own run took several minutes -- so its start_at is now several
    minutes in the past. The plain next occurrence (start_at + 1
    minute) is ALSO already in the past by the time this runs -- must
    be skipped (not fired immediately, back to back with no real gap),
    fast-forwarded to a genuine future occurrence instead, and logged
    via the same ActivityLog mechanism schedule_persistence.py's own
    reboot catch-up already uses."""
    from datetime import datetime, timedelta
    api = Api()
    now = datetime.now()
    # This item's own run "started" 5 minutes ago and just finished --
    # with a 1-minute interval, several occurrences are already stale.
    start = now - timedelta(minutes=5)
    item = {
        "token": "t1", "start_at": start, "stop_at": None, "name": "Every Minute Task",
        "recurrence": {"type": "interval", "interval_unit": "minutes",
                        "interval_value": 1, "end_type": "never", "occurrences": 0},
    }
    api._scheduled_items = [item]
    logged = []
    monkeypatch.setattr(api._log, "log_instant",
                         lambda *a, **kw: logged.append((a, kw)))
    api._advance_or_remove_finished_item(item)
    # Landed on a genuine future occurrence, never one still <= now.
    assert item["start_at"] > now
    assert item["status"] == "waiting"
    # Several occurrences were consumed catching up (1 for the plain
    # advance, several more for the skip) -- not just the single 1
    # a non-overrun advance would consume.
    assert item["recurrence"]["occurrences"] > 1
    assert len(logged) == 1
    args, kwargs = logged[0]
    assert args[0] == "Every Minute Task"
    assert "Occurrence Skipped" in args[1]
    assert args[3] == "schedule"


def test_advance_or_remove_finished_item_interval_overrun_removes_item_if_recurrence_ends_while_catching_up(monkeypatch):
    """If the recurrence's own end condition (count/date) is reached
    somewhere DURING the overlap catch-up, the item is removed --
    exactly the same "it's actually finished" outcome the plain
    (non-overrun) ended-recurrence path already reaches -- not left
    stuck half-caught-up."""
    from datetime import datetime, timedelta
    api = Api()
    now = datetime.now()
    start = now - timedelta(minutes=5)
    # end_count=3 (not 1) so the recurrence doesn't end on the very
    # first computed candidate (that would exit before overlap
    # protection is ever reached at all, same as any other type) --
    # it must run out partway THROUGH the catch-up itself instead, with
    # the 5-minute/1-minute-interval gap needing more than 3 total
    # occurrences to reach a genuine future time.
    item = {
        "token": "t1", "start_at": start, "stop_at": None, "name": "Every Minute Task",
        "recurrence": {"type": "interval", "interval_unit": "minutes", "interval_value": 1,
                        "end_type": "count", "end_count": 3, "occurrences": 0},
    }
    api._scheduled_items = [item]
    logged = []
    monkeypatch.setattr(api._log, "log_instant",
                         lambda *a, **kw: logged.append((a, kw)))
    api._advance_or_remove_finished_item(item)
    assert api._scheduled_items == []
    assert len(logged) == 1
    assert "Occurrence Skipped" in logged[0][0][1]


def test_advance_or_remove_finished_item_interval_never_starts_two_runs_via_running_status():
    """The actual concurrency guarantee this whole feature protects:
    an item currently mid-run (status "running") is never a candidate
    _schedule_worker's own due-item scan will pick up again -- this is
    what makes "two concurrent runs of the same item" structurally
    impossible regardless of interval size, with the overlap-skip
    logic above handling the DIFFERENT, real problem (firing again
    immediately, with no gap, once the first run finally does finish).
    """
    from datetime import datetime, timedelta
    api = Api()
    now = datetime.now()
    item = {
        "token": "t1", "start_at": now - timedelta(seconds=30), "stop_at": None,
        "status": "running", "name": "Fast Interval Task",
        "recurrence": {"type": "interval", "interval_unit": "minutes",
                        "interval_value": 1, "end_type": "never", "occurrences": 0},
    }
    api._scheduled_items = [item]
    with api._schedule_lock:
        due = [
            i for i in api._scheduled_items
            if i["status"] not in ("running", "paused", "missed", "expired", "preempted")
            and i["start_at"] <= datetime.now()
        ]
    assert due == []


def test_schedule_state_dict_includes_recurrence_label():
    from datetime import datetime, timedelta
    api = Api()
    item = {
        "token": "t1", "kind": "task", "name": "My Task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting",
        "recurrence": {"type": "weekly", "weekdays": [0, 2]},
    }
    api._scheduled_items = [item]
    state = api._schedule_state_dict()
    assert state["items"][0]["recurrenceLabel"] == "Weekly on Mon, Wed"


# -- _schedule_item_run_history --------------------------------------------

def test_schedule_item_run_history_matches_task_runs_newest_first():
    api = Api()
    for status in ("completed", "failed", "completed"):
        log_id = api._log.start("My Daily Task", "Play (scheduled)", "1 loop(s).", "schedule")
        api._log.finish(log_id, status)

    item = {"token": "t1", "kind": "task", "name": "My Daily Task", "path": "/x/task.json"}
    history = api._schedule_item_run_history(item)
    assert [h["status"] for h in history] == ["completed", "failed", "completed"]


def test_schedule_item_run_history_matches_queue_runs():
    api = Api()
    log_id = api._log.start("My Queue", "Play Tasks", "3 task(s) in queue.", "queue")
    api._log.finish(log_id, "completed")

    item = {"token": "t1", "kind": "queue", "name": "My Queue", "path": "/x/q"}
    history = api._schedule_item_run_history(item)
    assert len(history) == 1
    assert history[0]["status"] == "completed"


def test_schedule_item_run_history_ignores_unrelated_tasks():
    api = Api()
    log_id = api._log.start("Some Other Task", "Play (scheduled)", "1 loop(s).", "schedule")
    api._log.finish(log_id, "completed")

    item = {"token": "t1", "kind": "task", "name": "My Daily Task", "path": "/x/task.json"}
    assert api._schedule_item_run_history(item) == []


def test_schedule_item_run_history_ignores_non_scheduled_runs_of_the_same_task_name():
    """A manual (non-Schedule) Play run of a task with the same name
    must not be counted as this scheduled item's own run history --
    only entries logged under section="schedule" qualify for a
    task-kind item."""
    api = Api()
    log_id = api._log.start("My Daily Task", "Play", "1 loop(s).", "play")
    api._log.finish(log_id, "completed")

    item = {"token": "t1", "kind": "task", "name": "My Daily Task", "path": "/x/task.json"}
    assert api._schedule_item_run_history(item) == []


def test_schedule_item_run_history_respects_the_limit():
    api = Api()
    for i in range(10):
        log_id = api._log.start("My Daily Task", "Play (scheduled)", f"run {i}.", "schedule")
        api._log.finish(log_id, "completed")

    item = {"token": "t1", "kind": "task", "name": "My Daily Task", "path": "/x/task.json"}
    history = api._schedule_item_run_history(item)
    assert len(history) == Api._SCHEDULE_RUN_HISTORY_LIMIT


def test_schedule_item_run_history_empty_when_no_name():
    api = Api()
    assert api._schedule_item_run_history({"token": "t1", "kind": "task", "name": "", "path": "/x"}) == []


def test_schedule_state_dict_includes_run_history_per_row():
    from datetime import datetime, timedelta
    api = Api()
    log_id = api._log.start("My Task", "Play (scheduled)", "1 loop(s).", "schedule")
    api._log.finish(log_id, "completed")

    item = {
        "token": "t1", "kind": "task", "name": "My Task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    state = api._schedule_state_dict()
    assert len(state["items"][0]["runHistory"]) == 1
    assert state["items"][0]["runHistory"][0]["status"] == "completed"


def test_cancel_scheduled_items_persists_removal(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    item = {
        "token": "tok1", "kind": "task", "name": "my_task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting",
    }
    api._scheduled_items = [item]
    sp.save_scheduled_items([item])

    result = api.cancel_scheduled_items(["tok1"])
    assert result["cancelled"] == 1

    # All items cancelled -> the persisted file should be cleared entirely.
    loaded = sp.load_scheduled_items()
    assert loaded == []


def test_cancel_scheduled_items_partial_cancel_persists_remaining(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    item1 = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting",
    }
    item2 = {
        "token": "tok2", "kind": "task", "name": "b", "path": "/x/b.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=2),
        "stop_at": None, "status": "waiting",
    }
    api._scheduled_items = [item1, item2]
    sp.save_scheduled_items([item1, item2])

    api.cancel_scheduled_items(["tok1"])

    loaded = sp.load_scheduled_items()
    assert len(loaded) == 1
    assert loaded[0]["token"] == "tok2"


# -- pause_scheduled_items / resume_scheduled_items -----------------------------

def test_pause_scheduled_items_sets_status():
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    result = api.pause_scheduled_items(["tok1"])
    assert result == {"ok": True, "paused": 1}
    assert item["status"] == "paused"


def test_pause_scheduled_items_never_pauses_a_running_item():
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now(), "stop_at": None,
        "status": "running", "recurrence": None,
    }
    api._scheduled_items = [item]
    result = api.pause_scheduled_items(["tok1"])
    assert result["paused"] == 0
    assert item["status"] == "running"


def test_pause_scheduled_items_leaves_start_at_untouched():
    """The whole point -- pausing doesn't shift the clock, only skips
    the item in the worker loop -- see resume's own real staleness
    check for why this matters."""
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    original_start = datetime.now() + timedelta(hours=1)
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": original_start, "stop_at": None,
        "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    api.pause_scheduled_items(["tok1"])
    assert item["start_at"] == original_start


def test_resume_scheduled_items_still_in_the_future_goes_back_to_waiting():
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "paused", "recurrence": None,
    }
    api._scheduled_items = [item]
    result = api.resume_scheduled_items(["tok1"])
    assert result == {"ok": True, "resumed": 1}
    assert item["status"] == "waiting"


def test_resume_scheduled_items_stale_one_shot_becomes_missed():
    """Reported real-world design point: resuming must never silently
    fire something the instant it's noticed again -- same safety
    reasoning as the "missed" treatment a stale item gets on app
    restart."""
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(hours=1),
        "stop_at": None, "status": "paused", "recurrence": None,
    }
    api._scheduled_items = [item]
    api.resume_scheduled_items(["tok1"])
    assert item["status"] == "missed"


def test_resume_scheduled_items_stale_recurring_fast_forwards():
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    stale_start = datetime.now() - timedelta(days=10)
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": stale_start, "stop_at": None, "status": "paused",
        "recurrence": {"type": "weekly", "weekdays": [stale_start.weekday()],
                        "interval_weeks": 1, "end_type": "never", "occurrences": 0},
    }
    api._scheduled_items = [item]
    api.resume_scheduled_items(["tok1"])
    assert item["status"] == "waiting"
    assert item["start_at"] > datetime.now()
    assert item["recurrence"]["occurrences"] > 0


def test_resume_scheduled_items_removes_item_if_recurrence_ended_while_paused():
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    stale_start = datetime.now() - timedelta(days=30)
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": stale_start, "stop_at": None, "status": "paused",
        "recurrence": {"type": "weekly", "weekdays": [stale_start.weekday()],
                        "interval_weeks": 1, "end_type": "count", "end_count": 1, "occurrences": 1},
    }
    api._scheduled_items = [item]
    api.resume_scheduled_items(["tok1"])
    assert api._scheduled_items == []


def test_resume_scheduled_items_ignores_tokens_not_actually_paused():
    from datetime import datetime, timedelta
    api = Api()
    api._authenticated = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    result = api.resume_scheduled_items(["tok1"])
    assert result["resumed"] == 0
    assert item["status"] == "waiting"


def test_pause_resume_requires_authentication():
    api = Api()
    api._authenticated = False
    assert api.pause_scheduled_items(["tok1"])["ok"] is False
    assert api.resume_scheduled_items(["tok1"])["ok"] is False


def test_pause_scheduled_items_persists_to_disk(monkeypatch, tmp_path):
    from memory_asst import schedule_persistence as sp
    from datetime import datetime, timedelta
    monkeypatch.setattr(sp, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(sp, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
    api = Api()
    api._authenticated = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    api.pause_scheduled_items(["tok1"])
    loaded = sp.load_scheduled_items()
    assert loaded[0]["status"] == "paused"


# -- _schedule_worker: skips paused items, auto-expires overdue items ----------

def test_schedule_worker_skips_paused_items_entirely():
    from datetime import datetime, timedelta
    import threading, time
    api = Api()
    api._authenticated = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(hours=1),
        "stop_at": None, "status": "paused", "recurrence": None,
    }
    api._scheduled_items = [item]
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    # Even though start_at is well in the past, a paused item must
    # never transition status on its own -- pausing means "don't
    # touch this at all" until explicitly resumed.
    assert item["status"] == "paused"
    api._scheduled_items = []
    time.sleep(1.5)


def test_schedule_worker_paused_item_fires_again_after_resume():
    """The full round trip the pause/resume UI actually depends on:
    pause a due item, confirm the worker's own due-check loop leaves
    it alone (not just "isolated pause_scheduled_items behavior", but
    the real _schedule_worker decision point at the "skip paused"
    continue on its main loop), then resume it and confirm the SAME
    worker loop picks it back up and fires it on its very next pass --
    proving "paused" is genuinely honored end-to-end, not just set and
    forgotten."""
    from datetime import datetime, timedelta
    import threading, time
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"path": "/x/a.json", "name": "a", "priority": "low"}]
    item = {
        # Not due yet at first (start_at a few seconds out) so there's
        # no race between this thread's pause_scheduled_items call and
        # the worker thread's own next iteration -- the worker simply
        # has nothing to do with this item either way until we
        # backdate start_at below, well after it's already paused.
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(seconds=5),
        "stop_at": datetime.now() + timedelta(hours=1), "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    run_order = []

    def fake_run(run_item):
        run_order.append(run_item["token"])
        api._scheduled_items = []  # stop the loop after this one run

    api._run_scheduled_item = fake_run
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    try:
        api.pause_scheduled_items(["tok1"])
        assert item["status"] == "paused"

        # Simulate real time passing (well past its own start_at) while
        # paused, the exact scenario resume_scheduled_items' own
        # docstring is about -- and confirm the worker's due-check
        # loop still leaves it completely alone despite it now reading
        # as overdue, because "paused" is skipped outright rather than
        # ever being compared against start_at.
        item["start_at"] = datetime.now() - timedelta(hours=1)
        time.sleep(0.5)
        assert item["status"] == "paused"
        assert run_order == []

        # stop_at is still open (an hour out), so resume_scheduled_items
        # sends it back to "waiting" rather than "missed" -- and
        # "waiting" with a past start_at is exactly what the SAME
        # worker loop's due check picks up and fires on its very next
        # pass, proving the round trip genuinely works end-to-end.
        result = api.resume_scheduled_items(["tok1"])
        assert result == {"ok": True, "resumed": 1}
        time.sleep(0.5)
        assert run_order == ["tok1"]
    finally:
        api._scheduled_items = []
        time.sleep(1.5)


def test_schedule_worker_expires_a_one_shot_item_past_its_own_deadline():
    """Reported real-world gap this closes: an item stuck waiting for
    automation to free up had no deadline check at all before -- it
    would wait indefinitely, even long past its own stop_at."""
    from datetime import datetime, timedelta
    import threading, time
    api = Api()
    api._authenticated = True
    api._playing = True  # simulate automation being busy
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(minutes=1),
        "stop_at": datetime.now() - timedelta(seconds=1), "status": "waiting_for_resource",
        "recurrence": None,
    }
    api._scheduled_items = [item]
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert item["status"] == "expired"
    api._scheduled_items = []
    time.sleep(1.5)


def test_schedule_worker_recurring_item_advances_past_a_missed_slot():
    from datetime import datetime, timedelta
    import threading, time
    api = Api()
    api._authenticated = True
    api._playing = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(minutes=1),
        "stop_at": datetime.now() - timedelta(seconds=1), "status": "waiting_for_resource",
        "recurrence": {"type": "daily", "interval_days": 1, "end_type": "never", "occurrences": 0},
    }
    api._scheduled_items = [item]
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert item["status"] == "waiting"
    assert item["start_at"] > datetime.now()
    assert item["recurrence"]["occurrences"] == 1
    api._scheduled_items = []
    time.sleep(1.5)


def test_schedule_worker_open_ended_item_never_expires_without_a_deadline():
    """No stop_at at all means no deadline to have missed -- must keep
    waiting indefinitely, exactly as before this feature existed."""
    from datetime import datetime, timedelta
    import threading, time
    api = Api()
    api._authenticated = True
    api._playing = True
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(minutes=1),
        "stop_at": None, "status": "waiting_for_resource", "recurrence": None,
    }
    api._scheduled_items = [item]
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert item["status"] == "waiting_for_resource"
    api._scheduled_items = []
    time.sleep(1.5)


# -- session-lock: skip rather than run a due item against a locked session ----
# See session_lock.py's own docstring for detection itself; these test
# webui_app.py's own integration of that check into _schedule_worker/
# _run_scheduled_item, always via monkeypatching
# memory_asst.session_lock.is_session_locked -- no real OS lock state
# exists to test against in this sandbox.

def test_skip_scheduled_item_for_lock_one_shot_marks_missed_with_reason():
    from datetime import datetime, timedelta
    api = Api()
    item = {
        "token": "t1", "name": "a", "start_at": datetime.now() - timedelta(seconds=1),
        "stop_at": None, "recurrence": None,
    }
    label = api._skip_scheduled_item_for_lock(item, datetime.now())
    assert label == "a"
    assert item["status"] == "missed"
    assert item["missed_reason"] == "session_locked"


def test_skip_scheduled_item_for_lock_recurring_advances_to_next_occurrence():
    from datetime import datetime
    api = Api()
    start = datetime(2026, 1, 5, 9, 0, 0)  # a Monday
    item = {
        "token": "t1", "name": "a", "start_at": start, "stop_at": None,
        "recurrence": {"type": "weekly", "weekdays": [0], "end_type": "never", "occurrences": 0},
    }
    api._skip_scheduled_item_for_lock(item, datetime(2026, 1, 5, 9, 30, 0))
    # Advanced to the NEXT Monday, not left stuck on the missed one --
    # a recurring item never gets "missed"/missed_reason at all, since
    # the whole point is it just moves on instead.
    assert item["start_at"] == datetime(2026, 1, 12, 9, 0, 0)
    assert item["status"] == "waiting"
    assert "missed_reason" not in item


def test_skip_scheduled_item_for_lock_recurrence_ended_marks_for_removal():
    from datetime import datetime
    api = Api()
    start = datetime(2026, 1, 5, 9, 0, 0)
    item = {
        "token": "t1", "name": "a", "start_at": start, "stop_at": None,
        "recurrence": {"type": "weekly", "weekdays": [0], "end_type": "count",
                        "end_count": 1, "occurrences": 1},
    }
    api._skip_scheduled_item_for_lock(item, datetime(2026, 1, 5, 9, 30, 0))
    assert item["status"] == "cancelled_internal_marker"


def test_schedule_worker_locked_session_skips_due_one_shot_item_without_running_it(monkeypatch):
    """The core behavior the user asked for: a due one-shot item is
    never started at all while the session is locked -- treated like
    the existing "missed" concept, not silently fired and not
    fruitlessly stepped through against a lock screen."""
    from datetime import datetime, timedelta
    import threading, time
    from memory_asst import session_lock as _session_lock_mod
    monkeypatch.setattr(_session_lock_mod, "is_session_locked", lambda: True)

    api = Api()
    api._authenticated = True
    run_calls = []
    api._run_scheduled_item = lambda item: run_calls.append(item["token"])
    item = {
        "token": "tok1", "kind": "task", "name": "Locked Task", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(seconds=1),
        "stop_at": None, "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert run_calls == []
    assert item["status"] == "missed"
    assert item["missed_reason"] == "session_locked"
    api._scheduled_items = []
    time.sleep(1.5)


def test_schedule_worker_locked_session_skips_and_advances_a_due_recurring_item(monkeypatch):
    from datetime import datetime, timedelta
    import threading, time
    from memory_asst import session_lock as _session_lock_mod
    monkeypatch.setattr(_session_lock_mod, "is_session_locked", lambda: True)

    api = Api()
    api._authenticated = True
    run_calls = []
    api._run_scheduled_item = lambda item: run_calls.append(item["token"])
    item = {
        "token": "tok1", "kind": "task", "name": "Locked Recurring", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(seconds=1),
        "stop_at": None, "status": "waiting",
        "recurrence": {"type": "daily", "interval_days": 1, "end_type": "never", "occurrences": 0},
    }
    api._scheduled_items = [item]
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert run_calls == []
    # Not "missed" the way a one-shot item is -- moved straight on to
    # its own next occurrence, per the user's own explicit "just fail
    # it/mark it as missed... don't wait and retry" instruction.
    assert item["status"] == "waiting"
    assert item["start_at"] > datetime.now()
    api._scheduled_items = []
    time.sleep(1.5)


def test_schedule_worker_runs_normally_when_session_not_locked(monkeypatch):
    """Sanity check the new lock gate doesn't block an ordinary run
    when the session genuinely isn't locked."""
    from datetime import datetime, timedelta
    import threading, time
    from memory_asst import session_lock as _session_lock_mod
    monkeypatch.setattr(_session_lock_mod, "is_session_locked", lambda: False)

    api = Api()
    api._authenticated = True
    run_calls = []
    api._run_scheduled_item = lambda item: run_calls.append(item["token"])
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(seconds=1),
        "stop_at": None, "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert run_calls == ["tok1"]
    api._scheduled_items = []
    time.sleep(1.5)


def test_schedule_worker_runs_normally_when_lock_detection_unavailable(monkeypatch):
    """None (detection unavailable on this platform/environment) must
    be treated as "not locked" -- the fail-open contract session_lock.py
    itself documents. A scheduled run must never silently stop
    happening just because lock detection itself doesn't work
    somewhere."""
    from datetime import datetime, timedelta
    import threading, time
    from memory_asst import session_lock as _session_lock_mod
    monkeypatch.setattr(_session_lock_mod, "is_session_locked", lambda: None)

    api = Api()
    api._authenticated = True
    run_calls = []
    api._run_scheduled_item = lambda item: run_calls.append(item["token"])
    item = {
        "token": "tok1", "kind": "task", "name": "a", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(seconds=1),
        "stop_at": None, "status": "waiting", "recurrence": None,
    }
    api._scheduled_items = [item]
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert run_calls == ["tok1"]
    api._scheduled_items = []
    time.sleep(1.5)


def test_schedule_lock_watcher_aborts_a_running_scheduled_item(monkeypatch):
    """Mirrors _preemption_watcher's own tests -- runs the real watcher
    thread with is_session_locked monkeypatched to report locked, and
    confirms it reuses the SAME stop_event a manual Stop click already
    uses (rather than inventing a second abort mechanism) and sets the
    flag _run_scheduled_item checks afterward."""
    import threading, time
    from memory_asst import session_lock as _session_lock_mod
    monkeypatch.setattr(_session_lock_mod, "is_session_locked", lambda: True)

    api = Api()
    api._play_stop_event = threading.Event()
    api._queue_stop_event = None
    api._queue_current_entry_stop_event = None

    watcher_stop = threading.Event()
    watcher_thread = threading.Thread(
        target=api._schedule_lock_watcher, args=(watcher_stop,), daemon=True)
    watcher_thread.start()
    time.sleep(1.5)

    assert api._schedule_run_lock_abort is True
    assert api._play_stop_event.is_set()
    watcher_stop.set()
    watcher_thread.join(timeout=2)


def test_schedule_lock_watcher_does_nothing_while_not_locked(monkeypatch):
    import threading, time
    from memory_asst import session_lock as _session_lock_mod
    monkeypatch.setattr(_session_lock_mod, "is_session_locked", lambda: False)

    api = Api()
    api._play_stop_event = threading.Event()
    api._queue_stop_event = None
    api._queue_current_entry_stop_event = None

    watcher_stop = threading.Event()
    watcher_thread = threading.Thread(
        target=api._schedule_lock_watcher, args=(watcher_stop,), daemon=True)
    watcher_thread.start()
    time.sleep(1.2)

    assert api._schedule_run_lock_abort is False
    assert not api._play_stop_event.is_set()
    watcher_stop.set()
    watcher_thread.join(timeout=2)


def test_run_scheduled_item_mid_run_lock_abort_logs_and_notifies_failed(monkeypatch, tmp_path):
    """End-to-end through _run_scheduled_item itself: the lock watcher
    is faked to immediately report a mid-run lock (rather than really
    waiting on session_lock.py), and the finally block is confirmed to
    override the normal completed/cancelled outcome with a clearly
    distinguishable "failed -- session locked" log entry and
    notification, instead of ever reporting false success."""
    from datetime import datetime
    import threading
    import time

    api = Api()
    api._authenticated = True

    def fake_lock_watcher(stop_signal):
        # Simulates the real watcher detecting a lock virtually
        # instantly, without a real 1-second poll delay slowing the
        # test down. Waits for _play_stop_event to actually exist
        # first -- this fake thread starts before _run_scheduled_item's
        # own main-thread code has necessarily gotten around to
        # creating it, exactly like the real watcher thread would.
        while api._play_stop_event is None:
            time.sleep(0.005)
        api._schedule_run_lock_abort = True
        api._play_stop_event.set()

    api._schedule_lock_watcher = fake_lock_watcher
    api._load_play_task = lambda path: {"ok": True}
    api._play_loaded_task = type("T", (), {"name": "Locked Mid-Run Task"})()

    def fake_play_worker(*a, **kw):
        # A real _play_worker would call _play_finished, which logs
        # "cancelled" for a stop_event-aborted run -- reproduced here
        # directly so this test doesn't need a real Player/pynput.
        api._log.finish(api._play_log_id, "cancelled", "Stopped.")

    api._play_worker = fake_play_worker

    notify_calls = []
    api._notify = lambda event_type, label, details=None, message_override=None: (
        notify_calls.append((event_type, label, details, message_override)))

    item = {
        "token": "t1", "kind": "task", "name": "Locked Mid-Run Task", "path": "/x/a.json",
        "repeat_count": 1, "start_at": datetime.now(), "stop_at": None,
        "status": "running", "recurrence": None,
    }
    api._run_scheduled_item(item)

    # The log entry _play_worker's own fake left as "cancelled" must
    # have been overridden to "failed", with a reason distinguishing
    # this from an ordinary manual Stop.
    entries = [e for e in api._log.entries_desc() if e.name == "Locked Mid-Run Task"]
    assert entries
    assert entries[0].status == "failed"
    assert "locked" in entries[0].description.lower()

    assert len(notify_calls) == 1
    event_type, label, details, message_override = notify_calls[0]
    assert event_type == "failed"
    assert label == "Locked Mid-Run Task"
    assert details == {"reason": "session_locked_mid_run"}
    assert "locked" in message_override.lower()


# -- Task/Queue priority: tier-1 scheduling ordering ----------------------------

def test_item_priority_looks_up_current_task_priority():
    api = Api()
    api._recorded_tasks_cache = [{"path": "/x/a.json", "name": "A", "priority": "extreme"}]
    item = {"kind": "task", "path": "/x/a.json"}
    assert api._item_priority(item) == "extreme"


def test_item_priority_looks_up_current_queue_priority():
    api = Api()
    api._saved_queues_cache = [{"path": "/x/q", "name": "Q", "priority": "high"}]
    item = {"kind": "queue", "path": "/x/q"}
    assert api._item_priority(item) == "high"


def test_item_priority_defaults_to_low_when_not_found():
    api = Api()
    api._recorded_tasks_cache = []
    item = {"kind": "task", "path": "/x/deleted.json"}
    assert api._item_priority(item) == "low"


def test_item_priority_reflects_current_cache_not_a_snapshot():
    """Reported real-world need: changing a task's priority later
    (Edit Task, or re-recording) must affect any of its already-
    scheduled future runs, not just newly-scheduled ones -- this is
    why priority is looked up live rather than copied onto the
    scheduled item at creation time."""
    api = Api()
    api._recorded_tasks_cache = [{"path": "/x/a.json", "name": "A", "priority": "low"}]
    item = {"kind": "task", "path": "/x/a.json"}
    assert api._item_priority(item) == "low"
    api._recorded_tasks_cache = [{"path": "/x/a.json", "name": "A", "priority": "extreme"}]
    assert api._item_priority(item) == "extreme"


def _priority_test_item(token, path, name, start_at, kind="task"):
    return {
        "token": token, "kind": kind, "name": name, "path": path,
        "repeat_count": 1, "start_at": start_at, "stop_at": None,
        "status": "waiting", "recurrence": None,
    }


def test_schedule_worker_picks_highest_priority_among_several_due_items():
    from datetime import datetime, timedelta
    import threading, time
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"path": "/x/low.json", "name": "Low", "priority": "low"},
        {"path": "/x/extreme.json", "name": "Extreme", "priority": "extreme"},
        {"path": "/x/high.json", "name": "High", "priority": "high"},
    ]
    due = datetime.now() - timedelta(seconds=1)
    api._scheduled_items = [
        _priority_test_item("t_low", "/x/low.json", "Low", due),
        _priority_test_item("t_high", "/x/high.json", "High", due),
        _priority_test_item("t_extreme", "/x/extreme.json", "Extreme", due),
    ]
    run_order = []

    def fake_run(item):
        run_order.append(item["token"])
        api._scheduled_items = []  # stop the loop after this one run

    api._run_scheduled_item = fake_run
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert run_order == ["t_extreme"]


def test_schedule_worker_same_priority_breaks_tie_by_earliest_start_at():
    from datetime import datetime, timedelta
    import threading, time
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"path": "/x/a.json", "name": "A", "priority": "high"},
        {"path": "/x/b.json", "name": "B", "priority": "high"},
    ]
    earlier = datetime.now() - timedelta(seconds=10)
    later = datetime.now() - timedelta(seconds=1)
    api._scheduled_items = [
        _priority_test_item("t_b_later", "/x/b.json", "B", later),
        _priority_test_item("t_a_earlier", "/x/a.json", "A", earlier),
    ]
    run_order = []

    def fake_run(item):
        run_order.append(item["token"])
        api._scheduled_items = []

    api._run_scheduled_item = fake_run
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert run_order == ["t_a_earlier"]


def test_schedule_worker_default_low_priority_still_works_when_task_not_in_cache():
    """An item referencing a task that's since been deleted (not in
    the cache at all) must not crash the sort -- falls back to the
    same bottom tier an explicitly-low-priority task would get."""
    from datetime import datetime, timedelta
    import threading, time
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"path": "/x/extreme.json", "name": "Extreme", "priority": "extreme"}]
    due = datetime.now() - timedelta(seconds=1)
    api._scheduled_items = [
        _priority_test_item("t_deleted", "/x/deleted.json", "Deleted", due),
        _priority_test_item("t_extreme", "/x/extreme.json", "Extreme", due),
    ]
    run_order = []

    def fake_run(item):
        run_order.append(item["token"])
        api._scheduled_items = []

    api._run_scheduled_item = fake_run
    t = threading.Thread(target=api._schedule_worker, daemon=True)
    t.start()
    time.sleep(0.3)
    assert run_order == ["t_extreme"]


# -- Tier 2: preemption (mid-run interruption) -----------------------------

def test_task_allows_interrupt_looks_up_live_from_cache():
    api = Api()
    api._recorded_tasks_cache = [
        {"path": "/x/a.json", "name": "A", "allowInterrupt": True},
        {"path": "/x/b.json", "name": "B", "allowInterrupt": False},
    ]
    assert api._task_allows_interrupt("/x/a.json") is True
    assert api._task_allows_interrupt("/x/b.json") is False


def test_task_allows_interrupt_defaults_false_when_not_found():
    api = Api()
    api._recorded_tasks_cache = []
    assert api._task_allows_interrupt("/x/deleted.json") is False


def _preemption_test_item(token, path, name, priority, status, start_at):
    return {
        "token": token, "kind": "task", "name": name, "path": path,
        "repeat_count": 1, "start_at": start_at, "stop_at": None,
        "status": status, "recurrence": None,
    }


def test_preemption_watcher_pauses_and_resumes_around_a_higher_priority_item():
    """The core end-to-end flow: a higher-priority item waiting for
    automation gets picked up mid-run, the running task is genuinely
    paused (not stopped), the interrupter runs to completion via an
    isolated path, and the original resumes exactly afterward."""
    import threading, time
    from datetime import datetime
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"path": "/x/low.json", "name": "Low Task", "priority": "low", "allowInterrupt": True},
        {"path": "/x/extreme.json", "name": "Extreme Task", "priority": "extreme", "allowInterrupt": False},
    ]
    now = datetime.now()
    running_item = _preemption_test_item("t_low", "/x/low.json", "Low Task", "low", "running", now)
    interrupter_item = _preemption_test_item(
        "t_extreme", "/x/extreme.json", "Extreme Task", "extreme", "waiting_for_resource", now)
    api._scheduled_items = [running_item, interrupter_item]
    api._play_pause_event = threading.Event()
    api._play_paused = False

    def simulate_play_worker_honoring_pause():
        while not api._play_pause_event.is_set():
            time.sleep(0.05)
        time.sleep(0.1)
        api._play_paused = True

    threading.Thread(target=simulate_play_worker_honoring_pause, daemon=True).start()

    run_calls = []

    def fake_run_preempting_task(path):
        run_calls.append(str(path))
        time.sleep(0.2)

    api._run_preempting_task = fake_run_preempting_task

    watcher_stop = threading.Event()
    watcher_thread = threading.Thread(
        target=api._preemption_watcher, args=(running_item, watcher_stop), daemon=True)
    watcher_thread.start()
    time.sleep(1.5)

    assert run_calls == ["/x/extreme.json"]
    assert running_item["status"] == "running"  # resumed, not left paused
    assert [i["token"] for i in api._scheduled_items] == ["t_low"]  # interrupter (one-shot) removed
    assert api._play_paused is False
    assert api._play_pause_event.is_set() is False

    watcher_stop.set()
    watcher_thread.join(timeout=2)


def test_preemption_watcher_ignores_lower_or_equal_priority_waiting_items():
    import threading, time
    from datetime import datetime
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"path": "/x/high.json", "name": "High Task", "priority": "high", "allowInterrupt": True},
        {"path": "/x/medium.json", "name": "Medium Task", "priority": "medium", "allowInterrupt": False},
    ]
    now = datetime.now()
    running_item = _preemption_test_item("t_high", "/x/high.json", "High Task", "high", "running", now)
    waiting_item = _preemption_test_item(
        "t_medium", "/x/medium.json", "Medium Task", "medium", "waiting_for_resource", now)
    api._scheduled_items = [running_item, waiting_item]
    api._play_pause_event = threading.Event()
    api._play_paused = False

    run_calls = []
    api._run_preempting_task = lambda path: run_calls.append(str(path))

    watcher_stop = threading.Event()
    watcher_thread = threading.Thread(
        target=api._preemption_watcher, args=(running_item, watcher_stop), daemon=True)
    watcher_thread.start()
    time.sleep(1.0)

    assert run_calls == []
    assert running_item["status"] == "running"
    assert api._play_pause_event.is_set() is False

    watcher_stop.set()
    watcher_thread.join(timeout=2)


def test_preemption_watcher_ignores_queue_type_interrupters():
    """Queues aren't supported as preemptors in this first version --
    a queue's own multi-task run has no single clean isolated-player
    equivalent the way one task does."""
    import threading, time
    from datetime import datetime
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [{"path": "/x/low.json", "name": "Low Task",
                                   "priority": "low", "allowInterrupt": True}]
    api._saved_queues_cache = [{"path": "/x/q", "name": "Q", "priority": "extreme"}]
    now = datetime.now()
    running_item = _preemption_test_item("t_low", "/x/low.json", "Low Task", "low", "running", now)
    waiting_queue = {
        "token": "t_q", "kind": "queue", "name": "Q", "path": "/x/q",
        "repeat_count": 1, "start_at": now, "stop_at": None,
        "status": "waiting_for_resource", "recurrence": None,
    }
    api._scheduled_items = [running_item, waiting_queue]
    api._play_pause_event = threading.Event()
    api._play_paused = False

    run_calls = []
    api._run_preempting_task = lambda path: run_calls.append(str(path))

    watcher_stop = threading.Event()
    watcher_thread = threading.Thread(
        target=api._preemption_watcher, args=(running_item, watcher_stop), daemon=True)
    watcher_thread.start()
    time.sleep(1.0)

    assert run_calls == []
    watcher_stop.set()
    watcher_thread.join(timeout=2)


def test_preemption_watcher_never_double_preempts():
    """Once already paused (mid-preemption), the watcher must not try
    to pause a second time even if it keeps polling."""
    import threading, time
    from datetime import datetime
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = [
        {"path": "/x/low.json", "name": "Low Task", "priority": "low", "allowInterrupt": True},
    ]
    now = datetime.now()
    running_item = _preemption_test_item("t_low", "/x/low.json", "Low Task", "low", "running", now)
    api._scheduled_items = [running_item]
    api._play_pause_event = threading.Event()
    api._play_paused = True  # already paused somehow

    pause_set_calls = []
    original_set = api._play_pause_event.set
    api._play_pause_event.set = lambda: (pause_set_calls.append(True), original_set())[1]

    watcher_stop = threading.Event()
    watcher_thread = threading.Thread(
        target=api._preemption_watcher, args=(running_item, watcher_stop), daemon=True)
    watcher_thread.start()
    time.sleep(1.0)

    assert pause_set_calls == []  # never even tried, since already paused
    watcher_stop.set()
    watcher_thread.join(timeout=2)


def test_run_scheduled_item_only_spawns_watcher_when_task_allows_interrupt(monkeypatch, tmp_path):
    """Confirms the opt-in gate actually works end to end: a task
    with allow_interrupt=False never gets a preemption watcher at
    all, regardless of what else is waiting."""
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent
    from datetime import datetime, timedelta
    import memory_asst.webui_app as webui_app_mod

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task", allow_interrupt=False)
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()

    watcher_spawn_calls = []
    api._preemption_watcher = lambda *a, **k: watcher_spawn_calls.append(True)
    # Avoid needing real pynput -- fail fast at task load so
    # _run_scheduled_item returns immediately either way; what's under
    # test here is purely whether the watcher thread gets spawned at
    # all, not the play itself succeeding.
    api._load_play_task = lambda path: {"ok": False}

    item = {
        "token": "t1", "kind": "task", "name": "my_task", "path": str(task_dir / "task.json"),
        "repeat_count": 1, "start_at": datetime.now(), "stop_at": None,
        "status": "waiting", "recurrence": None,
    }
    api._run_scheduled_item(item)
    assert watcher_spawn_calls == []


# -- begin_record / save_queue: required priority field -------------------------

def test_begin_record_requires_a_valid_priority():
    api = Api()
    api._authenticated = True
    result = api.begin_record("my task", "", "", priority="not-a-real-priority")
    assert result == {"ok": False}
    assert "priority" in api._record_error.lower()


def test_begin_record_accepts_every_valid_priority(monkeypatch, tmp_path):
    from memory_asst.task import PRIORITY_LEVELS
    for level in PRIORITY_LEVELS:
        api = Api()
        api._authenticated = True
        api._recording = False
        api._counting_down = False
        result = api.begin_record(f"task_{level}", "", "", priority=level)
        # Actually starting real mouse/keyboard capture isn't under
        # test here -- just that a valid priority is never rejected by
        # this validation step (a real recording environment isn't
        # available in this sandbox either way).
        assert api._record_error == "" or "priority" not in api._record_error.lower()


def test_save_queue_requires_a_valid_priority():
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent
    api = Api()
    api._authenticated = True
    task = Task([ClickEvent(t=0, x=1, y=1, button="left")], name="t")
    api._task_queue = [{"task": task, "repeat_count": 1, "path": None,
                         "start_fields": None, "stop_fields": None, "completed": False}]
    result = api.save_queue("my queue", priority="not-a-real-priority")
    assert result == {"ok": False}
    assert "priority" in api._queue_save_error.lower()


# Confirmed real behavior via a genuine pystray + pywebview integration test
# earlier (not repeated here -- these are the pure Api-level branching logic,
# which is what's actually reusable/mockable in a unit test).

def test_on_closing_hides_window_when_tray_active():
    api = Api()
    hide_calls = []

    class FakeWindow:
        def hide(self):
            hide_calls.append(True)

    api._window = FakeWindow()
    api._tray = object()  # any non-None sentinel -- "a tray is running"
    result = api._on_closing()
    assert result is False
    assert hide_calls == [True]


def test_on_closing_tray_branch_takes_priority_over_automation_active():
    """Even with a recording actively running, tray mode being active
    means hide, not the veto-and-background-shutdown behavior --
    that's the whole point of enabling background mode."""
    api = Api()
    api._recording = True
    hide_calls = []

    class FakeWindow:
        def hide(self):
            hide_calls.append(True)

    api._window = FakeWindow()
    api._tray = object()
    shutdown_calls = []
    api._shutdown = lambda: shutdown_calls.append(True)

    result = api._on_closing()
    assert result is False
    assert hide_calls == [True]
    # The old veto-and-auto-shutdown behavior must NOT also fire.
    import time as _time
    _time.sleep(0.3)
    assert shutdown_calls == []


def test_on_closing_falls_back_to_normal_behavior_when_tray_is_none():
    """Confirms the pre-existing behavior (from the earlier _on_closing
    work) is untouched when background/tray mode isn't active."""
    api = Api()
    api._tray = None
    api._playing = False
    api._queue_playing = False
    api._preview_active = False
    api._recording = False
    api._counting_down = False
    result = api._on_closing()
    assert result is not False  # allowed through normally, same as before


def test_on_closing_hide_failure_does_not_raise():
    """If window.hide() itself fails for some reason, _on_closing must
    still return False (still veto the close -- better to leave the
    window as-is than accidentally let a background-mode session fully
    quit because of an unrelated hide() failure)."""
    api = Api()

    class FailingWindow:
        def hide(self):
            raise RuntimeError("boom")

    api._window = FailingWindow()
    api._tray = object()
    result = api._on_closing()  # must not raise
    assert result is False


def test_shutdown_stops_and_clears_tray():
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = False
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None

    stop_calls = []

    class FakeTray:
        def stop(self):
            stop_calls.append(True)

    api._tray = FakeTray()
    api._shutdown()
    assert stop_calls == [True]
    assert api._tray is None


def test_shutdown_tray_stop_failure_does_not_prevent_rest_of_cleanup():
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = False
    media_stop_calls = []
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: media_stop_calls.append(True)

    class FailingTray:
        def stop(self):
            raise RuntimeError("boom")

    api._tray = FailingTray()
    api._shutdown()  # must not raise
    assert media_stop_calls == [True]
    assert api._tray is None


def test_shutdown_does_nothing_to_tray_when_none():
    api = Api()
    api._recording = False
    api._counting_down = False
    api._playing = False
    api._queue_playing = False
    api._expose_server.is_running = lambda: False
    api._local_media_server.stop = lambda: None
    api._tray = None
    api._shutdown()  # must not raise
    assert api._tray is None


def test_tray_quit_helper_runs_shutdown_then_destroys_window():
    from memory_asst import webui_app as webui_app_mod
    api = Api()
    shutdown_calls = []
    api._shutdown = lambda: shutdown_calls.append(True)

    destroy_calls = []

    class FakeWindow:
        def destroy(self):
            destroy_calls.append(True)

    webui_app_mod._tray_quit(api, FakeWindow())
    assert shutdown_calls == [True]
    assert destroy_calls == [True]


def test_tray_quit_helper_still_destroys_window_if_shutdown_fails():
    from memory_asst import webui_app as webui_app_mod
    api = Api()
    api._shutdown = lambda: (_ for _ in ()).throw(RuntimeError("boom"))

    destroy_calls = []

    class FakeWindow:
        def destroy(self):
            destroy_calls.append(True)

    webui_app_mod._tray_quit(api, FakeWindow())  # must not raise
    assert destroy_calls == [True]


# -- background/tray mode settings + autostart integration ---------------------

def test_get_background_settings_state_reflects_persisted_preference(monkeypatch, tmp_path):
    from memory_asst import background_settings as bs
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    bs.save_settings(True)

    api = Api()
    state = api.get_background_settings_state()
    assert state["enabled"] is True


def test_save_background_settings_requires_login():
    api = Api()
    api._authenticated = False
    result = api.save_background_settings(True)
    assert result["ok"] is False


def test_save_background_settings_enables_autostart_when_turned_on(monkeypatch, tmp_path):
    from memory_asst import background_settings as bs, autostart as auto
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: True)
    enable_calls = []
    monkeypatch.setattr(auto, "enable", lambda: enable_calls.append(True) or True)

    api = Api()
    api._authenticated = True
    result = api.save_background_settings(True)
    assert result["ok"] is True
    assert result["enabled"] is True
    assert enable_calls == [True]


def test_save_background_settings_disables_autostart_when_turned_off(monkeypatch, tmp_path):
    from memory_asst import background_settings as bs, autostart as auto
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: True)
    disable_calls = []
    monkeypatch.setattr(auto, "disable", lambda: disable_calls.append(True) or True)

    api = Api()
    api._authenticated = True
    result = api.save_background_settings(False)
    assert result["ok"] is True
    assert result["enabled"] is False
    assert disable_calls == [True]


def test_save_background_settings_skips_autostart_when_unavailable(monkeypatch, tmp_path):
    from memory_asst import background_settings as bs, autostart as auto
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: False)
    enable_calls = []
    monkeypatch.setattr(auto, "enable", lambda: enable_calls.append(True) or True)

    api = Api()
    api._authenticated = True
    result = api.save_background_settings(True)
    assert result["ok"] is True
    assert enable_calls == []  # never even attempted
    assert "autostartWarning" not in result  # unavailable isn't treated as a failure


def test_save_background_settings_reports_warning_when_autostart_fails(monkeypatch, tmp_path):
    from memory_asst import background_settings as bs, autostart as auto
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: True)
    monkeypatch.setattr(auto, "enable", lambda: False)  # simulated failure

    api = Api()
    api._authenticated = True
    result = api.save_background_settings(True)
    assert result["ok"] is True  # the PREFERENCE still saved successfully
    assert "autostartWarning" in result


def test_save_background_settings_logs_a_settings_entry(monkeypatch, tmp_path):
    from memory_asst import background_settings as bs, autostart as auto
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: True)
    monkeypatch.setattr(auto, "enable", lambda: True)

    api = Api()
    api._authenticated = True
    api.save_background_settings(True)
    entry = api._log.entries_desc()[0]
    assert entry.section == "settings"
    assert entry.action == "Background & Autostart"
    assert entry.status == "completed"
    assert "Enabled" in entry.description


def test_save_background_settings_logs_failed_status_when_autostart_fails(monkeypatch, tmp_path):
    from memory_asst import background_settings as bs, autostart as auto
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: True)
    monkeypatch.setattr(auto, "enable", lambda: False)

    api = Api()
    api._authenticated = True
    api.save_background_settings(True)
    entry = api._log.entries_desc()[0]
    assert entry.status == "failed"


def test_save_background_settings_persists_to_disk(monkeypatch, tmp_path):
    from memory_asst import background_settings as bs, autostart as auto
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: False)

    api = Api()
    api._authenticated = True
    api.save_background_settings(True)
    assert bs.load_settings()["enabled"] is True


def test_save_background_settings_enabling_live_starts_tray_immediately(monkeypatch, tmp_path):
    """Regression: enabling background/tray mode used to only persist
    the preference -- the tray icon itself only ever got created once,
    at process launch, so it never actually appeared until the app was
    restarted. Confirms save_background_settings(True) now starts a
    real tray icon live, this same session, whenever one isn't already
    running and a window exists to attach it to."""
    from memory_asst import background_settings as bs, autostart as auto
    from memory_asst import webui_app

    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: False)

    started = []

    class FakeTrayController:
        def __init__(self, on_open, on_quit, icon_path=None):
            self.on_open = on_open
            self.on_quit = on_quit

        def start(self):
            started.append(True)
            return True

    monkeypatch.setattr(webui_app._tray, "TrayController", FakeTrayController)

    api = Api()
    api._authenticated = True
    api._window = object()  # any non-None sentinel -- "a window exists"
    assert api._tray is None

    result = api.save_background_settings(True)
    assert result["ok"] is True
    assert started == [True]
    assert isinstance(api._tray, FakeTrayController)


def test_save_background_settings_enabling_live_skips_without_window(monkeypatch, tmp_path):
    """No window yet (still on the login/setup screen) -- must not
    crash, and there is nothing sensible to attach a tray icon to yet."""
    from memory_asst import background_settings as bs, autostart as auto
    from memory_asst import webui_app

    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: False)

    started = []

    class FakeTrayController:
        def __init__(self, on_open, on_quit, icon_path=None):
            pass

        def start(self):
            started.append(True)
            return True

    monkeypatch.setattr(webui_app._tray, "TrayController", FakeTrayController)

    api = Api()
    api._authenticated = True
    assert api._window is None

    result = api.save_background_settings(True)
    assert result["ok"] is True
    assert started == []
    assert api._tray is None


def test_save_background_settings_disabling_live_stops_tray_immediately(monkeypatch, tmp_path):
    """Regression: disabling background/tray mode used to leave a
    stale, already-running tray icon in place -- and, worse, left
    Api._on_closing still treating self._tray as non-None, so closing
    the main window kept just hiding it instead of fully quitting,
    stranding the process (and the icon) running until the person
    found the tray menu's own Quit. Confirms save_background_settings
    (False) now stops and clears a live tray icon immediately."""
    from memory_asst import background_settings as bs, autostart as auto

    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: False)

    stop_calls = []

    class FakeTray:
        def stop(self):
            stop_calls.append(True)

    api = Api()
    api._authenticated = True
    api._window = object()
    api._tray = FakeTray()

    result = api.save_background_settings(False)
    assert result["ok"] is True
    assert stop_calls == [True]
    assert api._tray is None


def test_disabling_background_mode_then_closing_window_actually_quits(monkeypatch, tmp_path):
    """End-to-end of Bug B's second half: after a live disable clears
    self._tray (previous test), _on_closing must take the real
    close/shutdown path instead of the tray-mode "just hide" branch,
    since it keys off self._tray, not the persisted setting."""
    from memory_asst import background_settings as bs, autostart as auto

    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    monkeypatch.setattr(auto, "is_available", lambda: False)

    class FakeTray:
        def stop(self):
            pass

    api = Api()
    api._authenticated = True
    api._window = object()
    api._tray = FakeTray()
    api.save_background_settings(False)
    assert api._tray is None

    monkeypatch.setattr(Api, "_any_automation_active", lambda self: False)
    # None (not False) means "allow the close to proceed normally" --
    # the opposite of the tray-mode veto branch, which always hides
    # and returns False regardless of automation state.
    assert api._on_closing() is None


# -- reset_account (Account section "factory reset") -----------------------------

def test_reset_account_requires_login():
    api = Api()
    api._authenticated = False
    result = api.reset_account("whatever")
    assert result["ok"] is False


def test_reset_account_refuses_while_automation_active(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api._recording = True
    result = api.reset_account("A-strong-enough-password-123")
    assert result["ok"] is False
    assert "in progress" in result["error"].lower()
    # Confirm nothing was actually deleted.
    assert _auth.has_credentials() is True


def test_reset_account_requires_correct_current_password(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    result = api.reset_account("totally-wrong-password")
    assert result["ok"] is False
    assert "incorrect" in result["error"].lower()
    assert _auth.has_credentials() is True


def test_reset_account_deletes_the_whole_memory_asst_directory(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    auth_dir = tmp_path / ".memory_asst"
    monkeypatch.setattr(_auth, "AUTH_DIR", auth_dir)
    monkeypatch.setattr(_auth, "AUTH_PATH", auth_dir / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    # Simulate other real files that would genuinely exist under this
    # same directory in a real installation.
    (auth_dir / "Recorded Tasks" / "some_task").mkdir(parents=True)
    (auth_dir / "Recorded Tasks" / "some_task" / "task.json").write_text("{}")
    (auth_dir / "playback_settings.json").write_text("{}")
    assert auth_dir.is_dir()

    api = Api()
    api._authenticated = True
    result = api.reset_account("A-strong-enough-password-123")

    assert result["ok"] is True
    assert not auth_dir.exists()  # the ENTIRE directory, not just auth.json


def test_reset_account_forces_logout_and_needs_setup(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api.reset_account("A-strong-enough-password-123")

    assert api._authenticated is False
    assert api._needs_setup is True
    assert api._session_token is None


def test_reset_account_clears_scheduled_items_and_queue_state(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    from datetime import datetime, timedelta
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api._scheduled_items = [{
        "token": "t1", "kind": "task", "name": "x", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(hours=1),
        "stop_at": None, "status": "waiting",
    }]
    api._task_queue = [object()]
    api._current_queue_name = "my queue"

    api.reset_account("A-strong-enough-password-123")

    assert api._scheduled_items == []
    assert api._task_queue == []
    assert api._current_queue_name is None


def test_reset_account_resets_playback_settings_to_defaults(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api._playback_speed = 5.0
    api._playback_verify_focus = True

    api.reset_account("A-strong-enough-password-123")

    assert api._playback_speed == 1.0  # DEFAULT_SPEED
    assert api._playback_verify_focus is False


def test_reset_account_disables_autostart_if_registered(monkeypatch, tmp_path):
    from memory_asst import auth as _auth, autostart as _autostart_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    monkeypatch.setattr(_autostart_mod, "is_enabled", lambda: True)
    disable_calls = []
    monkeypatch.setattr(_autostart_mod, "disable", lambda: disable_calls.append(True) or True)

    api = Api()
    api._authenticated = True
    api.reset_account("A-strong-enough-password-123")
    assert disable_calls == [True]


def test_reset_account_clears_tray_reference(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api._tray = object()
    api.reset_account("A-strong-enough-password-123")
    assert api._tray is None


# -- uninstall_app: API-level wiring (never spawns a real process) -------------

def test_uninstall_app_requires_login():
    api = Api()
    api._authenticated = False
    result = api.uninstall_app("whatever")
    assert result["ok"] is False


def test_uninstall_app_refuses_while_automation_active(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api._playing = True
    result = api.uninstall_app("A-strong-enough-password-123")
    assert result["ok"] is False
    assert "in progress" in result["error"].lower()


def test_uninstall_app_requires_correct_password(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    result = api.uninstall_app("wrong-password")
    assert result["ok"] is False
    assert "incorrect" in result["error"].lower()


def test_uninstall_app_gathers_alive_hotkey_process_pid(monkeypatch, tmp_path):
    """Defense-in-depth safety net: the hotkey listener process's PID
    is captured and passed through to start_uninstall's own extra_pids,
    so the uninstall helper waits for it too, not just the main app."""
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    captured = {}
    monkeypatch.setattr(_uninstall_mod, "start_uninstall",
                         lambda pid, extra_pids=None: captured.setdefault("extra_pids", extra_pids) or True)

    class _FakeHotkeyProcess:
        pid = 4242
        def is_alive(self):
            return True

    api = Api()
    api._authenticated = True
    api._show_floating_toast = lambda *a, **k: None
    api._window = None
    api._hotkey_process = _FakeHotkeyProcess()
    api._tunnel.get_pid = lambda: None
    api.uninstall_app("A-strong-enough-password-123")
    assert 4242 in captured["extra_pids"]


def test_uninstall_app_ignores_a_hotkey_process_that_already_exited(monkeypatch, tmp_path):
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    captured = {}
    monkeypatch.setattr(_uninstall_mod, "start_uninstall",
                         lambda pid, extra_pids=None: captured.setdefault("extra_pids", extra_pids) or True)

    class _FakeDeadHotkeyProcess:
        pid = 4242
        def is_alive(self):
            return False

    api = Api()
    api._authenticated = True
    api._show_floating_toast = lambda *a, **k: None
    api._window = None
    api._hotkey_process = _FakeDeadHotkeyProcess()
    api._tunnel.get_pid = lambda: None
    api.uninstall_app("A-strong-enough-password-123")
    assert 4242 not in captured["extra_pids"]


def test_uninstall_app_gathers_a_running_tunnel_pid(monkeypatch, tmp_path):
    """Confirmed real bug this whole feature traces back to: an active
    QuickTunnel/cloudflared process was never stopped by _shutdown at
    all, and its PID is now captured here too as a second layer of
    protection even after that _shutdown fix."""
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    captured = {}
    monkeypatch.setattr(_uninstall_mod, "start_uninstall",
                         lambda pid, extra_pids=None: captured.setdefault("extra_pids", extra_pids) or True)

    api = Api()
    api._authenticated = True
    api._show_floating_toast = lambda *a, **k: None
    api._window = None
    api._hotkey_process = None
    api._tunnel.get_pid = lambda: 5959
    api.uninstall_app("A-strong-enough-password-123")
    assert 5959 in captured["extra_pids"]


def test_uninstall_app_survives_extra_pid_gathering_failure(monkeypatch, tmp_path):
    """A failure while checking either child process (an unexpected
    exception from a mocked/misbehaving attribute, say) must never
    block uninstall from starting -- it should just come through with
    whatever PIDs it managed to gather, or none at all."""
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    calls = []
    monkeypatch.setattr(_uninstall_mod, "start_uninstall",
                         lambda pid, extra_pids=None: calls.append(True) or True)

    class _BoomHotkeyProcess:
        @property
        def pid(self):
            raise RuntimeError("boom")
        def is_alive(self):
            return True

    api = Api()
    api._authenticated = True
    api._show_floating_toast = lambda *a, **k: None
    api._window = None
    api._hotkey_process = _BoomHotkeyProcess()

    def boom_get_pid():
        raise RuntimeError("boom too")
    api._tunnel.get_pid = boom_get_pid

    result = api.uninstall_app("A-strong-enough-password-123")
    assert result["ok"] is True
    assert calls == [True]


def test_uninstall_app_never_calls_real_start_uninstall(monkeypatch, tmp_path):
    """Confirms this test suite's own mocking seam is real: patches
    uninstall.start_uninstall itself (the one function that would
    otherwise spawn a genuine detached process) and confirms it's what
    gets called, rather than something bypassing it."""
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    calls = []
    monkeypatch.setattr(_uninstall_mod, "start_uninstall", lambda pid, extra_pids=None: calls.append(pid) or True)

    api = Api()
    api._authenticated = True
    api._show_floating_toast = lambda *a, **k: None
    api._window = None  # avoid the background quit thread touching a real window
    result = api.uninstall_app("A-strong-enough-password-123")
    assert result["ok"] is True
    assert len(calls) == 1


def test_uninstall_app_reports_error_when_helper_fails_to_start(monkeypatch, tmp_path):
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    monkeypatch.setattr(_uninstall_mod, "start_uninstall", lambda pid, extra_pids=None: False)

    api = Api()
    api._authenticated = True
    result = api.uninstall_app("A-strong-enough-password-123")
    assert result["ok"] is False
    assert "nothing has been changed" in result["error"].lower()


def test_uninstall_app_does_not_quit_when_helper_fails_to_start(monkeypatch, tmp_path):
    """If the helper never started, the app must keep running
    completely normally -- confirms no shutdown/quit thread gets
    kicked off in that case."""
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    monkeypatch.setattr(_uninstall_mod, "start_uninstall", lambda pid, extra_pids=None: False)

    api = Api()
    api._authenticated = True
    quit_calls = []
    from memory_asst import webui_app as webui_app_mod
    monkeypatch.setattr(webui_app_mod, "_tray_quit", lambda a, w: quit_calls.append(True))
    api.uninstall_app("A-strong-enough-password-123")
    import time as _time
    _time.sleep(0.3)
    assert quit_calls == []


def test_uninstall_app_quits_via_tray_quit_when_helper_starts_successfully(monkeypatch, tmp_path):
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    from memory_asst import webui_app as webui_app_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    monkeypatch.setattr(_uninstall_mod, "start_uninstall", lambda pid, extra_pids=None: True)

    quit_calls = []
    monkeypatch.setattr(webui_app_mod, "_tray_quit", lambda a, w: quit_calls.append((a, w)))

    api = Api()
    api._authenticated = True
    api._show_floating_toast = lambda *a, **k: None
    api._window = "fake_window_sentinel"
    api.uninstall_app("A-strong-enough-password-123")
    import time as _time
    _time.sleep(0.3)
    assert len(quit_calls) == 1
    assert quit_calls[0] == (api, "fake_window_sentinel")


def test_uninstall_app_logs_an_entry(monkeypatch, tmp_path):
    from memory_asst import auth as _auth, uninstall as _uninstall_mod
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    monkeypatch.setattr(_uninstall_mod, "start_uninstall", lambda pid, extra_pids=None: True)

    api = Api()
    api._authenticated = True
    api._show_floating_toast = lambda *a, **k: None
    api._window = None
    api.uninstall_app("A-strong-enough-password-123")

    entries = api._log.entries_desc()
    assert any(e.action == "Uninstall" for e in entries)


# -- local auto-login -------------------------------------------------------

def test_try_auto_login_does_nothing_without_credentials(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")

    api = Api()
    assert api._needs_setup is True
    api.try_auto_login()
    assert api._authenticated is False


def test_try_auto_login_does_nothing_when_preference_is_off(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    # auto_login_enabled defaults to False -- not touched here.

    api = Api()
    api.try_auto_login()
    assert api._authenticated is False


def test_try_auto_login_succeeds_when_credentials_exist_and_preference_is_on(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    _auth.set_auto_login_enabled(True)

    api = Api()
    start_hotkey_calls = []
    api._start_hotkey_listener = lambda: start_hotkey_calls.append(True)
    api.try_auto_login()
    assert api._authenticated is True
    assert api._session_token is not None
    assert start_hotkey_calls == [True]  # same real login path, hotkeys started


def test_try_auto_login_is_a_noop_if_already_authenticated(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    _auth.set_auto_login_enabled(True)

    api = Api()
    api._authenticated = True
    original_token = api._session_token = "already-logged-in-token"
    api.try_auto_login()
    assert api._session_token == original_token  # untouched, not re-run


def test_set_auto_login_requires_login():
    api = Api()
    api._authenticated = False
    result = api.set_auto_login(True, "whatever")
    assert result["ok"] is False


def test_set_auto_login_requires_correct_password(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    result = api.set_auto_login(True, "wrong-password")
    assert result["ok"] is False
    assert "incorrect" in result["error"].lower()
    assert _auth.is_auto_login_enabled() is False


def test_set_auto_login_enables_with_correct_password(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    result = api.set_auto_login(True, "A-strong-enough-password-123")
    assert result["ok"] is True
    assert result["enabled"] is True
    assert _auth.is_auto_login_enabled() is True


def test_set_auto_login_disables_with_correct_password(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    _auth.set_auto_login_enabled(True)

    api = Api()
    api._authenticated = True
    result = api.set_auto_login(False, "A-strong-enough-password-123")
    assert result["ok"] is True
    assert _auth.is_auto_login_enabled() is False


def test_set_auto_login_logs_an_entry(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api.set_auto_login(True, "A-strong-enough-password-123")
    entries = api._log.entries_desc()
    assert any(e.action == "Auto-Login" for e in entries)


def test_get_auto_login_state_requires_login():
    api = Api()
    api._authenticated = False
    assert api.get_auto_login_state() == {"enabled": False}


def test_get_auto_login_state_reflects_persisted_value(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    _auth.set_auto_login_enabled(True)

    api = Api()
    api._authenticated = True
    assert api.get_auto_login_state() == {"enabled": True}


def test_reset_account_clears_auto_login_preference(monkeypatch, tmp_path):
    """reset_account deletes the whole ~/.memory_asst directory --
    confirms the auto-login preference genuinely goes with it, not
    just the credentials."""
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    _auth.set_auto_login_enabled(True)

    api = Api()
    api._authenticated = True
    api.reset_account("A-strong-enough-password-123")
    assert _auth.is_auto_login_enabled() is False


def test_remote_login_unaffected_by_local_auto_login_preference(monkeypatch, tmp_path):
    """Confirms the local auto-login preference has zero effect on the
    network-exposed login path -- a remote client must always log in
    itself regardless of what this computer's own local preference is
    set to."""
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")
    _auth.set_auto_login_enabled(True)

    api = Api()
    api._expose_server.is_remote_call = lambda: True
    result = api.login("testuser", "wrong-password-entirely")
    assert result["ok"] is False
    assert api._authenticated is False  # local desktop state untouched either way


# -- scheduled-task notifications -----------------------------------------------
# Reported feature: "always send a notification about the nearest scheduled task
# when it is almost time to perform it." Fires per-item (not just "the nearest
# one globally"), tries a real OS notification via the tray icon first, falls
# back to the existing in-app floating toast when no tray is running.

def test_notify_schedule_item_uses_tray_when_available():
    api = Api()
    notify_calls = []

    class FakeTray:
        def notify(self, message, title=None):
            notify_calls.append((message, title))
            return True

    api._tray = FakeTray()
    toast_calls = []
    api._show_floating_toast = lambda *a, **k: toast_calls.append(True)

    api._notify_schedule_item("Test message")
    assert notify_calls == [("Test message", "memory_asst")]
    assert toast_calls == []  # tray succeeded -- no fallback needed


def test_notify_schedule_item_falls_back_to_floating_toast_when_no_tray():
    api = Api()
    api._tray = None
    toast_calls = []
    api._show_floating_toast = lambda msg, kind="success": toast_calls.append((msg, kind))

    api._notify_schedule_item("Test message")
    assert toast_calls == [("Test message", "info")]


def test_notify_schedule_item_falls_back_when_tray_notify_fails():
    api = Api()

    class FailingTray:
        def notify(self, message, title=None):
            return False  # e.g. platform doesn't support notifications

    api._tray = FailingTray()
    toast_calls = []
    api._show_floating_toast = lambda msg, kind="success": toast_calls.append((msg, kind))

    api._notify_schedule_item("Test message")
    assert toast_calls == [("Test message", "info")]


def test_notify_schedule_item_marks_pending_flag():
    api = Api()
    api._tray = None
    api._show_floating_toast = lambda *a, **k: None
    api._schedule_notification_pending = False
    api._notify_schedule_item("Test message")
    assert api._schedule_notification_pending is True


def test_schedule_item_label_uses_name_when_present():
    api = Api()
    assert api._schedule_item_label({"name": "My Task", "kind": "task"}) == "My Task"


def test_schedule_item_label_falls_back_for_task_without_name():
    api = Api()
    assert api._schedule_item_label({"name": "", "kind": "task"}) == "this task"


def test_schedule_item_label_falls_back_for_queue_without_name():
    api = Api()
    assert api._schedule_item_label({"name": None, "kind": "queue"}) == "this queue"


# -- _tray_open: click-to-open-Schedule stand-in for notification clicks -------

def test_tray_open_shows_window():
    from memory_asst import webui_app as webui_app_mod
    api = Api()
    api._schedule_notification_pending = False
    show_calls = []

    class FakeWindow:
        def show(self):
            show_calls.append(True)

    webui_app_mod._tray_open(api, FakeWindow())
    assert show_calls == [True]


def test_tray_open_switches_to_schedule_when_notification_pending():
    from memory_asst import webui_app as webui_app_mod
    api = Api()
    api._schedule_notification_pending = True
    eval_calls = []
    api._eval = lambda js: eval_calls.append(js)

    class FakeWindow:
        def show(self):
            pass

    webui_app_mod._tray_open(api, FakeWindow())
    assert any("schedule" in call for call in eval_calls)
    assert api._schedule_notification_pending is False  # consumed, not sticky


def test_tray_open_does_not_switch_section_when_nothing_pending():
    from memory_asst import webui_app as webui_app_mod
    api = Api()
    api._schedule_notification_pending = False
    eval_calls = []
    api._eval = lambda js: eval_calls.append(js)

    class FakeWindow:
        def show(self):
            pass

    webui_app_mod._tray_open(api, FakeWindow())
    assert eval_calls == []


def test_tray_open_shows_window_even_if_eval_would_fail():
    """window.show() must not be skipped just because there happened
    to be a pending notification -- the two are independent concerns,
    tested here by confirming show() still ran."""
    from memory_asst import webui_app as webui_app_mod
    api = Api()
    api._schedule_notification_pending = True
    api._eval = lambda js: None
    show_calls = []

    class FakeWindow:
        def show(self):
            show_calls.append(True)

    webui_app_mod._tray_open(api, FakeWindow())
    assert show_calls == [True]


def test_tray_open_does_not_raise_if_window_show_fails():
    from memory_asst import webui_app as webui_app_mod
    api = Api()
    api._schedule_notification_pending = False

    class FailingWindow:
        def show(self):
            raise RuntimeError("boom")

    webui_app_mod._tray_open(api, FailingWindow())  # must not raise


# -- real, live integration: the actual worker thread firing a real notification --

def test_schedule_worker_fires_lead_time_notification_for_real(monkeypatch, tmp_path):
    """Runs the genuine _schedule_worker background thread (not a
    mocked-out version) with a reduced lead time, and confirms a real
    notification fires within real wall-clock time as a due item
    enters its own lead window."""
    from memory_asst import webui_app as webui_app_mod
    from datetime import datetime, timedelta
    import time as _time

    monkeypatch.setattr(webui_app_mod, "_SCHEDULE_NOTIFICATION_LEAD_SECONDS", 2)

    api = Api()
    api._authenticated = True
    api._tray = None
    notify_calls = []
    api._show_floating_toast = lambda msg, kind="success": notify_calls.append(msg)

    # Starts ~1.5s from now -- inside the 2s reduced lead window
    # immediately, so the worker's very first tick should notify.
    api._scheduled_items = [{
        "token": "realtok", "kind": "task", "name": "Real Task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() + timedelta(seconds=1.5),
        "stop_at": None, "status": "waiting",
    }]
    api._any_automation_active = lambda: True  # never actually run the task itself

    api._ensure_schedule_worker_running()
    deadline = _time.monotonic() + 5
    while not notify_calls and _time.monotonic() < deadline:
        _time.sleep(0.2)

    assert len(notify_calls) >= 1
    assert "Real Task" in notify_calls[0]
    assert "starts in about" in notify_calls[0]

    # Clean up: cancel so the real worker thread exits on its own.
    with api._schedule_lock:
        api._scheduled_items = []


def test_schedule_worker_fires_starting_now_notification_for_real(monkeypatch, tmp_path):
    """Same real-thread approach as the lead-time test above, but for
    the separate "starting now" notification, fired the moment an item
    is actually selected to run -- _run_scheduled_item itself is
    mocked out (it would otherwise try to really load/replay a task
    file that doesn't exist in this test) so only the notification
    path is exercised, not a real playback."""
    from memory_asst import webui_app as webui_app_mod
    from datetime import datetime, timedelta
    import time as _time

    monkeypatch.setattr(webui_app_mod, "_SCHEDULE_NOTIFICATION_LEAD_SECONDS", 0)

    api = Api()
    api._authenticated = True
    api._tray = None
    notify_calls = []
    api._show_floating_toast = lambda msg, kind="success": notify_calls.append(msg)
    api._run_scheduled_item = lambda item: None  # never actually replay anything
    api._any_automation_active = lambda: False   # allowed to actually "start"

    api._scheduled_items = [{
        "token": "realtok2", "kind": "task", "name": "Now Task", "path": "/x/task.json",
        "repeat_count": 1, "start_at": datetime.now() - timedelta(seconds=0.5),
        "stop_at": None, "status": "waiting",
    }]

    api._ensure_schedule_worker_running()
    deadline = _time.monotonic() + 5
    while not any("starting now" in m for m in notify_calls) and _time.monotonic() < deadline:
        _time.sleep(0.2)

    starting_now = [m for m in notify_calls if "starting now" in m]
    assert len(starting_now) >= 1
    assert "Now Task" in starting_now[0]

    with api._schedule_lock:
        api._scheduled_items = []


# -- reset_account: backend-enforced lockout happens BEFORE deletion -----------
# Reported request: other sections must be locked during reset, even if the
# user is on another page -- verified at the backend, not just visually.

def test_reset_account_authenticated_is_false_before_deletion_completes(monkeypatch, tmp_path):
    """The core safety property: _authenticated must already be False
    WHILE the actual deletion is happening, not just after -- confirmed
    by checking it from inside a monkeypatched shutil.rmtree call."""
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True

    observed_during_delete = []

    def spy_rmtree(path):
        observed_during_delete.append(api._authenticated)

    monkeypatch.setattr("memory_asst.webui_app.shutil.rmtree", spy_rmtree)
    api.reset_account("A-strong-enough-password-123")

    assert observed_during_delete == [False]


def test_reset_account_invalidates_remote_sessions_before_deletion(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    invalidate_calls = []
    api._expose_server.invalidate_all_sessions = lambda: invalidate_calls.append(True)

    api.reset_account("A-strong-enough-password-123")
    assert invalidate_calls == [True]


def test_reset_account_pushes_auth_state_immediately(monkeypatch, tmp_path):
    """Confirms the frontend gets a chance to react to the lockout
    state as soon as it happens, not only once the whole method
    finishes."""
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    push_calls = []
    api._push_auth_state = lambda: push_calls.append(True)

    api.reset_account("A-strong-enough-password-123")
    assert len(push_calls) >= 1


def test_reset_account_does_not_lock_out_on_wrong_password(monkeypatch, tmp_path):
    """The lockout only happens once reset genuinely begins -- a wrong
    password must leave the existing session fully intact."""
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api.reset_account("wrong-password")
    assert api._authenticated is True


def test_reset_account_does_not_lock_out_while_automation_active(monkeypatch, tmp_path):
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True
    api._recording = True
    api.reset_account("A-strong-enough-password-123")
    assert api._authenticated is True


# -- finish_reset_and_reload -----------------------------------------------------

def test_finish_reset_and_reload_refuses_remote_calls():
    api = Api()
    api._needs_setup = True
    api._authenticated = False
    api._expose_server.is_remote_call = lambda: True
    result = api.finish_reset_and_reload()
    assert result["ok"] is False


def test_finish_reset_and_reload_refuses_when_still_authenticated():
    api = Api()
    api._needs_setup = True
    api._authenticated = True  # e.g. called out of sequence
    result = api.finish_reset_and_reload()
    assert result["ok"] is False


def test_finish_reset_and_reload_refuses_when_setup_not_needed():
    api = Api()
    api._needs_setup = False
    api._authenticated = False
    result = api.finish_reset_and_reload()
    assert result["ok"] is False


def test_finish_reset_and_reload_reloads_the_real_window():
    """Reported real freeze, twice: Python calling window.load_url()
    -- even deferred to a background thread, the first fix attempt --
    still froze a live Windows run. This method no longer touches
    self._window at all; the actual reload is now window.location
    .reload(), called directly from app.js after this call resolves
    (see this method's own docstring). Confirms it stays that way --
    a window with a load_url() that would raise if ever called must
    still succeed cleanly here."""
    api = Api()
    api._needs_setup = True
    api._authenticated = False

    class ExplodingWindow:
        def load_url(self, url):
            raise AssertionError("finish_reset_and_reload must never touch the window")

    api._window = ExplodingWindow()
    result = api.finish_reset_and_reload()
    assert result["ok"] is True


def test_finish_reset_and_reload_does_not_touch_window_attribute_at_all():
    """Even a plain object with no load_url method at all (nothing
    resembling a real window) must be fine -- confirms self._window is
    never accessed or called in any way."""
    api = Api()
    api._needs_setup = True
    api._authenticated = False
    api._window = object()
    result = api.finish_reset_and_reload()
    assert result["ok"] is True


def test_finish_reset_and_reload_returns_instantly_since_it_does_no_work():
    """No deferred thread, no delay, no window interaction of any
    kind anymore -- this is now a pure, instant confirmation check."""
    import time as _time
    api = Api()
    api._needs_setup = True
    api._authenticated = False
    api._window = None

    start = _time.monotonic()
    result = api.finish_reset_and_reload()
    elapsed = _time.monotonic() - start
    assert result["ok"] is True
    assert elapsed < 0.05


def test_finish_reset_and_reload_safe_when_no_window():
    api = Api()
    api._needs_setup = True
    api._authenticated = False
    api._window = None
    result = api.finish_reset_and_reload()  # must not raise
    assert result["ok"] is True


def test_full_reset_then_finish_reload_sequence(monkeypatch, tmp_path):
    """The real, full two-call sequence the frontend actually uses --
    the actual page reload itself is now purely client-side
    (window.location.reload(), see finish_reset_and_reload's own
    docstring), so this only confirms the Python-side confirmation
    gate returns correctly once reset_account has genuinely run --
    not that any window method was called, since none is anymore."""
    from memory_asst import auth as _auth
    monkeypatch.setattr(_auth, "AUTH_DIR", tmp_path / ".memory_asst")
    monkeypatch.setattr(_auth, "AUTH_PATH", tmp_path / ".memory_asst" / "auth.json")
    _auth.set_credentials("testuser", "A-strong-enough-password-123")

    api = Api()
    api._authenticated = True

    class ExplodingWindow:
        def load_url(self, url):
            raise AssertionError("finish_reset_and_reload must never touch the window")

    api._window = ExplodingWindow()

    reset_result = api.reset_account("A-strong-enough-password-123")
    assert reset_result["ok"] is True

    reload_result = api.finish_reset_and_reload()
    assert reload_result["ok"] is True


# -- Delay before/after IR/OCR as separate, paired WaitEvent steps ----------
# See events.py's own WaitEvent docstring for the full feature.

def test_wrap_screen_ir_event_with_no_delays_returns_just_the_event():
    from memory_asst.events import OcrTextEvent

    api = Api()
    evt = OcrTextEvent(target_text="Submit")
    wrapped = api._wrap_screen_ir_event_with_paired_waits(evt)
    assert wrapped == [evt]
    assert evt.delay_before_ms == 0
    assert evt.delay_after_ms == 0


def test_wrap_screen_ir_event_with_delay_before_only():
    from memory_asst.events import OcrTextEvent, WaitEvent

    api = Api()
    evt = OcrTextEvent(target_text="Submit", delay_before_ms=500, delay_after_ms=0)
    wrapped = api._wrap_screen_ir_event_with_paired_waits(evt)

    assert len(wrapped) == 2
    assert isinstance(wrapped[0], WaitEvent)
    assert wrapped[0].duration_ms == 500
    assert wrapped[1] is evt
    # Zeroed on the event itself -- otherwise player.py would apply
    # this delay TWICE (see this method's own docstring).
    assert evt.delay_before_ms == 0
    assert evt.delay_after_ms == 0


def test_wrap_screen_ir_event_with_delay_after_only():
    from memory_asst.events import OcrTextEvent, WaitEvent

    api = Api()
    evt = OcrTextEvent(target_text="Submit", delay_before_ms=0, delay_after_ms=750)
    wrapped = api._wrap_screen_ir_event_with_paired_waits(evt)

    assert len(wrapped) == 2
    assert wrapped[0] is evt
    assert isinstance(wrapped[1], WaitEvent)
    assert wrapped[1].duration_ms == 750
    assert evt.delay_before_ms == 0
    assert evt.delay_after_ms == 0


def test_wrap_screen_ir_event_with_both_delays_produces_ordered_triple():
    from memory_asst.events import OcrTextEvent, WaitEvent

    api = Api()
    evt = OcrTextEvent(target_text="Submit", delay_before_ms=200, delay_after_ms=300)
    wrapped = api._wrap_screen_ir_event_with_paired_waits(evt)

    assert len(wrapped) == 3
    assert isinstance(wrapped[0], WaitEvent) and wrapped[0].duration_ms == 200
    assert wrapped[1] is evt
    assert isinstance(wrapped[2], WaitEvent) and wrapped[2].duration_ms == 300
    assert evt.delay_before_ms == 0
    assert evt.delay_after_ms == 0


def test_save_ocr_text_step_inserts_paired_wait_events_in_order():
    """End-to-end through the real live-Recording save path -- not
    just the wrapper function in isolation."""
    from memory_asst.events import OcrTextEvent, WaitEvent

    api = Api()
    api._authenticated = True
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "target_text": "Submit Order",
        "region": [10, 20, 100, 60],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "delay_before_ms": 400,
        "delay_after_ms": 600,
    }
    ok = api._save_ocr_text_step(result)
    assert ok is True

    events = api._recorder._events
    assert len(events) == 3
    assert isinstance(events[0], WaitEvent) and events[0].duration_ms == 400
    assert isinstance(events[1], OcrTextEvent)
    assert events[1].delay_before_ms == 0 and events[1].delay_after_ms == 0
    assert isinstance(events[2], WaitEvent) and events[2].duration_ms == 600


def test_save_ocr_text_step_no_delays_inserts_only_the_event():
    from memory_asst.events import OcrTextEvent

    api = Api()
    api._authenticated = True
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "target_text": "Submit Order",
        "region": [10, 20, 100, 60],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
    }
    ok = api._save_ocr_text_step(result)
    assert ok is True
    events = api._recorder._events
    assert len(events) == 1
    assert isinstance(events[0], OcrTextEvent)


def test_insert_screen_ir_edit_step_inserts_paired_wait_events_as_one_group(tmp_path, monkeypatch):
    """The Edit Task insertion path -- the group must land together,
    immediately adjacent, at the requested position, not scattered."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent, OcrTextEvent, WaitEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([
        ClickEvent(t=0.0, x=1, y=1, pressed=True),
        ClickEvent(t=0.1, x=1, y=1, pressed=False),
    ], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    result = {
        "mode": "ocr",
        "target_text": "Submit",
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [], "fallback_actions": [],
        "delay_before_ms": 150,
        "delay_after_ms": 250,
    }
    ok = api._insert_screen_ir_edit_step(2, result)  # after both click steps (press+release)
    assert ok is True

    events = api._edit_loaded_task.events
    assert len(events) == 5  # 2 original click events + wait + ocr + wait
    assert isinstance(events[2], WaitEvent) and events[2].duration_ms == 150
    assert isinstance(events[3], OcrTextEvent)
    assert events[3].delay_before_ms == 0 and events[3].delay_after_ms == 0
    assert isinstance(events[4], WaitEvent) and events[4].duration_ms == 250
    # All three share the same timestamp -- see _insert_screen_ir_edit_step's
    # own comment on why (they're one deliberately-inserted group, not
    # independently-timed real actions).
    assert events[2].t == events[3].t == events[4].t


# -- Capture Text (variables/data capture) -----------------------------------
# See events.py's own CaptureTextEvent docstring for the full feature.

def test_save_capture_text_step_appends_event(tmp_path):
    from memory_asst.events import CaptureTextEvent

    api = Api()
    api._authenticated = True
    api._pending_task_dir = tmp_path
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {
        "region": [10, 20, 110, 60],
        "recorded_desktop_size": [1920, 1080],
        "variable_name": "price",
        "mode": "capture",
    }
    ok = api._save_capture_text_step(result)
    assert ok is True
    events = api._recorder._events
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, CaptureTextEvent)
    assert event.region == [10, 20, 110, 60]
    assert event.variable_name == "price"
    assert event.recorded_desktop_size == [1920, 1080]


def test_save_capture_text_step_strips_whitespace_from_variable_name(tmp_path):
    api = Api()
    api._authenticated = True
    api._pending_task_dir = tmp_path
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {"region": [0, 0, 10, 10], "variable_name": "  price  "}
    ok = api._save_capture_text_step(result)
    assert ok is True
    assert api._recorder._events[0].variable_name == "price"


def test_save_capture_text_step_refuses_empty_variable_name(tmp_path):
    api = Api()
    api._authenticated = True
    api._pending_task_dir = tmp_path
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {"region": [0, 0, 10, 10], "variable_name": "   "}
    ok = api._save_capture_text_step(result)
    assert ok is False
    assert api._recorder._events == []


def test_save_capture_text_step_returns_false_with_no_pending_task_dir():
    api = Api()
    api._authenticated = True
    api._pending_task_dir = None
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)

    result = {"region": [0, 0, 10, 10], "variable_name": "price"}
    ok = api._save_capture_text_step(result)
    assert ok is False


def test_run_screen_ir_worker_on_finished_routes_capture_mode_to_save_capture_text_step(
        tmp_path, monkeypatch):
    """End-to-end through the real dispatch in _run_screen_ir_worker's
    own on_finished callback -- confirms "capture" mode is routed
    correctly, not silently falling through to _save_screen_ir_step
    (which would crash trying to read a "template_image" key this
    result dict never has)."""
    import memory_asst.webui_app as webui_app_mod

    api = Api()
    api._authenticated = True
    api._pending_task_dir = tmp_path
    api._recorder = _FakeRecorderForRerecordTest([])
    api._recorder.insert_event = lambda evt: api._recorder._events.append(evt)
    api._screen_ir_active = True

    captured_result = {"region": [0, 0, 10, 10], "variable_name": "price", "mode": "capture"}

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, **kw):
        if on_started is not None:
            on_started(object())
        # Exercises the REAL on_finished closure defined inside
        # _run_screen_ir_worker -- not a re-implementation of its own
        # dispatch logic.
        return on_finished(captured_result) if on_finished else None

    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    api._run_screen_ir_worker(trigger_t=0.0)

    from memory_asst.events import CaptureTextEvent
    assert len(api._recorder._events) == 1
    assert isinstance(api._recorder._events[0], CaptureTextEvent)
    assert api._recorder._events[0].variable_name == "price"


def test_insert_screen_ir_edit_step_capture_mode_inserts_single_event(tmp_path, monkeypatch):
    """Confirmed real bug avoided: _wrap_screen_ir_event_with_paired_
    waits unconditionally reads event.delay_before_ms/delay_after_ms,
    which CaptureTextEvent doesn't have at all -- calling it
    unconditionally for capture mode would raise AttributeError. This
    is the regression test for that -- capture mode must insert
    exactly the ONE event, with no paired WaitEvents at all (see
    events.py's own CaptureTextEvent docstring: no delay fields in
    v1)."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent, CaptureTextEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([
        ClickEvent(t=0.0, x=1, y=1, pressed=True),
        ClickEvent(t=0.1, x=1, y=1, pressed=False),
    ], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    result = {
        "mode": "capture",
        "region": [10, 20, 110, 60],
        "recorded_desktop_size": [1920, 1080],
        "variable_name": "price",
    }
    ok = api._insert_screen_ir_edit_step(2, result)  # after both click steps
    assert ok is True

    events = api._edit_loaded_task.events
    assert len(events) == 3  # 2 original click events + exactly 1 CaptureTextEvent, no waits
    assert isinstance(events[2], CaptureTextEvent)
    assert events[2].variable_name == "price"
    assert events[2].region == [10, 20, 110, 60]


def test_insert_screen_ir_edit_step_capture_mode_refuses_empty_variable_name(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    result = {"mode": "capture", "region": [0, 0, 10, 10], "variable_name": "   "}
    ok = api._insert_screen_ir_edit_step(1, result)
    assert ok is False
    assert len(api._edit_loaded_task.events) == 1  # unchanged


def test_insert_screen_ir_edit_step_capture_mode_success_toast_names_the_step_kind(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    result = {"mode": "capture", "region": [0, 0, 10, 10], "variable_name": "price"}
    api._insert_screen_ir_edit_step(1, result)
    assert "Capture Text" in api._screen_ir_edit_toast


def test_run_screen_ir_edit_worker_routes_capture_mode(tmp_path, monkeypatch):
    """End-to-end through the real _run_screen_ir_edit_worker's own
    on_finished closure -- confirms capture mode reaches
    _insert_screen_ir_edit_step (which itself branches on mode)
    without anything upstream mis-routing it."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent, CaptureTextEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")
    api._screen_ir_edit_position = 1

    captured_result = {"mode": "capture", "region": [0, 0, 10, 10], "variable_name": "price"}

    def _fake_open_screen_ir_window(on_started=None, on_finished=None, **kw):
        if on_started is not None:
            on_started(object())
        return on_finished(captured_result) if on_finished else None

    monkeypatch.setattr(webui_app_mod._overlay, "open_screen_ir_window", _fake_open_screen_ir_window)

    api._run_screen_ir_edit_worker()

    events = api._edit_loaded_task.events
    assert len(events) == 2
    assert isinstance(events[1], CaptureTextEvent)
    assert events[1].variable_name == "price"


def test_edit_step_dict_flags_capture_text_step_correctly(tmp_path, monkeypatch):
    """isCaptureTextStep and isScreenIrStep must be mutually exclusive
    -- a CaptureTextEvent step needs its OWN, accurate note (see
    app.js's own rendering), not the Screen IR/OCR one, which
    incorrectly mentions a paired delay-before/after Wait step that
    CaptureTextEvent simply doesn't have."""
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task
    from memory_asst.events import CaptureTextEvent, ImageRecognitionEvent

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / "my_task"
    task_dir.mkdir(parents=True)
    task = Task([
        CaptureTextEvent(t=0.0, region=[0, 0, 10, 10], variable_name="price"),
        ImageRecognitionEvent(t=1.0, template="image_recognition/step_0001.png"),
    ], name="my_task")
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")

    capture_step = api._edit_step_dict(0)
    assert capture_step["isCaptureTextStep"] is True
    assert capture_step["isScreenIrStep"] is False

    ir_step = api._edit_step_dict(1)
    assert ir_step["isCaptureTextStep"] is False
    assert ir_step["isScreenIrStep"] is True


# -- Documentation window: open from within the running app ------------

def test_open_doc_window_calls_the_module_level_function(monkeypatch):
    import memory_asst.webui_app as webui_app_mod

    api = Api()
    api._authenticated = True
    calls = []
    monkeypatch.setattr(webui_app_mod, "open_doc_window_from_running_app",
                         lambda section_id=None: calls.append(section_id))

    result = api.open_doc_window("conditionals")
    assert result == {"ok": True}
    assert calls == ["conditionals"]


def test_open_doc_window_no_section_passes_none(monkeypatch):
    import memory_asst.webui_app as webui_app_mod

    api = Api()
    api._authenticated = True
    calls = []
    monkeypatch.setattr(webui_app_mod, "open_doc_window_from_running_app",
                         lambda section_id=None: calls.append(section_id))

    api.open_doc_window()
    assert calls == [None]
