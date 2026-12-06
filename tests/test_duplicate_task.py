"""
Tests for Api.duplicate_task -- copies a recorded task's whole folder
under a new, auto-generated unique name ("<original> (copy)", "(copy
2)", ...) and gives the duplicate its own display name.
"""

from memory_asst.webui_app import Api
from memory_asst.task import Task
from memory_asst.events import SpecialActionEvent
from memory_asst.gui_helpers import sanitize_task_folder_name


def _make_task(recordings_dir, name):
    task_dir = recordings_dir / name
    task_dir.mkdir(parents=True)
    task = Task([SpecialActionEvent(t=0.0, action_id="mute")], name=name)
    task.generate_description()
    task.save(task_dir / "task.json")
    return task_dir


def _api(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    import memory_asst.paths as paths_mod
    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(paths_mod, "RECORDINGS_DIR", recordings_dir)
    api = Api()
    api._authenticated = True
    return api, recordings_dir


def test_duplicate_task_creates_copy_with_new_name(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task(recordings_dir, "my_task")

    result = api.duplicate_task(str(task_dir / "task.json"))

    assert result["ok"] is True
    assert result["name"] == "my_task (copy)"
    new_dir = recordings_dir / sanitize_task_folder_name("my_task (copy)")
    assert new_dir.is_dir()
    assert (new_dir / "task.json").is_file()
    # original untouched
    assert (task_dir / "task.json").is_file()
    import json
    data = json.loads((new_dir / "task.json").read_text())
    assert data["name"] == "my_task (copy)"


def test_duplicate_task_numbers_further_copies(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task(recordings_dir, "my_task")

    r1 = api.duplicate_task(str(task_dir / "task.json"))
    assert r1["ok"] is True
    r2 = api.duplicate_task(str(task_dir / "task.json"))
    assert r2["ok"] is True
    assert r2["name"] == "my_task (copy 2)"
    assert (recordings_dir / sanitize_task_folder_name("my_task (copy 2)")).is_dir()


def test_duplicate_task_copies_extra_assets(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task(recordings_dir, "my_task")
    (task_dir / "image_recognition").mkdir()
    (task_dir / "image_recognition" / "template_0.png").write_bytes(b"fake-png-bytes")

    result = api.duplicate_task(str(task_dir / "task.json"))

    assert result["ok"] is True
    new_dir = recordings_dir / sanitize_task_folder_name("my_task (copy)")
    assert (new_dir / "image_recognition" / "template_0.png").read_bytes() == b"fake-png-bytes"
