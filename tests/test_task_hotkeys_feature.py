"""Tests for the Task Hotkeys feature (per-task/queue global hotkey
triggers) -- webui_app.py's own Task Hotkeys section, plus its
extension of Customize Hotkeys' own collision check. See
task_hotkey_persistence.py's own module docstring for the on-disk
registry this all sits on top of (covered separately in
test_task_hotkey_persistence.py).
"""

from pathlib import Path

from memory_asst.webui_app import Api
from memory_asst import hotkeys as _hotkeys
from memory_asst import task_hotkey_persistence as _task_hotkey_persistence


def _isolate_task_hotkeys(monkeypatch, tmp_path):
    monkeypatch.setattr(_task_hotkey_persistence, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(_task_hotkey_persistence, "TASK_HOTKEYS_PATH", tmp_path / "task_hotkeys.json")


def _isolate_hotkeys_config(monkeypatch, tmp_path):
    monkeypatch.setattr(_hotkeys, "CONFIG_PATH", tmp_path / "config.json")


class _FakeProcess:
    def __init__(self, target=None, args=None, daemon=None):
        self.pid = 4242
        self.target = target
        self.args = args

    def start(self):
        pass

    def is_alive(self):
        return True

    def terminate(self):
        pass

    def join(self, timeout=None):
        pass


class _FakeThread:
    """No-op stand-in for threading.Thread -- used wherever a test
    doesn't want _start_hotkey_listener's own reader/watchdog threads
    actually running in the background."""
    def __init__(self, target=None, args=None, daemon=None):
        self.target = target
        self.args = args

    def start(self):
        pass


def _neutralize_hotkey_listener_process(monkeypatch, captured_hotkey_maps=None):
    """Prevents _start_hotkey_listener from spawning a real OS process/
    threads (same pattern test_start_hotkey_listener_never_calls_
    set_executable_anymore in test_webui_app_helpers.py already
    establishes), while still letting this test inspect exactly what
    hotkey_map it would have handed to run_hotkey_process -- that's
    the one thing this feature's own dispatch-table build needs to be
    confirmed against."""
    import memory_asst.webui_app as webui_app_mod

    def _fake_process(target=None, args=None, daemon=None):
        if captured_hotkey_maps is not None and args:
            captured_hotkey_maps.append(args[1])  # (queue, hotkey_map, tap_counted_config)
        return _FakeProcess(target=target, args=args, daemon=daemon)

    monkeypatch.setattr(webui_app_mod.mp, "Process", _fake_process)
    monkeypatch.setattr(webui_app_mod.mp, "Queue", lambda: object())
    monkeypatch.setattr(webui_app_mod.threading, "Thread", _FakeThread)


def _make_recorded_task(recordings_dir: Path, folder_name: str, task_name: str) -> Path:
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent
    task_dir = recordings_dir / folder_name
    task_dir.mkdir(parents=True)
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name=task_name)
    task.generate_description()
    task_path = task_dir / "task.json"
    task.save(task_path)
    return task_path


# -- save_task_hotkey: basic save/clear -------------------------------------

def test_save_task_hotkey_persists_and_restarts_listener(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    restart_calls = []
    api._start_hotkey_listener = lambda is_restart=False: restart_calls.append(is_restart)

    result = api.save_task_hotkey("task", "/some/task.json", "Ctrl+Alt+Shift+W")

    assert result == {"ok": True}
    assert api._task_hotkey_assignments["/some/task.json"] == {
        "kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}
    assert restart_calls == [True]
    # Actually persisted to disk, not just held in memory.
    assert _task_hotkey_persistence.load_task_hotkeys() == {
        "/some/task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}


def test_save_task_hotkey_blank_clears_assignment(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None
    api._task_hotkey_assignments = {"/some/task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}

    result = api.save_task_hotkey("task", "/some/task.json", "")

    assert result == {"ok": True}
    assert "/some/task.json" not in api._task_hotkey_assignments
    assert _task_hotkey_persistence.load_task_hotkeys() == {}


def test_save_task_hotkey_rejects_invalid_combo(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None

    result = api.save_task_hotkey("task", "/some/task.json", "W")  # no modifier

    assert result["ok"] is False
    assert "modifier" in result["error"].lower()
    assert "/some/task.json" not in api._task_hotkey_assignments


# -- Collision detection, both directions ------------------------------------

def test_save_task_hotkey_rejects_collision_with_builtin_action(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None

    # record_toggle's own default is Ctrl+Alt+Shift+R -- trying to
    # assign the exact same combo to a task must be refused.
    result = api.save_task_hotkey("task", "/some/task.json", "Ctrl+Alt+Shift+R")

    assert result["ok"] is False
    assert "record" in result["error"].lower() or "built-in" in result["error"].lower()
    assert "/some/task.json" not in api._task_hotkey_assignments


def test_save_custom_hotkeys_rejects_collision_with_task_hotkey(monkeypatch, tmp_path):
    """The reverse direction -- extending Customize Hotkeys' own
    collision check (save_custom_hotkeys) to also refuse a built-in
    action stealing a combo a task/queue already owns."""
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None
    api._push_hotkey_customize_state = lambda: None
    api._push_task_hotkeys_state = lambda: None
    api._task_hotkey_assignments = {
        "/my/task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}

    result = api.save_custom_hotkeys({"record_toggle": "Ctrl+Alt+Shift+W"})

    assert result["ok"] is False
    assert "record_toggle" in result["fieldErrors"]
    assert "task hotkeys" in result["fieldErrors"]["record_toggle"].lower()
    # Nothing was actually saved -- record_toggle keeps its real default.
    assert _hotkeys.get_hotkey("record_toggle") == _hotkeys.DEFAULT_RECORD_TOGGLE


def test_save_task_hotkey_rejects_collision_with_another_task(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None
    api._task_hotkey_assignments = {
        "/task_a.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}

    result = api.save_task_hotkey("queue", "/queue_b", "Ctrl+Alt+Shift+W")

    assert result["ok"] is False
    assert "/queue_b" not in api._task_hotkey_assignments


def test_save_task_hotkey_resaving_own_unchanged_combo_is_not_a_self_collision(monkeypatch, tmp_path):
    """Re-saving a task's own already-assigned combo, unchanged, must
    not be refused as though it collided with itself."""
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None
    api._task_hotkey_assignments = {
        "/task_a.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}

    result = api.save_task_hotkey("task", "/task_a.json", "Ctrl+Alt+Shift+W")

    assert result == {"ok": True}


# -- Guard: blocked while automation active ----------------------------------

def test_save_task_hotkey_refuses_while_playing():
    api = Api()
    api._authenticated = True
    api._playing = True
    api._push_task_hotkeys_state = lambda: None
    result = api.save_task_hotkey("task", "/x.json", "Ctrl+Alt+Shift+W")
    assert result["ok"] is False
    assert "recording" in result["error"].lower() or "playback" in result["error"].lower()


def test_reset_task_hotkeys_refuses_while_recording():
    api = Api()
    api._authenticated = True
    api._recording = True
    api._push_task_hotkeys_state = lambda: None
    result = api.reset_task_hotkeys([{"kind": "task", "identifier": "/x.json"}])
    assert result["ok"] is False


# -- Bulk (multi-select) reset ------------------------------------------------

def test_reset_task_hotkeys_bulk_removes_several_at_once(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None
    api._task_hotkey_assignments = {
        "/a.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"},
        "/b.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+e"},
        "/c_queue": {"kind": "queue", "combo": "<ctrl>+<alt>+<shift>+n"},
    }

    result = api.reset_task_hotkeys([
        {"kind": "task", "identifier": "/a.json"},
        {"kind": "queue", "identifier": "/c_queue"},
    ])

    assert result == {"ok": True}
    assert list(api._task_hotkey_assignments.keys()) == ["/b.json"]
    assert _task_hotkey_persistence.load_task_hotkeys() == {
        "/b.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+e"}}


def test_reset_task_hotkeys_clears_file_when_registry_becomes_empty(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None
    api._task_hotkey_assignments = {"/a.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}
    _task_hotkey_persistence.save_task_hotkeys(api._task_hotkey_assignments)

    result = api.reset_task_hotkeys([{"kind": "task", "identifier": "/a.json"}])

    assert result == {"ok": True}
    assert not _task_hotkey_persistence.TASK_HOTKEYS_PATH.is_file()


def test_reset_task_hotkeys_ignores_unknown_identifiers_gracefully(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    result = api.reset_task_hotkeys([{"kind": "task", "identifier": "/never_assigned.json"}])
    assert result == {"ok": True}  # a no-op, not an error


# -- get_task_hotkeys_state: unified "in use" table --------------------------

def test_get_task_hotkeys_state_includes_builtins_and_assignments_together(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._task_hotkey_assignments = {
        "/my/task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}
    api._recorded_tasks_cache = [{"path": "/my/task.json", "name": "My Task",
                                   "createdAt": "", "priority": "low", "allowInterrupt": False}]

    state = api.get_task_hotkeys_state()

    combos = {(row["label"], row["combo"], row["source"]) for row in state["inUseTable"]}
    assert ("My Task", "Ctrl+Alt+Shift+W", "Task") in combos
    # A built-in action is also present in the SAME unified table.
    assert any(row["source"] == "Built-in action" for row in state["inUseTable"])
    assert state["assignments"]["/my/task.json"]["name"] == "My Task"


def test_get_task_hotkeys_state_display_name_falls_back_when_task_deleted(monkeypatch, tmp_path):
    """A task/queue can be deleted elsewhere (Manage) without its
    hotkey assignment being cleaned up automatically -- the display
    name must still fall back gracefully rather than crashing or
    showing a blank name."""
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._task_hotkey_assignments = {
        "/deleted/ghost_task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}
    api._recorded_tasks_cache = []  # nothing matches this path anymore

    state = api.get_task_hotkeys_state()

    assert state["assignments"]["/deleted/ghost_task.json"]["name"] == "ghost_task"


# -- _start_hotkey_listener: task/queue combos merge into the SAME map -------

def test_start_hotkey_listener_merges_task_hotkeys_into_shared_map(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._task_hotkey_assignments = {
        "/my/task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}
    captured = []
    _neutralize_hotkey_listener_process(monkeypatch, captured)

    api._start_hotkey_listener()

    assert len(captured) == 1
    hotkey_map = captured[0]
    assert "<ctrl>+<alt>+<shift>+w" in hotkey_map
    # Every built-in (non-tap-counted) action is also still present in
    # this SAME dict -- one shared listener process, not a second,
    # competing one (see hotkey_process.py's own module docstring).
    assert _hotkeys.get_hotkey("record_toggle") in hotkey_map
    # The dispatch table correctly maps the synthetic action name back
    # to the real (kind, identifier) pair.
    synthetic_action = hotkey_map["<ctrl>+<alt>+<shift>+w"]
    assert api._task_hotkey_dispatch[synthetic_action] == ("task", "/my/task.json")


# -- Hotkey-triggered start: load -> play, already-running skip, notify -----

class _FakePlayer:
    """Matches player.py's own Player interface just enough for
    begin_play's own background worker thread to run to completion
    immediately, synchronously, from the calling thread's point of
    view (play() blocks until it returns, and this test then joins
    the worker thread it started) -- same pattern test_webui_app_
    helpers.py's own FakePlayer fixtures already establish."""
    def __init__(self, speed=1.0, on_step=None, move_settle_seconds=0.03,
                 verify_focus=False, on_focus_mismatch=None,
                 restore_window_state=False, on_window_drift=None):
        pass

    def play(self, evts, stop_event=None, pause_event=None, task_name=None,
              dry_run=False, step_event=None, task_dir=None):
        from memory_asst.player import ReplayResult
        return ReplayResult(total_events=len(evts), matched_by_element=len(evts),
                             matched_by_coordinates=0, failed=0, errors=[])


def test_start_task_via_hotkey_loads_and_plays_task(monkeypatch, tmp_path):
    import memory_asst.webui_app as webui_app_mod

    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(webui_app_mod, "Player", _FakePlayer)
    task_path = _make_recorded_task(recordings_dir, "my_task", "my_task")

    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = webui_app_mod._discover_recorded_tasks()
    api._task_hotkey_assignments = {str(task_path): {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}
    api._eval = lambda js: None
    notify_calls = []
    api._notify = lambda event_type, label, **kw: notify_calls.append((event_type, label))

    api._start_task_via_hotkey(str(task_path))

    assert api._play_loaded_task is not None
    assert api._play_loaded_task.name == "my_task"
    assert api._play_thread is not None
    api._play_thread.join(timeout=5)
    assert ("started", "my_task") in notify_calls

    # The completion watcher (a separate daemon thread) fires
    # "completed" once the worker thread it's joining actually
    # finishes -- give it a moment to catch up.
    import time
    for _ in range(50):
        if any(c[0] == "completed" for c in notify_calls):
            break
        time.sleep(0.02)
    assert ("completed", "my_task") in notify_calls
    # Genuinely indistinguishable from a manually-started Play run --
    # same _playing flag, same slot Play's own Stop button controls.
    assert api._playing is False  # already finished by the time we got here


def test_start_task_via_hotkey_skips_when_already_playing(monkeypatch, tmp_path):
    import memory_asst.webui_app as webui_app_mod
    from memory_asst.task import Task

    api = Api()
    api._authenticated = True
    api._playing = True
    api._play_loaded_task = Task([], name="already_running_task")
    api._task_hotkey_assignments = {"/some/other_task.json": {"kind": "task", "combo": "<ctrl>+w"}}
    api._recorded_tasks_cache = [{"path": "/some/other_task.json", "name": "other_task",
                                   "createdAt": "", "priority": "low", "allowInterrupt": False}]
    api._eval = lambda js: None
    load_calls = []
    api._load_play_task = lambda path: load_calls.append(path) or {"ok": True}

    api._start_task_via_hotkey("/some/other_task.json")

    # Never attempted to load/replace what's already playing.
    assert load_calls == []
    entries = api._log.entries_desc()
    assert entries[0].action == "Hotkey Skipped -- Already Running"
    assert entries[0].status == "failed"
    assert "other_task" in entries[0].name
    assert "already_running_task" in entries[0].description


def test_start_queue_via_hotkey_skips_when_recording(monkeypatch):
    api = Api()
    api._authenticated = True
    api._recording = True
    api._task_hotkey_assignments = {"/some/queue": {"kind": "queue", "combo": "<ctrl>+w"}}
    api._eval = lambda js: None
    load_calls = []
    api._load_saved_queue = lambda path: load_calls.append(path) or {"ok": True}

    api._start_queue_via_hotkey("/some/queue")

    assert load_calls == []
    entries = api._log.entries_desc()
    assert entries[0].action == "Hotkey Skipped -- Already Running"


def test_start_task_via_hotkey_noop_when_not_authenticated():
    api = Api()
    api._authenticated = False
    api._eval = lambda js: (_ for _ in ()).throw(AssertionError("must not touch the UI"))
    api._start_task_via_hotkey("/x.json")  # must not raise, must not do anything


# -- Notification failure path ------------------------------------------------

def test_start_task_via_hotkey_notifies_failed_on_load_failure(monkeypatch, tmp_path):
    api = Api()
    api._authenticated = True
    api._eval = lambda js: None
    api._load_play_task = lambda path: {"ok": False}
    notify_calls = []
    api._notify = lambda event_type, label, **kw: notify_calls.append((event_type, label))

    api._start_task_via_hotkey("/missing/task.json")

    assert notify_calls[0][0] == "failed"


# -- Live update: a Customize Hotkeys change pushes Task Hotkeys' table -----

def test_save_custom_hotkeys_pushes_task_hotkeys_state(monkeypatch, tmp_path):
    """Item 2 of this feature's own spec: the unified 'already in use'
    table must live-update the instant Customize Hotkeys changes
    something, even for someone sitting on the Task Hotkeys screen
    (not Customize Hotkeys) at the time -- confirms save_custom_hotkeys
    actually calls the push, not just that get_task_hotkeys_state()
    would return fresh data if asked again later."""
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None
    push_calls = []
    api._push_task_hotkeys_state = lambda: push_calls.append(True)

    result = api.save_custom_hotkeys({"cancel_record": "Ctrl+Alt+Shift+Y"})

    assert result == {"ok": True}
    assert push_calls == [True]


def test_reset_custom_hotkeys_pushes_task_hotkeys_state(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api = Api()
    api._authenticated = True
    api._start_hotkey_listener = lambda is_restart=False: None
    push_calls = []
    api._push_task_hotkeys_state = lambda: push_calls.append(True)

    api.reset_custom_hotkeys()

    assert push_calls == [True]
