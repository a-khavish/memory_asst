"""
Fixed, stable filesystem locations used by the GUI (and available to any
other caller that wants them) -- independent of whatever directory
`memory_asst` happens to be launched from, so the app always finds the
same task list no matter how it's started.
"""

from __future__ import annotations

from pathlib import Path

RECORDINGS_DIR = Path.home() / ".memory_asst" / "Recorded Tasks"
SAVED_QUEUES_DIR = Path.home() / ".memory_asst" / "Saved Queues"
# Play-time screen recordings (started/stopped by a screen_recording_
# start/stop special action during playback) live in their own folder,
# separate from RECORDINGS_DIR -- that folder holds task *definitions*
# (task.json, plus a debug recording.mp4 from the moment a task was
# Recorded); a recording made while *playing* a task later is runtime
# output, conceptually different, and can happen many times for the
# same task (e.g. a scheduled meeting recorded every day), so it can't
# share RECORDINGS_DIR's one-folder-per-task-definition layout either.
PLAY_RECORDINGS_DIR = Path.home() / ".memory_asst" / "Play Recordings"

# Where a self-managed ffmpeg download (see ffmpeg_installer.py) gets
# extracted to -- entirely separate from any system-installed ffmpeg
# that might also exist on PATH. Kept under this app's own data
# directory (not, say, next to the app's own code) so it survives an
# app update/reinstall and doesn't require write access to wherever
# the app itself happens to be installed.
FFMPEG_DIR = Path.home() / ".memory_asst" / "ffmpeg"

# Same self-managed-download approach as FFMPEG_DIR above, for the
# cloudflared binary Public Access (see tunnel.py) uses.
TUNNEL_DIR = Path.home() / ".memory_asst" / "tunnel"

# Same self-managed-download idea as FFMPEG_DIR/TUNNEL_DIR above, for a
# self-installed tesseract (see tesseract_installer.py) -- kept
# separate from wherever a system-wide tesseract install might already
# live, same "own it, don't touch anything outside this folder"
# contract as those two.
TESSERACT_DIR = Path.home() / ".memory_asst" / "tesseract"


def ensure_recordings_dir() -> Path:
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    return RECORDINGS_DIR


def ensure_saved_queues_dir() -> Path:
    SAVED_QUEUES_DIR.mkdir(parents=True, exist_ok=True)
    return SAVED_QUEUES_DIR


def ensure_play_recordings_dir() -> Path:
    PLAY_RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    return PLAY_RECORDINGS_DIR


# Key into ui_settings.py's generic per-user store (see that module's
# own docstring) for a user-chosen override of where screen recordings
# get saved -- the Screen Recording section's own "choose a different
# save location" picker (see webui_app.py's choose_screen_recording_
# save_dir). Absent/None means "use the default", i.e. PLAY_RECORDINGS_
# DIR above, unchanged from before this setting existed.
_SCREEN_RECORDING_SAVE_DIR_KEY = "screen_recording_save_dir"


def effective_play_recordings_dir() -> Path:
    """PLAY_RECORDINGS_DIR, or the user's own chosen override if one is
    set (see set_play_recordings_dir_override) -- this is what actually
    gets used at recording time (player.py's _start_play_recording) and
    for listing existing recordings (webui_app.py's
    _discover_screen_recordings), so a saved override takes effect
    immediately, no restart needed. A lazy import of ui_settings (not
    a module-level one) -- ui_settings has no need to know about
    paths.py, but importing it up top here would still work today;
    kept lazy purely so this small, otherwise dependency-free module
    doesn't gain an unconditional import for a single narrow use."""
    from . import ui_settings
    override = ui_settings.get(_SCREEN_RECORDING_SAVE_DIR_KEY)
    if override:
        try:
            return Path(override)
        except (TypeError, ValueError):
            pass
    return PLAY_RECORDINGS_DIR


def ensure_effective_play_recordings_dir() -> Path:
    d = effective_play_recordings_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def set_play_recordings_dir_override(path_str: "str | None") -> bool:
    """Persists (or clears, if path_str is falsy) the user's chosen
    override -- see effective_play_recordings_dir. Returns whatever
    ui_settings.set returns (True on a successful write)."""
    from . import ui_settings
    return ui_settings.set(_SCREEN_RECORDING_SAVE_DIR_KEY, path_str or None)


def ensure_ffmpeg_dir() -> Path:
    FFMPEG_DIR.mkdir(parents=True, exist_ok=True)
    return FFMPEG_DIR


def ensure_tesseract_dir() -> Path:
    TESSERACT_DIR.mkdir(parents=True, exist_ok=True)
    return TESSERACT_DIR


def ensure_tunnel_dir() -> Path:
    TUNNEL_DIR.mkdir(parents=True, exist_ok=True)
    return TUNNEL_DIR
