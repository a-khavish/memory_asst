"""Tests for the "orphaned task/queue hotkey assignment" cleanup added
alongside Manage's delete/rename flows -- see
Api._reconcile_task_hotkey_assignment's own docstring in webui_app.py
for the full "what was broken before this" explanation. Deleting a
task/queue that had a hotkey used to leave a permanently dangling
entry behind in the Task Hotkeys registry (still reserving that combo,
still shown in the "hotkeys already in use" table under a wrong
fallback label); renaming one left the assignment stuck under the OLD
path, invisible to the picker's own by-path lookups even though the
combo was still technically claimed. This file exercises the actual
delete_recorded_tasks/delete_saved_queues/rename_recorded_task/
rename_saved_queue call sites, not just the helper in isolation --
test_task_hotkeys_feature.py's own
test_get_task_hotkeys_state_display_name_falls_back_when_task_deleted
separately covers the (still correct, still needed) defensive
fallback for an orphan that got in some OTHER way.
"""

from pathlib import Path

from memory_asst.webui_app import Api
from memory_asst.task import Task
from memory_asst.events import ClickEvent
from memory_asst import task_hotkey_persistence as _task_hotkey_persistence
from memory_asst import hotkeys as _hotkeys


def _isolate_task_hotkeys(monkeypatch, tmp_path):
    monkeypatch.setattr(_task_hotkey_persistence, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(_task_hotkey_persistence, "TASK_HOTKEYS_PATH", tmp_path / "task_hotkeys.json")


def _isolate_hotkeys_config(monkeypatch, tmp_path):
    monkeypatch.setattr(_hotkeys, "CONFIG_PATH", tmp_path / "config.json")


def _make_task(recordings_dir: Path, folder_name: str, task_name: str) -> Path:
    task_dir = recordings_dir / folder_name
    task_dir.mkdir(parents=True)
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True)], name=task_name)
    task.generate_description()
    task_path = task_dir / "task.json"
    task.save(task_path)
    return task_path


def _make_queue(saved_queues_dir: Path, folder_name: str, queue_name: str) -> Path:
    import json
    queue_dir = saved_queues_dir / folder_name
    queue_dir.mkdir(parents=True)
    (queue_dir / "manifest.json").write_text(json.dumps({"name": queue_name, "entries": []}))
    return queue_dir


def _api(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    import memory_asst.paths as paths_mod
    recordings_dir = tmp_path / "Recorded Tasks"
    queues_dir = tmp_path / "Saved Queues"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(paths_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(webui_app_mod, "SAVED_QUEUES_DIR", queues_dir)
    monkeypatch.setattr(paths_mod, "SAVED_QUEUES_DIR", queues_dir)
    api = Api()
    api._authenticated = True
    # Neutralize the real hotkey-listener restart (spawns an OS
    # process/threads) -- same "just record whether/how it was called"
    # stand-in test_task_hotkeys_feature.py's own save_task_hotkey
    # tests already use.
    api._restart_calls = []
    api._start_hotkey_listener = lambda is_restart=False: api._restart_calls.append(is_restart)
    return api, recordings_dir, queues_dir


# -- delete_recorded_tasks ----------------------------------------------------

def test_delete_recorded_task_removes_its_hotkey_assignment(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api, recordings_dir, _ = _api(tmp_path, monkeypatch)
    task_path = _make_task(recordings_dir, "demo", "Demo Task")
    api._recorded_tasks_cache = [{"path": str(task_path), "name": "Demo Task"}]
    api._task_hotkey_assignments = {
        str(task_path): {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}

    result = api.delete_recorded_tasks([str(task_path)])

    assert result["ok"] is True
    assert str(task_path) not in api._task_hotkey_assignments
    # Actually persisted -- not just cleared in memory.
    assert _task_hotkey_persistence.load_task_hotkeys() == {}
    # The now-freed combo can be reassigned elsewhere -- listener
    # restarted to pick that up immediately.
    assert api._restart_calls == [True]


def test_delete_recorded_task_without_a_hotkey_does_not_touch_registry(monkeypatch, tmp_path):
    """An unrelated task's hotkey must survive a totally unrelated
    task's deletion untouched -- and the listener must NOT be
    needlessly restarted when nothing about the registry changed."""
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api, recordings_dir, _ = _api(tmp_path, monkeypatch)
    plain_task = _make_task(recordings_dir, "plain", "Plain Task")
    other_path = "/elsewhere/other_task.json"
    api._recorded_tasks_cache = [{"path": str(plain_task), "name": "Plain Task"}]
    api._task_hotkey_assignments = {
        other_path: {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+q"}}

    result = api.delete_recorded_tasks([str(plain_task)])

    assert result["ok"] is True
    assert api._task_hotkey_assignments == {
        other_path: {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+q"}}
    assert api._restart_calls == []


def test_delete_recorded_tasks_bulk_removes_only_the_deleted_ones(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api, recordings_dir, _ = _api(tmp_path, monkeypatch)
    task_a = _make_task(recordings_dir, "a", "A")
    task_b = _make_task(recordings_dir, "b", "B")
    api._recorded_tasks_cache = [
        {"path": str(task_a), "name": "A"}, {"path": str(task_b), "name": "B"}]
    api._task_hotkey_assignments = {
        str(task_a): {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+a"},
        str(task_b): {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+b"},
    }

    result = api.delete_recorded_tasks([str(task_a)])

    assert result["ok"] is True
    assert str(task_a) not in api._task_hotkey_assignments
    assert str(task_b) in api._task_hotkey_assignments


# -- delete_saved_queues -------------------------------------------------------

def test_delete_saved_queue_removes_its_hotkey_assignment(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api, _, queues_dir = _api(tmp_path, monkeypatch)
    queue_dir = _make_queue(queues_dir, "demo_queue", "Demo Queue")
    api._saved_queues_cache = [{"path": str(queue_dir), "name": "Demo Queue"}]
    api._task_hotkey_assignments = {
        str(queue_dir): {"kind": "queue", "combo": "<ctrl>+<alt>+<shift>+e"}}

    result = api.delete_saved_queues([str(queue_dir)])

    assert result["ok"] is True
    assert str(queue_dir) not in api._task_hotkey_assignments
    assert _task_hotkey_persistence.load_task_hotkeys() == {}
    assert api._restart_calls == [True]


# -- rename_recorded_task ------------------------------------------------------

def test_rename_recorded_task_migrates_its_hotkey_assignment(monkeypatch, tmp_path):
    """The combo itself must survive a rename, re-keyed to the task's
    new path -- not dropped, and not left stuck under the old path."""
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api, recordings_dir, _ = _api(tmp_path, monkeypatch)
    old_path = _make_task(recordings_dir, "old_name", "Old Name")
    api._task_hotkey_assignments = {
        str(old_path): {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+r"}}

    result = api.rename_recorded_task(str(old_path), "New Name")

    assert result["ok"] is True
    from memory_asst.gui_helpers import sanitize_task_folder_name
    new_path = recordings_dir / sanitize_task_folder_name("New Name") / "task.json"
    assert str(old_path) not in api._task_hotkey_assignments
    assert api._task_hotkey_assignments[str(new_path)] == {
        "kind": "task", "combo": "<ctrl>+<alt>+<shift>+r"}
    assert _task_hotkey_persistence.load_task_hotkeys() == {
        str(new_path): {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+r"}}
    assert api._restart_calls == [True]
    # The renamed task's own display name/combo are correctly
    # findable afterwards through the normal state-building path too.
    api._recorded_tasks_cache = [{"path": str(new_path), "name": "New Name"}]
    state = api.get_task_hotkeys_state()
    assert state["assignments"][str(new_path)]["name"] == "New Name"


def test_rename_recorded_task_without_a_hotkey_does_not_touch_registry(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api, recordings_dir, _ = _api(tmp_path, monkeypatch)
    old_path = _make_task(recordings_dir, "old_name", "Old Name")
    api._task_hotkey_assignments = {}

    result = api.rename_recorded_task(str(old_path), "New Name")

    assert result["ok"] is True
    assert api._task_hotkey_assignments == {}
    assert api._restart_calls == []


# -- rename_saved_queue ---------------------------------------------------------

def test_rename_saved_queue_migrates_its_hotkey_assignment(monkeypatch, tmp_path):
    _isolate_task_hotkeys(monkeypatch, tmp_path)
    _isolate_hotkeys_config(monkeypatch, tmp_path)
    api, _, queues_dir = _api(tmp_path, monkeypatch)
    old_dir = _make_queue(queues_dir, "old_queue", "Old Queue")
    api._task_hotkey_assignments = {
        str(old_dir): {"kind": "queue", "combo": "<ctrl>+<alt>+<shift>+z"}}

    result = api.rename_saved_queue(str(old_dir), "New Queue")

    assert result["ok"] is True
    from memory_asst.gui_helpers import sanitize_folder_name
    new_dir = queues_dir / sanitize_folder_name("New Queue")
    assert str(old_dir) not in api._task_hotkey_assignments
    assert api._task_hotkey_assignments[str(new_dir)] == {
        "kind": "queue", "combo": "<ctrl>+<alt>+<shift>+z"}
    assert api._restart_calls == [True]
