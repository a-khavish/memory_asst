"""
Tests for Api.edit_restore_events_snapshot -- the one backend
operation app.js's own in-memory undo/redo stack for Edit Task relies
on to step the whole edit session backward/forward through a prior
snapshot of task.events.
"""

import json

from memory_asst.webui_app import Api
from memory_asst.task import Task
from memory_asst.events import SpecialActionEvent


def _load_task(tmp_path, monkeypatch, events, name="my_task"):
    import memory_asst.webui_app as webui_app_mod
    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / name
    task_dir.mkdir(parents=True)
    task = Task(events, name=name)
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")
    return api


def test_restore_events_snapshot_replaces_events(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=0.1, action_id="unmute"),
    ])
    snapshot = json.dumps([e.to_dict() for e in api._edit_loaded_task.events])

    # Simulate an edit (delete a step)
    result = api.edit_delete_step(0)
    assert result["ok"] is True
    assert len(api._edit_loaded_task.events) == 1

    # Undo via snapshot restore
    result = api.edit_restore_events_snapshot(snapshot)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert len(events) == 2
    assert events[0].action_id == "mute"
    assert events[1].action_id == "unmute"


def test_restore_events_snapshot_with_no_loaded_task_fails_safely():
    api = Api()
    api._authenticated = True
    result = api.edit_restore_events_snapshot("[]")
    assert result["ok"] is False


def test_restore_events_snapshot_with_bad_json_fails_safely(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
    ])
    result = api.edit_restore_events_snapshot("not json")
    assert result["ok"] is False


def test_edit_state_dict_includes_events_snapshot(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
    ])
    state = api._edit_state_dict()
    assert "eventsSnapshot" in state
    parsed = json.loads(state["eventsSnapshot"])
    assert len(parsed) == 1
    assert parsed[0]["action_id"] == "mute"
