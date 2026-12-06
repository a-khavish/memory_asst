"""Tests for the Screen Recording section's backend: discovering .mp4
files under PLAY_RECORDINGS_DIR, selecting one into the preview
player, renaming/deleting, and the media-serving hookup -- everything
added alongside the new "Screen Recording" sidebar section.
"""

import time
from pathlib import Path

import pytest

from memory_asst import webui_app
from memory_asst.webui_app import Api, _discover_screen_recordings


@pytest.fixture()
def recordings_dir(tmp_path, monkeypatch):
    """Points PLAY_RECORDINGS_DIR (both the module-level constant
    _discover_screen_recordings reads, and the Api methods that touch
    it) at an isolated temp directory for the duration of one test."""
    d = tmp_path / "Play Recordings"
    d.mkdir()
    monkeypatch.setattr(webui_app, "PLAY_RECORDINGS_DIR", d)
    return d


def _touch_mp4(d: Path, name: str, mtime_offset: float = 0.0) -> Path:
    p = d / f"{name}.mp4"
    p.write_bytes(b"fake mp4 bytes")
    if mtime_offset:
        t = time.time() + mtime_offset
        import os
        os.utime(p, (t, t))
    return p


# -- _discover_screen_recordings --------------------------------------------

def test_discover_screen_recordings_empty_dir_returns_empty_list(recordings_dir):
    assert _discover_screen_recordings() == []


def test_discover_screen_recordings_missing_dir_returns_empty_list(tmp_path, monkeypatch):
    monkeypatch.setattr(webui_app, "PLAY_RECORDINGS_DIR", tmp_path / "does-not-exist")
    assert _discover_screen_recordings() == []


def test_discover_screen_recordings_lists_mp4_files_newest_first(recordings_dir):
    _touch_mp4(recordings_dir, "older", mtime_offset=-100)
    _touch_mp4(recordings_dir, "newer", mtime_offset=0)

    result = _discover_screen_recordings()

    assert [r["name"] for r in result] == ["newer", "older"]
    assert all(r["path"].endswith(".mp4") for r in result)


def test_discover_screen_recordings_ignores_non_mp4_files(recordings_dir):
    _touch_mp4(recordings_dir, "a_recording")
    (recordings_dir / "notes.txt").write_text("not a recording")

    result = _discover_screen_recordings()

    assert [r["name"] for r in result] == ["a_recording"]


# -- select / unload ---------------------------------------------------------

def test_select_screen_recording_by_path_loads_it_and_sets_toast(recordings_dir):
    path = _touch_mp4(recordings_dir, "demo")
    api = Api()

    result = api.select_screen_recording_by_path(str(path))

    assert result == {"ok": True}
    assert api._screen_recording_loaded_path == path
    assert "demo" in api._screen_recording_select_toast
    assert api._screen_recording_select_error == ""


def test_select_screen_recording_by_path_missing_file_sets_error(recordings_dir):
    api = Api()

    result = api.select_screen_recording_by_path(str(recordings_dir / "nope.mp4"))

    assert result == {"ok": False}
    assert api._screen_recording_select_error != ""
    assert api._screen_recording_loaded_path is None


def test_unload_screen_recording_clears_loaded_path(recordings_dir):
    path = _touch_mp4(recordings_dir, "demo")
    api = Api()
    api.select_screen_recording_by_path(str(path))

    result = api.unload_screen_recording()

    assert result == {"ok": True}
    assert api._screen_recording_loaded_path is None
    assert api._screen_recording_unload_toast != ""


def test_unload_screen_recording_when_nothing_loaded_is_a_no_op(recordings_dir):
    api = Api()
    result = api.unload_screen_recording()
    assert result == {"ok": True}
    assert api._screen_recording_unload_toast == ""


# -- rename -------------------------------------------------------------------

def test_rename_screen_recording_renames_file_on_disk(recordings_dir):
    path = _touch_mp4(recordings_dir, "old_name")
    api = Api()

    result = api.rename_screen_recording(str(path), "new name")

    assert result == {"ok": True}
    assert not path.exists()
    new_path = recordings_dir / "new name.mp4"
    assert new_path.exists()
    assert "old_name" in api._screen_recording_action_toast
    assert "new name" in api._screen_recording_action_toast


def test_rename_screen_recording_updates_currently_loaded_path(recordings_dir):
    path = _touch_mp4(recordings_dir, "old_name")
    api = Api()
    api.select_screen_recording_by_path(str(path))

    api.rename_screen_recording(str(path), "new name")

    assert api._screen_recording_loaded_path == recordings_dir / "new name.mp4"


def test_rename_screen_recording_blank_name_is_an_error(recordings_dir):
    path = _touch_mp4(recordings_dir, "old_name")
    api = Api()

    result = api.rename_screen_recording(str(path), "   ")

    assert result == {"ok": False}
    assert api._screen_recording_action_error != ""
    assert path.exists()  # untouched


def test_rename_screen_recording_refuses_to_overwrite_a_different_recording(recordings_dir):
    old = _touch_mp4(recordings_dir, "old_name")
    _touch_mp4(recordings_dir, "taken_name")
    api = Api()

    result = api.rename_screen_recording(str(old), "taken_name")

    assert result == {"ok": False}
    assert "already exists" in api._screen_recording_action_error
    assert old.exists()  # untouched


def test_rename_screen_recording_missing_file_sets_error(recordings_dir):
    api = Api()
    result = api.rename_screen_recording(str(recordings_dir / "gone.mp4"), "new name")
    assert result == {"ok": False}
    assert api._screen_recording_action_error != ""


# -- delete ---------------------------------------------------------------

def test_delete_screen_recordings_removes_files(recordings_dir):
    a = _touch_mp4(recordings_dir, "a")
    b = _touch_mp4(recordings_dir, "b")
    api = Api()

    result = api.delete_screen_recordings([str(a), str(b)])

    assert result == {"ok": True}
    assert not a.exists()
    assert not b.exists()
    assert "2 recording" in api._screen_recording_action_toast


def test_delete_screen_recordings_unloads_if_the_loaded_one_is_deleted(recordings_dir):
    path = _touch_mp4(recordings_dir, "demo")
    api = Api()
    api.select_screen_recording_by_path(str(path))

    api.delete_screen_recordings([str(path)])

    assert api._screen_recording_loaded_path is None
    assert "demo" in api._screen_recording_unload_toast


def test_delete_screen_recordings_no_paths_is_an_error(recordings_dir):
    api = Api()
    result = api.delete_screen_recordings([])
    assert result == {"ok": False}
    assert api._screen_recording_action_error != ""


def test_delete_screen_recordings_refreshes_the_cache(recordings_dir):
    a = _touch_mp4(recordings_dir, "a")
    api = Api()
    api.refresh_screen_recording_list()
    assert len(api._screen_recordings_cache) == 1

    api.delete_screen_recordings([str(a)])

    assert api._screen_recordings_cache == []


# -- media serving ------------------------------------------------------------

def test_get_media_file_screen_recording_video_returns_loaded_path(recordings_dir):
    path = _touch_mp4(recordings_dir, "demo")
    api = Api()
    api.select_screen_recording_by_path(str(path))

    assert api.get_media_file("screen-recording-video") == path


def test_get_media_file_screen_recording_video_none_when_nothing_loaded(recordings_dir):
    api = Api()
    assert api.get_media_file("screen-recording-video") is None


# -- export logging (Activity Log) --------------------------------------------

def test_export_screen_recordings_remote_logs_a_screen_recording_entry(recordings_dir):
    path = _touch_mp4(recordings_dir, "demo")
    api = Api()
    api._expose_server.is_remote_call = lambda: True

    result = api.export_screen_recordings([str(path)])

    assert result["ok"] is True
    entry = api._log.entries_desc()[0]
    assert entry.section == "screen_recording"
    assert entry.action == "Export Screen Recording(s)"
    assert entry.status == "completed"
    assert "demo" in entry.name


def test_export_screen_recordings_no_selection_does_not_log(recordings_dir):
    api = Api()
    api._expose_server.is_remote_call = lambda: True

    result = api.export_screen_recordings([])

    assert result["ok"] is False
    assert api._log.entries_desc() == []


# -- state dict -----------------------------------------------------------

def test_screen_recording_state_dict_reflects_loaded_recording(recordings_dir):
    path = _touch_mp4(recordings_dir, "demo")
    api = Api()
    api.select_screen_recording_by_path(str(path))

    state = api._screen_recording_state_dict()

    assert state["loaded"] is True
    assert state["loadedName"] == "demo"
    assert state["loadedPath"] == str(path)


def test_screen_recording_state_dict_when_nothing_loaded(recordings_dir):
    api = Api()
    state = api._screen_recording_state_dict()
    assert state["loaded"] is False
    assert state["loadedName"] == ""
    assert state["videoUrl"] == ""


def test_screen_recording_video_url_changes_between_different_recordings(recordings_dir, monkeypatch):
    """Regression test: switching from one recording to a different one
    used to produce the exact same videoUrl string both times (see
    _media_url's own docstring for the full explanation) -- app.js's
    renderDebugVideo only reassigns the <video> element's src when the
    URL string itself changes, so this meant selecting a *different*
    recording silently kept showing whatever was first loaded. The
    fix appends the file's own mtime as a cache-busting query string,
    which must differ here since these are two separate files.
    """
    path_a = _touch_mp4(recordings_dir, "recording_a")
    time.sleep(0.05)  # ensure a distinguishable mtime from path_b
    path_b = _touch_mp4(recordings_dir, "recording_b")

    api = Api()
    monkeypatch.setattr(type(api._local_media_server), "port", property(lambda self: 12345))

    api.select_screen_recording_by_path(str(path_a))
    url_a = api._screen_recording_state_dict()["videoUrl"]

    api.select_screen_recording_by_path(str(path_b))
    url_b = api._screen_recording_state_dict()["videoUrl"]

    assert url_a != ""
    assert url_b != ""
    assert url_a != url_b


def test_screen_recording_video_url_stable_for_the_same_recording(recordings_dir, monkeypatch):
    """The other half of the same fix: re-selecting the *same* file
    (same content, same mtime) must produce the exact same URL both
    times -- app.js's renderDebugVideo relies on that to correctly
    skip restarting playback on an unrelated re-render."""
    path = _touch_mp4(recordings_dir, "recording_a")

    api = Api()
    monkeypatch.setattr(type(api._local_media_server), "port", property(lambda self: 12345))

    api.select_screen_recording_by_path(str(path))
    url_1 = api._screen_recording_state_dict()["videoUrl"]
    url_2 = api._screen_recording_state_dict()["videoUrl"]

    assert url_1 == url_2


def test_get_initial_state_includes_screen_recording_state(recordings_dir):
    api = Api()
    api._authenticated = True
    api._needs_setup = False
    state = api.get_initial_state()
    assert "screenRecordingState" in state
    assert "recordingList" in state["screenRecordingState"]
