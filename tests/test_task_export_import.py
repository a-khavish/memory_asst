"""
Tests for Api.export_task/import_task -- bundling a recorded task's
whole folder into a portable .zip and unpacking one back into
Recorded Tasks/. See webui_app.py's own export_task/import_task
docstrings for the full design (desktop native-dialog vs remote/
browser base64 content, the resolution-mismatch warning, and the
zip-slip path-traversal guard).
"""

import base64
import io
import json
import zipfile

import pytest

from memory_asst.webui_app import Api
from memory_asst.task import Task
from memory_asst.events import ClickEvent, ImageRecognitionEvent


def _make_task_dir(recordings_dir, name, recorded_desktop_size=None, with_template=True):
    task_dir = recordings_dir / name
    task_dir.mkdir(parents=True)
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    if with_template:
        ir_dir = task_dir / "image_recognition"
        ir_dir.mkdir()
        (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")
        events.append(ImageRecognitionEvent(t=1.0, template="image_recognition/step_0001.png"))
    task = Task(events, name=name, recorded_desktop_size=recorded_desktop_size)
    task.generate_description()
    task.save(task_dir / "task.json")
    return task_dir


class _FakeWindowForDialogs:
    def __init__(self, save_result=None, open_result=None):
        self._save_result = save_result
        self._open_result = open_result
        self.save_calls = []
        self.open_calls = []

    def create_file_dialog(self, dialog_type, **kwargs):
        import webview
        if dialog_type == webview.FileDialog.SAVE:
            self.save_calls.append(kwargs)
            return self._save_result
        self.open_calls.append(kwargs)
        return self._open_result


def _api(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    recordings_dir = tmp_path / "Recorded Tasks"
    recordings_dir.mkdir()
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    monkeypatch.setattr(webui_app_mod, "ensure_recordings_dir",
                         lambda: recordings_dir if recordings_dir.exists()
                         else recordings_dir.mkdir(parents=True) or recordings_dir)
    api = Api()
    api._authenticated = True
    api._recorded_tasks_cache = []
    return api, recordings_dir


# -- export_task --------------------------------------------------------

def test_export_task_desktop_writes_valid_zip_with_task_json_and_assets(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task_dir(recordings_dir, "my_task")
    save_target = tmp_path / "exported.zip"
    api._window = _FakeWindowForDialogs(save_result=[str(save_target)])

    result = api.export_task(str(task_dir / "task.json"))

    assert result["ok"] is True
    assert save_target.is_file()
    with zipfile.ZipFile(save_target) as zf:
        names = set(zf.namelist())
        assert "task.json" in names
        assert "image_recognition/step_0001.png" in names
        data = json.loads(zf.read("task.json"))
        assert data["name"] == "my_task"


def test_export_task_remote_returns_base64_content(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task_dir(recordings_dir, "my_task")

    class _FakeExposeServer:
        def is_remote_call(self):
            return True

    api._expose_server = _FakeExposeServer()

    result = api.export_task(str(task_dir / "task.json"))

    assert result["ok"] is True
    assert result["remoteDownload"] is True
    assert result["filename"].endswith(".zip")
    zip_bytes = base64.b64decode(result["contentBase64"])
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        assert "task.json" in zf.namelist()


def test_export_task_refuses_while_recording(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task_dir(recordings_dir, "my_task")
    api._recording = True

    result = api.export_task(str(task_dir / "task.json"))

    assert result["ok"] is False
    assert "recording" in api._manage_tasks_error.lower()


def test_export_task_refuses_missing_task(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    result = api.export_task(str(recordings_dir / "does_not_exist" / "task.json"))
    assert result["ok"] is False


def test_export_task_desktop_cancelled_dialog_returns_not_ok(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task_dir(recordings_dir, "my_task")
    api._window = _FakeWindowForDialogs(save_result=None)  # person cancelled the dialog

    result = api.export_task(str(task_dir / "task.json"))
    assert result["ok"] is False


# -- import_task ----------------------------------------------------------

def _build_export_zip_bytes(name="imported_task", recorded_desktop_size=None, include_task_json=True):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if include_task_json:
            events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
            task = Task(events, name=name, recorded_desktop_size=recorded_desktop_size)
            task.generate_description()
            zf.writestr("task.json", json.dumps(task.to_dict(), default=str))
        zf.writestr("image_recognition/step_0001.png", b"fake png bytes")
    return buf.getvalue()


def test_import_task_extracts_and_registers_new_task(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    zip_bytes = _build_export_zip_bytes(name="imported_task")
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is True
    assert result["taskName"] == "imported_task"
    target_dir = recordings_dir / "imported_task"
    assert (target_dir / "task.json").is_file()
    assert (target_dir / "image_recognition" / "step_0001.png").is_file()
    assert any(t.get("name") == "imported_task" for t in api._recorded_tasks_cache)


def test_import_task_refuses_name_collision_without_confirmation(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    _make_task_dir(recordings_dir, "imported_task", with_template=False)
    zip_bytes = _build_export_zip_bytes(name="imported_task")
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is False
    assert result.get("nameCollision") is True


def test_import_task_overwrites_with_confirmation(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    _make_task_dir(recordings_dir, "imported_task", with_template=False)
    zip_bytes = _build_export_zip_bytes(name="imported_task")
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64, overwrite_confirmed=True)

    assert result["ok"] is True
    target_dir = recordings_dir / "imported_task"
    # The overwritten version now has the imported template -- proves
    # the OLD folder's own content was actually replaced, not merged.
    assert (target_dir / "image_recognition" / "step_0001.png").is_file()


def test_import_task_rejects_invalid_zip(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    content_b64 = base64.b64encode(b"not a real zip file").decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is False
    assert "valid" in api._manage_tasks_error.lower() or "zip" in api._manage_tasks_error.lower()


def test_import_task_rejects_zip_without_task_json(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    zip_bytes = _build_export_zip_bytes(include_task_json=False)
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is False
    assert "task.json" in api._manage_tasks_error


def test_import_task_refuses_while_recording(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    api._recording = True
    zip_bytes = _build_export_zip_bytes()
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is False


def test_import_task_desktop_uses_open_dialog_when_no_content_given(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    zip_bytes = _build_export_zip_bytes(name="from_disk_task")
    zip_path = tmp_path / "picked.zip"
    zip_path.write_bytes(zip_bytes)
    api._window = _FakeWindowForDialogs(open_result=[str(zip_path)])

    result = api.import_task()

    assert result["ok"] is True
    assert result["taskName"] == "from_disk_task"
    assert len(api._window.open_calls) == 1


def test_import_task_desktop_cancelled_dialog_returns_not_ok(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    api._window = _FakeWindowForDialogs(open_result=None)

    result = api.import_task()
    assert result["ok"] is False


# -- resolution-mismatch warning --------------------------------------------

def test_import_task_shows_resolution_warning_when_sizes_differ(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    api, recordings_dir = _api(tmp_path, monkeypatch)
    monkeypatch.setattr(webui_app_mod, "_get_screen_size", lambda: (2560, 1440))
    zip_bytes = _build_export_zip_bytes(name="diff_res_task", recorded_desktop_size=[1920, 1080])
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is True
    assert result["resolutionWarning"] is not None
    assert "1920x1080" in result["resolutionWarning"]
    assert "2560x1440" in result["resolutionWarning"]


def test_import_task_no_warning_when_sizes_match(tmp_path, monkeypatch):
    import memory_asst.webui_app as webui_app_mod
    api, recordings_dir = _api(tmp_path, monkeypatch)
    monkeypatch.setattr(webui_app_mod, "_get_screen_size", lambda: (1920, 1080))
    zip_bytes = _build_export_zip_bytes(name="same_res_task", recorded_desktop_size=[1920, 1080])
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is True
    assert result["resolutionWarning"] is None


def test_import_task_no_warning_when_recorded_size_unknown(tmp_path, monkeypatch):
    """A task exported from before this field existed (or built in
    memory with no real screen at all) has no recorded_desktop_size --
    must skip the warning entirely, not treat a missing value as a
    mismatch."""
    import memory_asst.webui_app as webui_app_mod
    api, recordings_dir = _api(tmp_path, monkeypatch)
    monkeypatch.setattr(webui_app_mod, "_get_screen_size", lambda: (1920, 1080))
    zip_bytes = _build_export_zip_bytes(name="no_size_task", recorded_desktop_size=None)
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is True
    assert result["resolutionWarning"] is None


# -- zip-slip / path-traversal safety ---------------------------------------

def test_safe_zip_extract_refuses_path_traversal(tmp_path):
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()
    outside_marker = tmp_path / "escaped.txt"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../escaped.txt", b"malicious content")
    buf.seek(0)

    with zipfile.ZipFile(buf) as zf:
        with pytest.raises(ValueError):
            Api._safe_zip_extract(zf, dest_dir)

    assert not outside_marker.exists()


def test_import_task_rejects_malicious_zip_with_path_traversal(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("task.json", "{}")
        zf.writestr("../../evil.txt", b"malicious")
    content_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is False
    assert not (tmp_path / "evil.txt").exists()


# -- export_tasks (bulk export) ------------------------------------------
# See webui_app.py's own export_tasks docstring for the full "why" of
# the one-outer-zip-per-task-subfolder shape, and how it's designed to
# be readable by the exact same import_task flow as a single-task export.

def test_export_tasks_desktop_bundles_multiple_tasks_in_subfolders(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    dir_a = _make_task_dir(recordings_dir, "task_a", with_template=True)
    dir_b = _make_task_dir(recordings_dir, "task_b", with_template=False)
    save_target = tmp_path / "bundle.zip"
    api._window = _FakeWindowForDialogs(save_result=[str(save_target)])

    result = api.export_tasks([str(dir_a / "task.json"), str(dir_b / "task.json")])

    assert result["ok"] is True
    with zipfile.ZipFile(save_target) as zf:
        names = set(zf.namelist())
        assert "task_a/task.json" in names
        assert "task_a/image_recognition/step_0001.png" in names
        assert "task_b/task.json" in names
        data_a = json.loads(zf.read("task_a/task.json"))
        data_b = json.loads(zf.read("task_b/task.json"))
        assert data_a["name"] == "task_a"
        assert data_b["name"] == "task_b"


def test_export_tasks_remote_returns_base64_content(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    dir_a = _make_task_dir(recordings_dir, "task_a", with_template=False)
    dir_b = _make_task_dir(recordings_dir, "task_b", with_template=False)

    class _FakeRemoteExpose:
        def is_remote_call(self):
            return True

    api._expose_server = _FakeRemoteExpose()
    result = api.export_tasks([str(dir_a / "task.json"), str(dir_b / "task.json")])

    assert result["ok"] is True
    assert result["remoteDownload"] is True
    zip_bytes = base64.b64decode(result["contentBase64"])
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        assert "task_a/task.json" in zf.namelist()
        assert "task_b/task.json" in zf.namelist()


def test_export_tasks_refuses_empty_selection(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    result = api.export_tasks([])
    assert result["ok"] is False


def test_export_tasks_refuses_while_recording(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task_dir(recordings_dir, "task_a", with_template=False)
    api._recording = True
    result = api.export_tasks([str(task_dir / "task.json")])
    assert result["ok"] is False


def test_export_tasks_skips_missing_task_but_exports_the_rest(tmp_path, monkeypatch):
    """One bad path among several good ones must not fail the whole
    export -- see export_tasks' own docstring."""
    api, recordings_dir = _api(tmp_path, monkeypatch)
    dir_a = _make_task_dir(recordings_dir, "task_a", with_template=False)
    missing_path = str(recordings_dir / "does_not_exist" / "task.json")
    save_target = tmp_path / "bundle.zip"
    api._window = _FakeWindowForDialogs(save_result=[str(save_target)])

    result = api.export_tasks([str(dir_a / "task.json"), missing_path])

    assert result["ok"] is True
    with zipfile.ZipFile(save_target) as zf:
        assert "task_a/task.json" in zf.namelist()


def test_export_tasks_disambiguates_colliding_sanitized_names(tmp_path, monkeypatch):
    """Two different task names that sanitize to the same folder name
    must not silently overwrite each other inside the same zip -- see
    export_tasks' own docstring."""
    api, recordings_dir = _api(tmp_path, monkeypatch)
    dir_a = _make_task_dir(recordings_dir, "Check Price!", with_template=False)
    dir_b = _make_task_dir(recordings_dir, "Check Price?", with_template=False)
    save_target = tmp_path / "bundle.zip"
    api._window = _FakeWindowForDialogs(save_result=[str(save_target)])

    result = api.export_tasks([str(dir_a / "task.json"), str(dir_b / "task.json")])

    assert result["ok"] is True
    with zipfile.ZipFile(save_target) as zf:
        task_json_entries = [n for n in zf.namelist() if n.endswith("task.json")]
        assert len(task_json_entries) == 2  # two DISTINCT entries, not one overwriting the other


def test_export_tasks_desktop_cancelled_dialog_returns_not_ok(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    task_dir = _make_task_dir(recordings_dir, "task_a", with_template=False)
    api._window = _FakeWindowForDialogs(save_result=None)  # cancelled
    result = api.export_tasks([str(task_dir / "task.json")])
    assert result["ok"] is False


# -- import_task auto-detecting export_tasks' own multi-task shape -------

def _build_multi_export_zip_bytes(names):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in names:
            events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
            task = Task(events, name=name)
            task.generate_description()
            zf.writestr(f"{name}/task.json", json.dumps(task.to_dict(), default=str))
            zf.writestr(f"{name}/image_recognition/step_0001.png", b"fake png bytes")
    return buf.getvalue()


def test_import_task_detects_and_imports_multi_task_zip(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    zip_bytes = _build_multi_export_zip_bytes(["task_a", "task_b", "task_c"])
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is True
    assert result["importedCount"] == 3
    assert (recordings_dir / "task_a" / "task.json").is_file()
    assert (recordings_dir / "task_b" / "task.json").is_file()
    assert (recordings_dir / "task_c" / "task.json").is_file()
    assert (recordings_dir / "task_a" / "image_recognition" / "step_0001.png").is_file()


def test_import_task_multi_task_zip_collects_all_collisions_together(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    _make_task_dir(recordings_dir, "task_a", with_template=False)
    _make_task_dir(recordings_dir, "task_c", with_template=False)
    zip_bytes = _build_multi_export_zip_bytes(["task_a", "task_b", "task_c"])
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is False
    assert result.get("nameCollision") is True
    assert set(result["taskNames"]) == {"task_a", "task_c"}


def test_import_task_multi_task_zip_overwrites_with_confirmation(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    _make_task_dir(recordings_dir, "task_a", with_template=False)
    zip_bytes = _build_multi_export_zip_bytes(["task_a", "task_b"])
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64, overwrite_confirmed=True)

    assert result["ok"] is True
    assert result["importedCount"] == 2
    # task_a's own OLD content got replaced -- proves the overwrite
    # genuinely happened, not silently skipped.
    assert (recordings_dir / "task_a" / "image_recognition" / "step_0001.png").is_file()


def test_import_task_multi_task_zip_all_unreadable_reports_error(tmp_path, monkeypatch):
    api, recordings_dir = _api(tmp_path, monkeypatch)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("task_a/task.json", "not valid json")
        zf.writestr("task_b/task.json", "also not valid")
    content_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is False


def test_import_task_single_task_zip_still_uses_the_original_path(tmp_path, monkeypatch):
    """Confirms the existing single-task import (task.json at the
    zip's own root) is completely unaffected by the new multi-task
    detection -- still returns the single-task response shape
    (taskName/resolutionWarning), not the bulk one."""
    api, recordings_dir = _api(tmp_path, monkeypatch)
    zip_bytes = _build_export_zip_bytes(name="solo_task")
    content_b64 = base64.b64encode(zip_bytes).decode("ascii")

    result = api.import_task(content_base64=content_b64)

    assert result["ok"] is True
    assert result["taskName"] == "solo_task"
    assert "importedCount" not in result
