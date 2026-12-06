import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from memory_asst.screen_recorder import (
    QUALITY_PRESETS,
    DEFAULT_QUALITY_INDEX,
    MIN_FRAMERATE,
    MAX_FRAMERATE,
    DEFAULT_FRAMERATE,
    IN_PROGRESS_MARKER_SUFFIX,
    crf_for_quality_index,
    find_ffmpeg,
    scan_and_repair_orphaned_recordings,
    ScreenRecorder,
)

_REAL_FFMPEG = shutil.which("ffmpeg")
_HAS_DISPLAY = bool(os.environ.get("DISPLAY"))
_requires_real_capture = pytest.mark.skipif(
    not (_REAL_FFMPEG and _HAS_DISPLAY),
    reason="needs a real ffmpeg binary and an X11 DISPLAY to actually capture a screen")

# Looked up on PATH in its own right, NOT derived from _REAL_FFMPEG by
# string substitution. The two are packaged together often enough to
# make that tempting, and it is wrong twice over: they need not live in
# the same directory (a locally-built ffmpeg in /usr/local/bin next to
# a distro ffprobe in /usr/bin is enough to break it, and that is a
# real configuration this failed on), and a path that contains the
# substring "ffmpeg" anywhere else -- /opt/ffmpeg/bin/ffmpeg -- gets
# mangled into a directory that never existed.
_REAL_FFPROBE = shutil.which("ffprobe")
_requires_ffprobe = pytest.mark.skipif(
    not _REAL_FFPROBE,
    reason="needs a real ffprobe binary to inspect the produced file")


# -- quality preset mapping ------------------------------------------------

def test_quality_presets_are_ordered_smallest_to_highest():
    # CRF is libx264's inverse-quality scale (lower = higher quality) --
    # this asserts the slider's index-0-to-last really does go from
    # "smallest file" to "highest quality", not the other way round.
    crfs = [p.crf for p in QUALITY_PRESETS]
    assert crfs == sorted(crfs, reverse=True)


def test_default_quality_index_is_balanced():
    assert QUALITY_PRESETS[DEFAULT_QUALITY_INDEX].label == "Balanced"


def test_crf_for_quality_index_exact_values():
    for i, preset in enumerate(QUALITY_PRESETS):
        assert crf_for_quality_index(i) == preset.crf


def test_crf_for_quality_index_clamps_out_of_range():
    assert crf_for_quality_index(-5) == QUALITY_PRESETS[0].crf
    assert crf_for_quality_index(999) == QUALITY_PRESETS[-1].crf


# -- framerate bounds -------------------------------------------------------

def test_framerate_default_within_bounds():
    assert MIN_FRAMERATE <= DEFAULT_FRAMERATE <= MAX_FRAMERATE


def test_framerate_max_is_60():
    # Explicitly requested: "make the framerate slider a bit higher
    # quality like 60 fps" -- locks in the raised ceiling so a future
    # change doesn't silently quietly lower it again.
    assert MAX_FRAMERATE == 60


# -- ffmpeg discovery ---------------------------------------------------

def test_find_ffmpeg_returns_none_or_a_path(monkeypatch):
    import shutil as _shutil
    monkeypatch.setattr(_shutil, "which", lambda name: None)
    assert find_ffmpeg() is None

    monkeypatch.setattr(_shutil, "which", lambda name: "/usr/bin/ffmpeg")
    assert find_ffmpeg() == "/usr/bin/ffmpeg"


# -- ScreenRecorder.start() failure paths (no real ffmpeg needed) -----------

def test_screen_recorder_start_fails_cleanly_without_ffmpeg(monkeypatch, tmp_path):
    import memory_asst.screen_recorder as sr
    monkeypatch.setattr(sr, "find_ffmpeg", lambda: None)
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "v.mp4", audio_tmp_path=tmp_path / "a.wav",
        final_path=tmp_path / "recording.mp4",
    )
    ok, message = rec.start()
    assert ok is False
    assert "ffmpeg" in message.lower()


def test_screen_recorder_stop_without_start_reports_no_video(tmp_path):
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "v.mp4", audio_tmp_path=tmp_path / "a.wav",
        final_path=tmp_path / "recording.mp4",
    )
    ok, message = rec.stop()
    assert ok is False
    assert "no video" in message.lower()


# -- "both" audio mode: path derivation and mux-path selection --------------

def test_both_mode_derives_two_distinct_audio_paths(tmp_path):
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "v.mp4", audio_tmp_path=tmp_path / "a.wav",
        final_path=tmp_path / "recording.mp4", audio_mode="both",
    )
    internal_path = rec._internal_audio_path()
    mic_path = rec._mic_audio_path()
    assert internal_path != mic_path
    assert internal_path.name == "a_internal.wav"
    assert mic_path.name == "a_mic.wav"


def test_stop_uses_single_mux_when_only_one_audio_file_present(tmp_path, monkeypatch):
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "v.mp4", audio_tmp_path=tmp_path / "a.wav",
        final_path=tmp_path / "recording.mp4", audio_mode="internal",
    )
    # Simulate a completed capture: video + one audio file on disk, no
    # real ffmpeg/audio process ever started (this only tests stop()'s
    # own routing logic, not actual capture).
    (tmp_path / "v.mp4").write_bytes(b"fake video data")
    rec.audio_tmp_path.write_bytes(b"x" * 100)  # > 44-byte WAV-header threshold
    rec._audio_recorders = [(_NoopRecorder(), rec.audio_tmp_path)]

    calls = []
    monkeypatch.setattr(rec, "_mux_single", lambda ffmpeg, path: (calls.append(("single", path)), (True, None))[1])
    monkeypatch.setattr(rec, "_mux_mixed", lambda ffmpeg, paths: (calls.append(("mixed", paths)), (True, None))[1])
    rec.stop()
    assert calls == [("single", rec.audio_tmp_path)]


def test_stop_uses_mixed_mux_when_two_audio_files_present(tmp_path, monkeypatch):
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "v.mp4", audio_tmp_path=tmp_path / "a.wav",
        final_path=tmp_path / "recording.mp4", audio_mode="both",
    )
    (tmp_path / "v.mp4").write_bytes(b"fake video data")
    internal_path = rec._internal_audio_path()
    mic_path = rec._mic_audio_path()
    internal_path.write_bytes(b"x" * 100)
    mic_path.write_bytes(b"x" * 100)
    rec._audio_recorders = [(_NoopRecorder(), internal_path), (_NoopRecorder(), mic_path)]

    calls = []
    monkeypatch.setattr(rec, "_mux_single", lambda ffmpeg, path: (calls.append(("single", path)), (True, None))[1])
    monkeypatch.setattr(rec, "_mux_mixed", lambda ffmpeg, paths: (calls.append(("mixed", paths)), (True, None))[1])
    rec.stop()
    assert calls == [("mixed", [internal_path, mic_path])]


class _NoopRecorder:
    def stop(self):
        pass


# -- orphaned-in-progress-marker lifecycle (no real ffmpeg needed) ----------

def test_start_writes_marker_and_stop_removes_it(monkeypatch, tmp_path):
    """The marker exists the instant ffmpeg is (believed to be)
    running, and is gone again once stop() has been reached at all --
    see ScreenRecorder's own _marker_path docstring for why "reached",
    not "succeeded", is the right condition."""
    import memory_asst.screen_recorder as sr

    class _FakePopen:
        pid = 4242
        stdin = None
        def wait(self, timeout=None):
            return 0
        def kill(self):
            pass

    monkeypatch.setattr(sr.subprocess, "Popen", lambda *a, **k: _FakePopen())
    monkeypatch.setattr(sr, "find_ffmpeg", lambda: "/usr/bin/ffmpeg")
    final_path = tmp_path / "recording.mp4"
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "v.mp4", audio_tmp_path=tmp_path / "a.wav",
        final_path=final_path,
    )
    ok, _ = rec.start()
    assert ok is True
    marker = final_path.with_name(final_path.name + IN_PROGRESS_MARKER_SUFFIX)
    assert marker.is_file()
    info = json.loads(marker.read_text())
    assert info["final_path"] == str(final_path)
    assert info["video_tmp_path"] == str(rec.video_tmp_path)
    assert info["pid"] == 4242

    (tmp_path / "v.mp4").write_bytes(b"fake video data")  # so stop() has something to finalize
    rec.stop()
    assert not marker.is_file()


def test_marker_removed_even_when_stop_fails_to_finalize(monkeypatch, tmp_path):
    """A person's own Stop click (or _abort_screen_recording) reaching
    this recording is a completely different situation from the
    process vanishing outright -- so the marker comes off even when
    stop() itself reports failure (no video file at all, here)."""
    import memory_asst.screen_recorder as sr

    class _FakePopen:
        pid = 1
        stdin = None
        def wait(self, timeout=None):
            return 0
        def kill(self):
            pass

    monkeypatch.setattr(sr.subprocess, "Popen", lambda *a, **k: _FakePopen())
    monkeypatch.setattr(sr, "find_ffmpeg", lambda: "/usr/bin/ffmpeg")
    final_path = tmp_path / "recording.mp4"
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "v.mp4", audio_tmp_path=tmp_path / "a.wav",
        final_path=final_path,
    )
    rec.start()
    marker = final_path.with_name(final_path.name + IN_PROGRESS_MARKER_SUFFIX)
    assert marker.is_file()

    ok, message = rec.stop()  # v.mp4 was never actually written -- fails
    assert ok is False
    assert "no video" in message.lower()
    assert not marker.is_file()


def test_no_marker_written_when_ffmpeg_never_actually_started(tmp_path):
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "v.mp4", audio_tmp_path=tmp_path / "a.wav",
        final_path=tmp_path / "recording.mp4",
    )
    rec.stop()  # never start()ed at all -- must not raise, no marker to clean up
    assert rec._marker_path is None


# -- scan_and_repair_orphaned_recordings: the launch-time repair scan -------

def test_scan_finds_nothing_when_no_markers_exist(tmp_path):
    assert scan_and_repair_orphaned_recordings([tmp_path]) == []


def test_scan_ignores_a_nonexistent_search_dir():
    assert scan_and_repair_orphaned_recordings([Path("/no/such/dir/at/all")]) == []


def test_scan_handles_an_unreadable_marker_file_without_crashing(tmp_path):
    final_path = tmp_path / "recording.mp4"
    marker = final_path.with_name(final_path.name + IN_PROGRESS_MARKER_SUFFIX)
    marker.write_text("{not valid json at all")
    results = scan_and_repair_orphaned_recordings([tmp_path])
    assert len(results) == 1
    assert results[0]["outcome"] == "unrepairable"
    assert not marker.is_file()  # never re-attempted on a future launch


def test_scan_flags_a_zero_byte_video_as_unrepairable_without_deleting_it(tmp_path):
    """Stands in for "the marker's own target is genuinely
    unrecoverable" -- a zero-byte file has nothing ffmpeg could ever
    remux, and this must be recognized (and handled) without ever
    invoking a real ffmpeg process, without crashing, and without
    deleting the user's (admittedly empty) file."""
    final_path = tmp_path / "recording.mp4"
    video_tmp = tmp_path / "_recording_tmp.mp4"
    video_tmp.write_bytes(b"")
    marker = final_path.with_name(final_path.name + IN_PROGRESS_MARKER_SUFFIX)
    marker.write_text(json.dumps({
        "video_tmp_path": str(video_tmp), "final_path": str(final_path),
        "pid": 999, "started_at": "2026-01-01T00:00:00",
    }))

    results = scan_and_repair_orphaned_recordings([tmp_path])

    assert results == [{
        "outcome": "unrepairable", "display_name": tmp_path.name,
        "path": str(final_path),
    }]
    assert not marker.is_file()
    assert not final_path.exists()  # repair never produced a real output
    corrupt_path = tmp_path / "recording_recording-may-be-corrupt.mp4"
    assert corrupt_path.is_file()  # the (empty) footage was kept, not deleted


def test_scan_flags_garbage_bytes_as_unrepairable(tmp_path):
    """A nonzero-size but totally-non-video file -- ffmpeg's remux
    attempt itself fails (nonzero exit), which must be handled exactly
    like the zero-byte case: flagged, not deleted, no crash."""
    final_path = tmp_path / "recording.mp4"
    video_tmp = tmp_path / "_recording_tmp.mp4"
    video_tmp.write_bytes(b"this is not a video file, just garbage bytes" * 20)
    marker = final_path.with_name(final_path.name + IN_PROGRESS_MARKER_SUFFIX)
    marker.write_text(json.dumps({
        "video_tmp_path": str(video_tmp), "final_path": str(final_path),
        "pid": 999, "started_at": "2026-01-01T00:00:00",
    }))

    results = scan_and_repair_orphaned_recordings([tmp_path])

    assert len(results) == 1
    assert results[0]["outcome"] == "unrepairable"
    assert not marker.is_file()
    corrupt_path = tmp_path / "recording_recording-may-be-corrupt.mp4"
    assert corrupt_path.is_file()
    assert corrupt_path.read_bytes().startswith(b"this is not a video")


def test_scan_is_unrepairable_when_ffmpeg_is_unavailable(monkeypatch, tmp_path):
    import memory_asst.screen_recorder as sr
    monkeypatch.setattr(sr, "find_ffmpeg", lambda: None)
    final_path = tmp_path / "recording.mp4"
    video_tmp = tmp_path / "_recording_tmp.mp4"
    video_tmp.write_bytes(b"some real-looking bytes")
    marker = final_path.with_name(final_path.name + IN_PROGRESS_MARKER_SUFFIX)
    marker.write_text(json.dumps({
        "video_tmp_path": str(video_tmp), "final_path": str(final_path),
        "pid": 999, "started_at": "2026-01-01T00:00:00",
    }))

    results = scan_and_repair_orphaned_recordings([tmp_path])
    assert results[0]["outcome"] == "unrepairable"


def test_scan_uses_parent_folder_name_for_a_plain_recording_mp4(tmp_path):
    """Both the Record screen's own manual recordings and every Play-
    time screen_recording_start/stop step land at a file literally
    named "recording.mp4" -- the display name a person actually
    recognizes it by is the task's own folder name, not the generic
    filename repeated for every single one of them."""
    task_dir = tmp_path / "my_login_flow"
    task_dir.mkdir()
    final_path = task_dir / "recording.mp4"
    video_tmp = task_dir / "_recording_tmp.mp4"
    video_tmp.write_bytes(b"")
    marker = final_path.with_name(final_path.name + IN_PROGRESS_MARKER_SUFFIX)
    marker.write_text(json.dumps({
        "video_tmp_path": str(video_tmp), "final_path": str(final_path),
        "pid": 1, "started_at": "x",
    }))
    results = scan_and_repair_orphaned_recordings([tmp_path])
    assert results[0]["display_name"] == "my_login_flow"


# -- the real, load-bearing case: a genuinely killed ffmpeg encode ----------
#
# Everything above exercises the marker/scan bookkeeping with fabricated
# stand-ins for a broken file, per this project's own usual "logic can be
# tested with fakes, but the one thing that must be proven against the
# real tool is the real tool's own behavior" split (see session_lock.py's
# own "Verification honesty" docstring section for the same principle
# applied elsewhere). This one test instead starts a REAL ffmpeg process
# via ScreenRecorder.start() against the sandbox's own real X11 display,
# lets it capture for a few real seconds, then SIGKILLs it outright --
# reproducing an actual power-loss/crash mid-recording, not a simulation
# of one -- and confirms scan_and_repair_orphaned_recordings() can
# genuinely recover it, verified via a real ffprobe call reporting a real,
# nonzero duration on the repaired output.

@_requires_real_capture
@_requires_ffprobe
def test_scan_repairs_a_real_recording_killed_mid_capture(tmp_path):
    final_path = tmp_path / "recording.mp4"
    rec = ScreenRecorder(
        video_tmp_path=tmp_path / "_recording_tmp.mp4",
        audio_tmp_path=tmp_path / "_audio_tmp.wav",
        final_path=final_path,
        framerate=10, crf=30, audio_mode="none",
    )
    ok, message = rec.start()
    assert ok, message
    marker = final_path.with_name(final_path.name + IN_PROGRESS_MARKER_SUFFIX)
    assert marker.is_file()  # in progress, on disk, exactly as a real crash would leave it

    time.sleep(4)  # let ffmpeg actually capture and flush at least one fragment
    os.kill(rec._ffmpeg_proc.pid, 9)  # SIGKILL -- no chance for graceful shutdown at all
    # Give the OS a moment to actually release the file handle/flush
    # whatever the kernel itself still had buffered for this process.
    for _ in range(20):
        if rec.video_tmp_path.exists() and rec.video_tmp_path.stat().st_size > 0:
            break
        time.sleep(0.1)
    assert rec.video_tmp_path.exists()
    assert rec.video_tmp_path.stat().st_size > 0
    assert not final_path.exists()  # stop() never ran -- nothing finalized yet

    results = scan_and_repair_orphaned_recordings([tmp_path])

    assert results == [{
        "outcome": "repaired", "display_name": tmp_path.name, "path": str(final_path),
    }]
    assert not marker.is_file()
    assert final_path.is_file()

    verify = subprocess.run(
        [_REAL_FFPROBE, "-v", "error",
         "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(final_path)],
        capture_output=True, text=True,
    )
    assert verify.returncode == 0
    assert float(verify.stdout.strip()) > 0.0
