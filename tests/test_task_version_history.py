"""
Tests for the task version-history feature: save_edit_task snapshots
the pre-overwrite task.json into versions/ (see
_snapshot_task_version_before_overwrite), pruned to the most recent
_MAX_TASK_VERSIONS, with list_task_versions/restore_task_version as
the read/restore API on top.
"""

import json
import time

from memory_asst.webui_app import Api, _MAX_TASK_VERSIONS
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
    return api, task_dir


def test_save_edit_task_creates_a_version_snapshot(tmp_path, monkeypatch):
    api, task_dir = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
    ])
    api.edit_delete_step(0)  # some in-memory edit
    api._edit_loaded_task.events = []
    result = api.save_edit_task()
    assert result["ok"] is True

    versions_dir = task_dir / "versions"
    assert versions_dir.is_dir()
    snapshots = list(versions_dir.glob("task_*.json"))
    assert len(snapshots) == 1
    data = json.loads(snapshots[0].read_text())
    # The snapshot is the PRE-overwrite content (still has the mute event)
    assert len(data["events"]) == 1


def test_list_task_versions_returns_newest_first(tmp_path, monkeypatch):
    api, task_dir = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
    ])
    for _ in range(3):
        api.save_edit_task()
        time.sleep(1.05)  # ensure distinct second-resolution timestamps

    result = api.list_task_versions(str(task_dir / "task.json"))
    assert result["ok"] is True
    assert len(result["versions"]) == 3
    filenames = [v["filename"] for v in result["versions"]]
    assert filenames == sorted(filenames, reverse=True)


def test_versions_are_pruned_to_max(tmp_path, monkeypatch):
    api, task_dir = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
    ])
    versions_dir = task_dir / "versions"
    versions_dir.mkdir()
    # Pre-seed more than the cap, distinct names/mtimes
    for i in range(_MAX_TASK_VERSIONS + 5):
        p = versions_dir / f"task_2020-01-01T00-00-{i:02d}.json"
        p.write_text("{}")
    api.save_edit_task()
    remaining = list(versions_dir.glob("task_*.json"))
    assert len(remaining) == _MAX_TASK_VERSIONS


def test_restore_task_version_updates_in_memory_task(tmp_path, monkeypatch):
    api, task_dir = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
    ])
    api.save_edit_task()  # snapshot with 1 event ("mute")

    api._edit_loaded_task.events = []
    api._edit_loaded_task.generate_description()

    versions = api.list_task_versions(str(task_dir / "task.json"))["versions"]
    assert len(versions) == 1
    result = api.restore_task_version(str(task_dir / "task.json"), versions[0]["filename"])
    assert result["ok"] is True
    assert len(api._edit_loaded_task.events) == 1
    assert api._edit_loaded_task.events[0].action_id == "mute"


def test_restore_task_version_logs_an_edit_entry(tmp_path, monkeypatch):
    api, task_dir = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
    ])
    api.save_edit_task()  # snapshot with 1 event ("mute"); also logs an Edit Task entry
    versions = api.list_task_versions(str(task_dir / "task.json"))["versions"]

    api.restore_task_version(str(task_dir / "task.json"), versions[0]["filename"])

    entry = api._log.entries_desc()[0]
    assert entry.section == "edit"
    assert entry.action == "Restore Version"
    assert versions[0]["filename"] in entry.description


def test_restore_task_version_rejects_path_traversal(tmp_path, monkeypatch):
    api, task_dir = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
    ])
    result = api.restore_task_version(str(task_dir / "task.json"), "../../etc/passwd")
    assert result["ok"] is False
