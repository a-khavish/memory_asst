"""
memory_asst web UI -- launched via `memory_asst --launch`.

One window, one process, one hotkey listener for the app's entire
lifetime. A sidebar switches which of three independent sections
(Record / Play / Describe) is visible; all three keep their own state
regardless of which is currently shown, so e.g. a recording in
progress keeps running (with a status dot on its sidebar entry) while
you go pick a task to play in another section. Play and Describe each
have their own file picker and their own loaded task -- deliberately
not shared, so switching to Describe never disturbs what's queued up
to Play.

Replaces the old Tkinter GUI (gui.py, kept for reference/tests only)
with an HTML/CSS/JS front end rendered in a native OS webview window
via `pywebview`, so styling/animation work happens in real CSS instead
of ttk's style API.

Architecture -- this is a hybrid, and has to be:
    - pywebview's JS sandbox has no API for OS-level global keyboard
      hooks or synthetic mouse/keyboard injection. Recorder, Player,
      Task, hotkey_process, and sound are all completely unchanged from
      before and still do all of that native work.
    - The `Api` class below is what JS calls into (via
      `pywebview.api.method_name(...)`, see webui/app.js) to trigger
      actions, and what pushes state back out to JS (via
      `window.evaluate_js(...)`) whenever something changes -- on a
      button click, a countdown tick, a background worker thread
      finishing a step, or a hotkey firing from the separate hotkey
      process. Unlike Tkinter, evaluate_js is safe to call from any
      thread, so there's no equivalent of the old `root.after(0, fn)`
      marshaling dance needed here.

State model: Python always pushes a full state snapshot for whichever
section changed (see _record_state_dict / _play_state_dict /
_describe_state_dict); JS never computes UI state on its own, just
renders what it's given, regardless of which section happens to be
visible at that moment. This avoids the class of bug where the
displayed state quietly disagrees with the backend's actual state --
and it's also what makes "recording keeps going in the background
while you're on another tab" work for free: the backend doesn't care
what's currently visible.

Hotkeys are intentionally NOT gated on "is that section currently
visible" -- Ctrl+Alt+Shift+R starts a recording (reading the Record
section's form values out of the DOM, which still exist even while
that section is hidden) regardless of which sidebar tab you're looking
at, and switches the visible section to Record so you can see the
countdown. Same idea for Play/Stop-play.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import math
import multiprocessing as mp
import os
import platform
import re
import secrets
import shutil
import sys
import tempfile
import zipfile
import traceback
import queue
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import List, Optional

import webview

from . import hotkeys as _hotkeys
from . import sound as _sound
from . import playback_settings as _playback_settings
from . import schedule_persistence as _schedule_persistence
from . import task_hotkey_persistence as _task_hotkey_persistence
from . import recurrence as _recurrence
from . import background_settings as _background_settings
from . import ui_settings as _ui_settings
from . import notifications as _notifications
from . import session_lock as _session_lock
from . import autostart as _autostart
from . import display_server as _display_server
from . import uninstall as _uninstall
from . import tray as _tray
from .gui_helpers import sanitize_folder_name as _sanitize_folder_name
from .gui_helpers import sanitize_task_folder_name as _sanitize_task_folder_name
from .gui_helpers import parse_delay as _parse_delay
from .gui_helpers import format_steps_plain as _format_steps_plain
from .gui_helpers import format_steps_structured as _format_steps_structured
from .gui_helpers import ACTION_TYPE_LABELS as _ACTION_TYPE_LABELS
from .gui_helpers import parse_repeat_count as _parse_repeat_count
from .gui_helpers import parse_clock_time_fields as _parse_clock_time_fields
from .gui_helpers import parse_date_fields as _parse_date_fields
from .gui_helpers import compute_schedule_window as _compute_schedule_window
from .gui_helpers import format_hms as _format_hms
from .gui_helpers import format_12h as _format_12h
from .gui_helpers import validate_swap_positions as _validate_swap_positions
from .gui_helpers import swap_list_positions as _swap_list_positions
from .gui_helpers import shift_event_times as _shift_event_times
from .gui_helpers import swap_adjacent_events as _swap_adjacent_events
from .gui_helpers import swap_event_spans as _swap_event_spans
from .gui_helpers import gap_before_event as _gap_before_event
from .activity_log import ActivityLog
from .hotkey_process import run_hotkey_process
from .diagnostics import log_lifecycle_event as _log_hotkey_lifecycle_event_impl
from .paths import RECORDINGS_DIR, ensure_recordings_dir
from .paths import SAVED_QUEUES_DIR, ensure_saved_queues_dir
from .paths import PLAY_RECORDINGS_DIR, ensure_play_recordings_dir
from .paths import set_play_recordings_dir_override as _set_play_recordings_dir_override


def _effective_play_recordings_dir() -> Path:
    """Same idea as paths.py's own effective_play_recordings_dir, but
    reading THIS module's own PLAY_RECORDINGS_DIR name rather than
    paths.py's -- existing tests monkeypatch webui_app.PLAY_RECORDINGS_
    DIR directly (see test_screen_recording_section.py's own
    recordings_dir fixture) to point discovery at an isolated temp
    dir; reading paths.PLAY_RECORDINGS_DIR here instead would silently
    stop honoring that patch. player.py (a different module, no such
    test patching pattern) still uses paths.py's own version directly."""
    override = _ui_settings.get("screen_recording_save_dir")
    if override:
        try:
            return Path(override)
        except (TypeError, ValueError):
            pass
    return PLAY_RECORDINGS_DIR
from .platform_setup import ensure_dpi_awareness
from .recorder import Recorder, normalize_event_timings, _MODIFIER_CANONICAL
from .task import Task
from .task import snapshot_known_locations, known_locations_changed
from .task import PRIORITY_LEVELS as _PRIORITY_LEVELS
from .task import PRIORITY_ORDER as _PRIORITY_ORDER
from .task import DEFAULT_PRIORITY as _DEFAULT_PRIORITY
from .events import ClickEvent, DragEvent, ScrollEvent, MoveEvent, KeyEvent, TypedTextEvent, SpecialActionEvent
from .events import ImageRecognitionEvent, ImageRecognitionAction, OcrTextEvent, ScrollDirectionConfig, WaitEvent
from .events import CaptureTextEvent
from .events import Condition, IfEvent, ElseIfEvent, ElseEvent, EndIfEvent, _CONDITION_OPERATORS
from .events import LoopStartEvent, LoopEndEvent
from .events import event_from_dict
from .events import region_to_relative
from .player import Player, _find_matching_end_if, _find_matching_loop_end, _find_matching_loop_start
from . import screen_recorder as _screen_recorder
from . import ffmpeg_installer as _ffmpeg_installer
from . import tesseract_installer as _tesseract_installer
from . import tunnel as _tunnel
from . import special_actions
from . import overlay as _overlay
from . import ocr as _ocr
from . import match_history
from . import auth as _auth
from . import expose_api as _expose_api

_ASSETS_DIR = Path(__file__).parent / "webui"
_ICON_ICO_PATH = Path(__file__).parent / "assets" / "icon.ico"
_ICON_PNG_PATH = Path(__file__).parent / "assets" / "icon.png"

WINDOW_WIDTH = 680
WINDOW_HEIGHT = 580
_HOTKEY_MAX_AUTO_RESTARTS = 5
# See pause_resume_record's own docstring for the full "why" -- the
# brief window between the Screen IR/OCR window visibly closing and
# self._screen_ir_active actually catching up, on its own worker
# thread. 1.5s is generous relative to how fast that flag normally
# flips (a handful of Python call frames unwinding, not anything
# waiting on real I/O or user input) while still being short enough
# that it can never be mistaken for "the window is genuinely still
# open" -- a person still actively using that window keeps this flag
# True far longer than this.
_SCREEN_IR_CLOSE_GRACE_S = 1.5

# How far ahead of a scheduled item's own start time to send the
# "starting soon" notification -- see _schedule_worker's own lead-time
# check. Long enough to actually notice and react (step away from
# something you're in the middle of, or cancel the item if the timing
# turns out to be wrong) without being so early it reads as noise long
# before it's actually relevant.
_SCHEDULE_NOTIFICATION_LEAD_SECONDS = 5 * 60
_PLAY_CANCEL_POLL_S = 0.1
_RECORD_POLL_S = 0.25

# Send Public URL via WhatsApp/Email (Public Access's own automated-
# send feature) -- the exact task names these two slots look for.
# Deliberately a plain, fixed dict (not user-editable) -- the whole
# point is a stable, documented name someone can record a task under,
# not a configurable pairing that could itself drift out of sync with
# whatever the frontend's own instructions say to type. See
# _send_link_task_qualification's own docstring for what else a task
# under one of these names actually needs (Extreme priority) before
# its checkbox becomes usable, and _send_link_worker for the actual
# send mechanism these names feed into.
SEND_LINK_TASK_NAMES = {
    "whatsapp": "Send public URL via WhatsApp",
    "email": "Send public URL via Email",
}

# How long a newly-seen public URL has to sit unchanged before the
# Send Link sequence actually triggers for it -- see
# Api._maybe_trigger_send_link. Guards against a tunnel restarting a
# few times in quick succession (a flaky network reconnecting, say)
# firing off a WhatsApp/Email send for an intermediate URL that's
# already dead again a moment later.
_SEND_LINK_DEBOUNCE_SECONDS = 3.0


def _copy_url_to_clipboard(url: str) -> bool:
    """Puts `url` on the OS clipboard immediately before playing a
    Send Link task -- returns True if it actually worked. Never
    raises: a missing clipboard manager (a minimal/headless Linux
    setup with no clipboard tool installed, say) must not crash the
    whole send sequence -- just mean this one attempt logs a real,
    honest failure (see Api._run_one_send_link_task) instead of
    silently sending a stale or empty paste."""
    try:
        import pyperclip
        pyperclip.copy(url)
        return True
    except Exception:
        return False


def _resolve_icon_path() -> Optional[str]:
    """Pick the right icon file for whichever webview backend is about
    to load it. This matters more than it looks: pywebview's Windows
    (WinForms) backend loads the icon via .NET's
    `System.Drawing.Icon(path)`, which -- unlike GTK's
    `set_icon_from_file` or Cocoa's `NSImage` -- only accepts a genuine
    .ico file and throws an unrecoverable, uncatchable-from-Python
    "must be a picture that can be used as an Icon" exception on a
    plain .png (this crashed the app outright on Windows before this
    fix). GTK and Cocoa are both fine with .png, so only Windows needs
    the .ico variant.

    MEMORY_ASST_NO_ICON=1 skips icon loading altogether -- an escape
    hatch in case an unusual Windows/.NET combination still can't load
    even a well-formed .ico (untested here since this project has no
    access to real Windows hardware to verify against; an icon is
    cosmetic and never worth a crash over)."""
    import os
    import platform
    if os.environ.get("MEMORY_ASST_NO_ICON") == "1":
        return None
    candidate = _ICON_ICO_PATH if platform.system() == "Windows" else _ICON_PNG_PATH
    if candidate.exists():
        return str(candidate)
    # Fall back to whichever icon file does exist rather than crashing
    # over a missing/renamed asset -- an icon is cosmetic, never worth
    # blocking startup over.
    for fallback in (_ICON_PNG_PATH, _ICON_ICO_PATH):
        if fallback.exists():
            return str(fallback)
    return None


def _format_hhmmss(total_seconds) -> str:
    """Formats a duration in seconds as HH:MM:SS -- the inverse of
    app.js's parseDurationToSeconds, used for the confirmation toast
    after insert_screen_recording_with_duration so it echoes back a
    normalized version of whatever the person typed (e.g. "5:30"
    becomes "00:05:30"), matching the field's own placeholder format."""
    total_seconds = int(round(total_seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _discover_recorded_tasks() -> list:
    """Lightweight listing of every recorded task under RECORDINGS_DIR,
    newest first -- both the new folder-per-task layout
    (<folder>/task.json, see begin_record/stop_record) and an old flat
    <name>.json predating that restructure, side by side transparently.

    Deliberately does NOT go through Task.load(): that parses every
    event into its dataclass, real work this listing has no use for
    and that scales with how much was recorded, not how many tasks
    exist -- a raw json.loads() just to read two string fields keeps
    this cheap regardless of how large individual recordings are, which
    matters since (unlike the microphone list this mirrors the caching
    strategy of) this can plausibly be re-run somewhat often as tasks
    are added.

    A task file that fails to parse is skipped, not raised -- one
    corrupt/in-progress-write file shouldn't take the whole picker
    down; there's nothing a caller could usefully do differently for
    one bad entry anyway."""
    tasks = []

    def _peek(json_path: Path):
        try:
            data = json.loads(json_path.read_text())
        except (OSError, ValueError):
            return
        tasks.append({
            "path": str(json_path),
            "name": data.get("name") or json_path.stem,
            "createdAt": data.get("created_at") or "",
            # A task file saved before this field existed has no
            # "priority" key at all -- falls back to the same safe
            # bottom tier Task.load's own validation already applies,
            # rather than a raw .get(..., None) that could hand an
            # invalid/missing value straight to anything sorting by
            # this (see webui_app.py's own _schedule_worker).
            "priority": data.get("priority") if data.get("priority") in _PRIORITY_LEVELS else "low",
            # Whether this task has opted in to being paused mid-run
            # for a higher-priority scheduled item -- see task.py's
            # own docstring on why this is per-task, not global, and
            # _schedule_worker's own preemption logic for the actual
            # mechanism this gates.
            "allowInterrupt": bool(data.get("allow_interrupt", False)),
        })

    if not RECORDINGS_DIR.is_dir():
        return tasks
    for entry in RECORDINGS_DIR.iterdir():
        if entry.is_dir():
            candidate = entry / "task.json"
            if candidate.is_file():
                _peek(candidate)
        elif entry.suffix == ".json":
            _peek(entry)

    tasks.sort(key=lambda t: t["createdAt"], reverse=True)
    return tasks


# Kept for every task individually (not a single global cap) -- an
# actively-edited task naturally accumulates snapshots faster than one
# barely touched, and each should get its own budget rather than
# competing for a shared one.
_MAX_TASK_VERSIONS = 20


def _snapshot_task_version_before_overwrite(task_json_path: Path) -> None:
    """Called right before save_edit_task overwrites an existing
    task.json in place -- copies whatever is CURRENTLY on disk (the
    pre-save version, about to be replaced) into a versions/ subfolder
    right next to it, named with a timestamp, before the overwrite
    happens. A brand-new task being saved for the first time has
    nothing on disk yet to snapshot (task_json_path won't exist) --
    that's not an error, just nothing to do here.

    Prunes down to the most recent _MAX_TASK_VERSIONS afterward so this
    can't grow unbounded over a task's lifetime -- oldest snapshots
    (by filename, which sorts chronologically) are the ones dropped."""
    try:
        if not task_json_path.is_file():
            return
        versions_dir = task_json_path.parent / "versions"
        versions_dir.mkdir(parents=True, exist_ok=True)
        # Colons aren't safe in filenames on Windows -- dashes in the
        # time portion instead, same "sanitize for the filesystem"
        # concern every other timestamp-in-a-filename spot in this
        # app already has to deal with.
        stamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
        dest = versions_dir / f"task_{stamp}.json"
        n = 2
        while dest.exists():  # two saves within the same second -- disambiguate rather than clobber
            dest = versions_dir / f"task_{stamp}_{n}.json"
            n += 1
        shutil.copyfile(task_json_path, dest)

        snapshots = sorted(versions_dir.glob("task_*.json"))
        excess = len(snapshots) - _MAX_TASK_VERSIONS
        if excess > 0:
            for old in snapshots[:excess]:
                old.unlink(missing_ok=True)
    except OSError:
        # Version history is a convenience on top of the real save,
        # not a precondition for it -- a failure here (disk full,
        # permissions) must never block save_edit_task's own actual
        # save from proceeding.
        pass


def _discover_screen_recordings() -> list:
    """Lightweight listing of every screen recording captured via a
    Start/Stop Screen Recording special action during playback (see
    player.py's _start_play_recording), newest first. Unlike
    _discover_recorded_tasks there's no JSON metadata to peek at --
    each recording is just a single .mp4 file sitting directly under
    PLAY_RECORDINGS_DIR -- so the display name is simply the filename
    (without its extension), and "created" comes from the file's own
    mtime rather than a stored field.

    A file that vanishes or can't be stat()'d between the directory
    listing and the stat() call (e.g. deleted by something else at
    that exact moment) is skipped rather than raised, the same
    "one bad entry shouldn't take the whole picker down" reasoning
    _discover_recorded_tasks already uses for a corrupt task.json."""
    recordings = []
    recordings_dir = _effective_play_recordings_dir()
    if not recordings_dir.is_dir():
        return recordings
    for entry in recordings_dir.iterdir():
        if not entry.is_file() or entry.suffix.lower() != ".mp4":
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue
        # The ".json" sidecar Player._start_play_recording writes
        # alongside the recording (see that method's own comment) --
        # optional, so an older recording (or one whose sidecar
        # couldn't be written for some reason) still lists fine, just
        # without these extra details (item 5's own "reuse whatever
        # recording-metadata is already tracked, or persist a small
        # record" requirement).
        meta = {}
        sidecar = entry.with_suffix(".json")
        if sidecar.is_file():
            try:
                meta = json.loads(sidecar.read_text())
            except (OSError, ValueError):
                meta = {}
        recordings.append({
            "path": str(entry),
            "name": entry.stem,
            "createdAt": datetime.fromtimestamp(stat.st_mtime).isoformat(),
            "sizeBytes": stat.st_size,
            "audioMode": meta.get("audioMode"),
            "framerate": meta.get("framerate"),
            "qualityIndex": meta.get("qualityIndex"),
            "fixedDurationSeconds": meta.get("fixedDurationSeconds"),
            "taskName": meta.get("taskName"),
        })
    recordings.sort(key=lambda r: r["createdAt"], reverse=True)
    return recordings


def _discover_saved_queues() -> list:
    """Lightweight listing of every saved queue under SAVED_QUEUES_DIR,
    newest first -- same "peek without fully loading" approach as
    _discover_recorded_tasks (and for the same reason: a queue's own
    manifest.json can reference several task files, and there's no
    need to load any of them just to list the queue's name and date).

    Queues saved before this feature existed have no "name"/
    "created_at" fields in their manifest (see save_queue) -- name
    falls back to the folder name (always accurate, since that's what
    the folder was actually named at save time), and created_at falls
    back to the folder's own filesystem modification time so sorting
    by date still works sensibly for old queues, just slightly less
    precisely (mtime reflects last-saved, not first-created, for a
    queue re-saved under the same name -- acceptable, since re-saving
    is itself a form of "this is current as of now")."""
    queues = []
    if not SAVED_QUEUES_DIR.is_dir():
        return queues
    for entry in SAVED_QUEUES_DIR.iterdir():
        if not entry.is_dir():
            continue
        manifest_path = entry / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text())
        except (OSError, ValueError):
            continue
        created_at = data.get("created_at")
        if not created_at:
            try:
                created_at = datetime.fromtimestamp(
                    manifest_path.stat().st_mtime, tz=timezone.utc).isoformat()
            except OSError:
                created_at = ""
        queues.append({
            "path": str(entry),
            "name": data.get("name") or entry.name,
            "createdAt": created_at,
            # A queue's own priority, independently set from any of
            # its constituent tasks' own priorities (see save_queue) --
            # a queue saved before this field existed has no key at
            # all, same "fall back to the safe bottom tier" reasoning
            # as the task-level equivalent above.
            "priority": data.get("priority") if data.get("priority") in _PRIORITY_LEVELS else "low",
        })
    queues.sort(key=lambda q: q["createdAt"], reverse=True)
    return queues


def _backup_existing_dir(path: Path) -> Optional[Path]:
    """Renames `path` aside to a sibling backup location and returns
    that new path, or None if `path` doesn't exist (nothing to back
    up) or the rename itself failed. Used specifically so re-recording
    a same-named task doesn't have to choose between "delete the old
    one immediately" (data loss if the new recording gets Cancelled)
    and "leave the old one in place" (the new recording's own files --
    template PNGs, task.json -- would end up mixed in with the old
    one's) -- see _actually_start_recording's own use of this,
    paired with _restore_task_dir_backup/_discard_task_dir_backup on
    the Api class for the other two ends of this.

    The backup name includes a monotonic-ish counter suffix rather
    than reusing a single fixed name, purely so two backups can never
    collide if something upstream doesn't fully clean up after itself
    (e.g. a previous backup surviving an app crash) -- os.rename would
    otherwise silently overwrite or fail depending on platform."""
    if not path.exists():
        return None
    n = 0
    while True:
        candidate = path.with_name(f"{path.name}.rerecord_backup{'' if n == 0 else f'_{n}'}")
        if not candidate.exists():
            break
        n += 1
    try:
        path.rename(candidate)
        return candidate
    except OSError:
        return None


def _tesseract_missing_message() -> str:
    """Platform-specific install instructions for the OCR Text
    section's own "tesseract wasn't found" warning. On Windows, this is
    now shown ALONGSIDE a "Download Tesseract" button (see
    tesseract_installer.py, and this same state dict's own
    tesseractDownloadSupported/tesseractDownloadActive/... fields just
    below) -- both remain shown together rather than one replacing the
    other, since the download can genuinely fail (a real, previously-
    hit HTTP 403 on the installer URL -- see that module's own
    docstring), and the manual-install instructions stay the reliable
    fallback either way. On Linux/macOS there is still nothing to
    automate at all -- tesseract's install there is a real, root-level
    system package-manager operation, meaningfully more invasive than
    ffmpeg's own no-privilege portable-archive download this app
    automates on every platform -- so those two just get clear,
    direct instructions for installing it themselves, same as before."""
    system = platform.system()
    if system == "Windows":
        return (
            "Steps matched by text (inside the Screen IR wizard) need the tesseract OCR "
            "engine, which wasn't found on PATH. Download it below, or install it yourself "
            "from https://github.com/UB-Mannheim/tesseract/wiki (the standard Windows "
            "build), then restart memory_asst.")
    if system == "Darwin":
        return (
            "Steps matched by text (inside the Screen IR wizard) need the tesseract OCR "
            "engine, which wasn't found on PATH. Install it with Homebrew "
            "(`brew install tesseract`), then restart memory_asst.")
    if system == "Linux":
        return (
            "Steps matched by text (inside the Screen IR wizard) need the tesseract OCR "
            "engine, which wasn't found on PATH. Install it with your system's own "
            "package manager, e.g. `sudo apt install tesseract-ocr` (Debian/Ubuntu), "
            "`sudo dnf install tesseract` (Fedora), or "
            "`sudo pacman -S tesseract` (Arch) -- then restart memory_asst.")
    return (
        "Steps matched by text (inside the Screen IR wizard) need the tesseract OCR "
        "engine, which wasn't found on PATH. Install it yourself and make sure it's on "
        "PATH, then restart memory_asst.")


def _outcome_choices_need_static_location(result: dict) -> bool:
    """True if Step 4's own on_found/on_not_found choices (see
    events.py's OUTCOME_CHOICES) require fallback_actions to actually
    exist ("click_static" on either branch), but none were ever
    recorded -- the server-side half of the same validation
    screen_ir_window.html's own validateOutcomeConditions already
    enforces client-side (see that function's own comment on why a
    disabled Save button in the DOM is a courtesy, not the real gate --
    this is the check that actually matters, same reasoning as
    pause_resume_record's own server-side screen_ir_active guard).
    Deliberately checks ONLY "click_static", not "continue" -- an
    empty fallback_actions under "continue" has always been valid (a
    silent no-op, matching this step type's own established "either
    action list can legitimately be empty" design), so this must not
    newly reject something that was never an error before."""
    needs_static = (result.get("on_found") == "click_static"
                     or result.get("on_not_found") == "click_static")
    return needs_static and not result.get("fallback_actions")


class Api:
    """Exposed to JS as `pywebview.api`. One instance per app process,
    covering all three sections at once -- there's no per-section
    launch mode anymore, just which sidebar tab starts active."""

    def __init__(self, initial_section: str = "record"):
        self._initial_section = (initial_section
                                 if initial_section in ("record", "play", "describe", "queue",
                                                         "edit", "manage", "logs")
                                 else "record")
        self._window: Optional[webview.Window] = None
        # Set only once launch() successfully starts a real tray icon
        # (see tray.py's own TrayController) -- None whenever
        # background/tray mode is off, OR it's on but the tray itself
        # failed to actually come up (see that method's own graceful-
        # degradation contract). _on_closing checks this, not the
        # background_settings.py preference directly, specifically so
        # closing the window can never become unrecoverable just
        # because the tray icon didn't actually start on this
        # particular machine.
        self._tray = None

        # -- Authentication (see auth.py's module docstring for the
        # full design) -- deliberately the very first thing this
        # constructor does, before touching anything else: nothing
        # below should ever run as a side effect of merely *creating*
        # the Api object for an unauthenticated session.
        #
        # reject_env_credentials() strips MEMORY_ASST_USERNAME/
        # MEMORY_ASST_PASSWORD from this process's own environment
        # unconditionally, on every launch, before has_credentials()
        # is even checked -- every install goes through the in-app
        # setup screen now, no exceptions; see that function's own
        # docstring for why env-var provisioning was removed rather
        # than kept as an opt-in.
        _auth.reject_env_credentials()
        self._needs_setup = not _auth.has_credentials()
        # Always False at construction, on every single launch --
        # never persisted, never restored from a previous session. See
        # auth.py's docstring: this is what makes threat model (a)
        # (physical access to this computer) actually hold, not just
        # threat model (b) (the future network surface).
        self._authenticated = False
        self._session_token: Optional[str] = None
        self._auth_error = ""
        self._auth_locked_seconds = 0

        # -- Expose API (see expose_api.py's module docstring) -- the
        # server itself has its own independent login/session gate
        # over HTTP (auth.py's same verify_credentials, just carried
        # via a cookie instead of a direct Python call), so it's safe
        # to bring back up automatically here on every launch if it
        # was left enabled -- this is not a bypass of the desktop
        # window's own _authenticated flag above, it's a completely
        # separate authenticated surface. Failing silently (falling
        # back to "not running", surfaced via get_expose_api_state
        # rather than raised) if the configured port is already taken
        # -- e.g. by a previous crashed instance -- so one stuck port
        # can't prevent the whole app from launching.
        self._expose_server = _expose_api.ExposeApiServer(self)
        self._expose_api_error = ""
        self._expose_api_toast = ""
        expose_settings = _expose_api.load_settings()
        if expose_settings["enabled"]:
            ok, error = self._expose_server.start(expose_settings["port"])
            if not ok:
                self._expose_api_error = error

        # -- Public Access (see tunnel.py's module docstring) -- unlike
        # Network API just above, deliberately NOT auto-resumed here
        # on launch even if it was on last time the app closed. This
        # is one of this feature's two deliberate points of friction
        # (the other being enable_public_access's own password
        # re-check): a tunnel silently coming back up on its own, with
        # a brand-new public URL nobody currently has, would be
        # actively unhelpful even if it *were* remembered -- so rather
        # than half-solve that by persisting the old URL somewhere,
        # this simply never persists "was public access on" at all.
        # Every session starts private; making it public again is
        # always a fresh, explicit action.
        self._tunnel = _tunnel.QuickTunnel()
        self._public_access_error = ""
        self._public_access_toast = ""
        # Send Public URL via WhatsApp/Email -- see SEND_LINK_TASK_NAMES
        # and _send_link_task_qualification's own docstrings for the
        # feature this belongs to. _send_link_last_sent_url tracks
        # which public URL the send sequence has already run for, so a
        # state push re-checking things (or the tunnel simply still
        # being up with the same URL) never re-triggers a duplicate
        # send -- only a genuinely NEW, settled URL does (see
        # _watch_public_access_tunnel_startup's own trigger point).
        self._send_link_last_sent_url = ""
        self._send_link_active_kind: Optional[str] = None  # "whatsapp" | "email" | None
        self._send_link_paused = False
        self._send_link_pause_event: Optional[threading.Event] = None
        self._send_link_stop_event: Optional[threading.Event] = None
        self._send_link_status_text = ""
        self._send_link_error = ""
        self._send_link_toast = ""
        # cloudflared auto-download state -- same active/percent/
        # stage/error/toast shape as _ffmpeg_download_* below, see
        # download_ffmpeg's own docstring for the pattern this mirrors.
        self._tunnel_download_active = False
        self._tunnel_download_percent = 0
        self._tunnel_download_stage = ""
        self._tunnel_download_error = ""
        self._tunnel_download_toast = ""

        # Always on, regardless of the Network API toggle above -- this
        # is a separate, localhost-only server purely for the desktop
        # window's own <video> tag (see LocalMediaServer's own
        # docstring for exactly why file:// stopped being reliable
        # enough to use for that).
        self._local_media_server = _expose_api.LocalMediaServer(self)
        self._local_media_server.start()

        ensure_recordings_dir()

        # Shared across Play/Describe/Edit Task (Queue has its own,
        # separate folder-of-queues concept) -- same caching rationale
        # as the microphone list: cheap, but not free, and none of
        # these three sections need it to be perfectly live on every
        # single state push (which for Play happens continuously during
        # playback). Refreshed via refresh_recorded_task_list(), called
        # from the frontend whenever one of those three screens is shown.
        self._recorded_tasks_cache: list = _discover_recorded_tasks()
        self._saved_queues_cache: list = _discover_saved_queues()

        # -- Screen Recording section state (browses/plays back/renames/
        #    deletes every .mp4 captured via a Start/Stop Screen
        #    Recording special action during playback -- see
        #    player.py's _start_play_recording and paths.py's
        #    PLAY_RECORDINGS_DIR). Same on-demand refresh pattern as
        #    _recorded_tasks_cache above: refreshed via
        #    refresh_screen_recording_list(), called from the frontend
        #    whenever this section is shown. -_loaded_path is which
        #    single recording (if any) is currently in the preview
        #    video player -- distinct from any selection used for
        #    delete, which the frontend tracks itself and passes in as
        #    a plain list of paths, same as Manage's own bulk delete.
        self._screen_recordings_cache: list = _discover_screen_recordings()
        self._screen_recording_loaded_path: Optional[Path] = None
        self._screen_recording_select_error = ""
        self._screen_recording_select_toast = ""   # one-shot "Loaded: X"
        self._screen_recording_unload_toast = ""   # one-shot info message
        self._screen_recording_action_error = ""   # rename/delete error
        self._screen_recording_action_toast = ""   # one-shot rename/delete success

        # -- Schedule section state (schedule tasks/queues to run at a
        # future day/time -- see schedule_selected_items) -- reuses the
        # same two caches above, same reasoning as Manage just below.
        self._schedule_selected_task_paths: set = set()
        self._schedule_selected_queue_paths: set = set()
        self._scheduled_items: list = []  # see schedule_selected_items for shape
        # RLock, not Lock -- _schedule_worker calls _push_schedule_state()
        # (which itself acquires this same lock, in _schedule_state_dict,
        # to safely read _scheduled_items) from *inside* its own `with
        # self._schedule_lock:` block; a plain Lock would deadlock the
        # instant that happened, since the same thread can't acquire a
        # non-reentrant lock it's already holding.
        self._schedule_lock = threading.RLock()
        self._schedule_worker_thread: Optional[threading.Thread] = None
        # Restores whatever was scheduled in a previous session (see
        # schedule_persistence.py's own module docstring for the full
        # "why" and the safety handling for items whose window already
        # passed) -- and, critically, actually starts the worker thread
        # back up if anything came back "waiting", not just repopulating
        # the in-memory list. Without this second half, a restored
        # schedule would sit inert until the Schedule screen happened to
        # be opened (nothing else currently calls
        # _ensure_schedule_worker_running), silently missing its own
        # start time in the meantime -- exactly the scenario reboot
        # survival exists to prevent.
        self._scheduled_items = _schedule_persistence.load_scheduled_items()
        # Tokens already notified for their own "starting soon"
        # window -- see _schedule_worker's own lead-time check --
        # deliberately per-process, not persisted: a restart means
        # every restored item gets a fresh chance to notify again,
        # which is the right default (better to notify once more than
        # strictly necessary right after a restart than to silently
        # never notify for something that was already inside its lead
        # window when the app happened to relaunch).
        self._schedule_notified_tokens: set = set()
        self._schedule_notification_pending = False
        # Set by _schedule_lock_watcher, read by _run_scheduled_item
        # once the run it was watching finishes -- see both of those
        # methods' own docstrings. Only ever meaningful during an
        # actual scheduled run; False the rest of the time.
        self._schedule_run_lock_abort = False
        self._schedule_error = ""
        self._schedule_repeat_error = ""
        self._schedule_start_time_error = ""
        self._schedule_stop_time_error = ""
        self._schedule_start_day_error = ""
        self._schedule_stop_day_error = ""
        self._schedule_recurrence_error = ""
        self._schedule_toast = ""       # one-shot success message
        self._schedule_cancel_error = ""

        # -- Manage section state (bulk-delete recorded tasks / saved
        # queues) -- reuses the same two caches above rather than its
        # own copy, since "delete a task" and "record a task" both need
        # to invalidate the exact same list.
        self._manage_tasks_error = ""
        self._manage_tasks_toast = ""   # one-shot success message
        self._manage_queues_error = ""
        self._manage_queues_toast = ""

        # -- Record section state --
        self._recorder: Optional[Recorder] = None
        self._recording = False
        self._counting_down = False
        # True from the moment Stop/Cancel is actually clicked on a
        # live recording until the background worker (see
        # _finish_stop_record/_finish_cancel_record) is fully done --
        # covers exactly the window Recorder.stop()'s own bounded
        # listener joins can legitimately take a few seconds (see that
        # method's own warning message for why: pynput's underlying OS
        # hook thread can be slow, occasionally very slow, to actually
        # unwind). Before this flag existed, that whole window ran
        # synchronously on the API-bridge thread with self._recording
        # still True until it finished -- meaning the poll worker below
        # kept pushing "Recording... N events captured" the entire
        # time, and Stop/Cancel themselves stayed enabled the entire
        # time too, both looking exactly like "the button did nothing,
        # it's still recording" from the outside even though the click
        # WAS already being processed. See _record_state_dict's own
        # button-enabled computation and _poll_recording_status_worker
        # below for the two places this actually changes that.
        self._record_finishing = False
        self._record_cancel: Optional[threading.Event] = None
        self._record_countdown_value = ""
        self._record_status = ""
        self._record_error = ""
        self._record_cancel_toast = ""
        self._record_save_toast = ""
        self._record_log_id: Optional[int] = None
        # "Create" -- builds an all-metadata-no-events task by hand
        # (Name/Delay before/after, the exact same three fields above
        # this button, reused directly rather than a separate form)
        # instead of by actually recording one. See create_blank_task's
        # own docstring for why this is deliberately the *only* place a
        # task with zero events gets created, rather than also being
        # reachable some other way.
        self._create_task_error = ""
        self._create_task_toast = ""    # one-shot success message
        self._create_task_active = False  # true only while the save itself is in flight
        # Small, always-on-top mini window showing the countdown number
        # centered on screen -- alongside (not instead of) the
        # countdown this app's own UI already shows in the Record
        # section, since the whole point is staying visible when the
        # main window isn't in focus. Non-resizable/non-maximizable but
        # can be minimized out of the way at any time -- see
        # overlay.py's CountdownOverlay docstring. Every method on this
        # is internally guarded to never raise -- see overlay.py's
        # module docstring for why that matters here specifically.
        # Shared across Record/Play/Queue (each passes its own
        # section="record"/"play"/"queue" to .update() below, which is
        # what actually determines the mini window's label/color at
        # any given moment -- see _SECTION_STYLES in overlay.py).
        self._countdown_overlay = _overlay.CountdownOverlay()
        # The "time remaining before task starts/stops" native mini
        # window that used to live here (a second CountdownOverlay
        # instance, top-center) has been removed -- that information
        # now shows directly in the Play/Queue screens themselves
        # (_play_start_wait_display/_play_stop_deadline_display and
        # their Queue equivalents below), which has the added benefit
        # of actually being visible to a remote/web session too, unlike
        # a native OS window that only ever appeared on this computer's
        # own screen. _countdown_overlay above is a different, still-
        # active feature (the short delay-before/after-recording
        # countdown) and is unaffected by this.
        self._pending_name = ""
        self._pending_priority = _DEFAULT_PRIORITY
        self._pending_allow_interrupt = False
        self._pending_delay_before = 0.0
        self._pending_delay_after = 0.0
        # Set once real capture actually starts (see
        # _actually_start_recording) -- None until then, and stays
        # None if the query itself ever fails; see Task's own
        # recorded_desktop_size docstring for what this is used for.
        self._pending_recorded_desktop_size = None
        self._pending_record_mouse_movements = True
        self._pending_record_click_delays = True
        self._pending_record_keyboard_delays = True
        # See recorder.py's own normalize_event_timings docstring for
        # the full "why this exists" (in short: an idle stretch
        # between, say, finishing one Screen IR step's own actions and
        # launching the freeze-and-select flow again for the next one
        # would otherwise become a real, unwanted wait on every future
        # playback of the task). True by default, matching every
        # other "Record ..." checkbox's own "record everything"
        # default -- someone who's never touched this new option gets
        # exactly the behavior this app always had.
        self._pending_record_other_delays = True
        self._pending_record_mouse_events = True
        self._pending_record_keyboard_events = True
        # Whether this recording's own delay-before/delay-after values
        # (the same two numbers used for the on-screen countdown --
        # see delay_before_str/delay_after_str below) should also be
        # baked into the saved Task as a pre-roll/post-roll wait that
        # gets replayed the next time it plays back -- see Task's own
        # include_delay_before/include_delay_after docstring in
        # task.py for the full reasoning. Default True on both,
        # matching the app's original always-apply-both behavior.
        self._pending_include_delay_before = True
        self._pending_include_delay_after = True
        self._pending_task_dir: Optional[Path] = None
        # Set only while a re-record's own OLD same-named folder is
        # sitting renamed-aside (see _backup_existing_dir), between
        # _actually_start_recording moving it there and either
        # _restore_task_dir_backup (Cancel, or Stop's own save
        # failing) or _discard_task_dir_backup (Stop succeeding)
        # resolving it one way or the other. None the rest of the
        # time, including for a brand new (not re-recorded) task,
        # which never had an old folder to back up in the first
        # place.
        self._pending_task_dir_backup: Optional[Path] = None

        # -- debug screen recording (Record section, optional) --
        self._pending_screen_record = False
        self._pending_audio_mode = "internal"  # "internal" | "microphone" | "both" | "none"
        self._pending_framerate = _screen_recorder.DEFAULT_FRAMERATE
        self._pending_quality_index = _screen_recorder.DEFAULT_QUALITY_INDEX
        self._screen_recorder: Optional[_screen_recorder.ScreenRecorder] = None
        self._screen_record_warning = ""  # e.g. "no audio device found" -- shown, not fatal
        self._ffmpeg_path = _screen_recorder.find_ffmpeg()
        # -- tesseract auto-download (see tesseract_installer.py) -- same
        # "self-managed, no-admin, own data directory" download button
        # ffmpeg above already has, offered next to wherever OCR/Screen
        # IR text-matching is configured.
        self._tesseract_path = _ocr.find_tesseract()
        self._tesseract_download_active = False
        self._tesseract_download_percent = 0
        self._tesseract_download_stage = ""
        self._tesseract_download_error = ""
        self._tesseract_download_toast = ""

        # -- Screen IR / image-recognition steps (Record section, optional) -
        # "enabled" only gates whether the checkbox's own sub-options are
        # shown and whether set_screen_ir_options bothers validating --
        # the screen_ir_toggle hotkey itself is armed any time a live
        # Recording session is active regardless (see
        # _hotkey_screen_ir_toggle), same as every other Recording-
        # section hotkey; the checkbox is really just this feature's
        # settings/documentation panel, not a master switch on the
        # hotkey working at all -- pressing it while recording with the
        # checkbox off still inserts a step, using whatever
        # confidence/timeout/poll values were last saved (or the
        # defaults below, for a first-ever recording).
        self._pending_screen_ir_enabled = False
        self._pending_screen_ir_confidence = 0.85
        self._pending_screen_ir_timeout_ms = 5000
        self._pending_screen_ir_poll_ms = 200
        # Same "checkbox is documentation, not a master switch" caveat
        # as _pending_screen_ir_enabled just above applies here too --
        # see _hotkey_ocr_text_toggle. Defaults match OcrTextEvent's
        # own dataclass defaults in events.py (confidence is a
        # different SCALE/meaning than Screen IR's own -- a fuzzy
        # text-similarity ratio, not an image-correlation score --
        # see that field's own docstring there); timeout/poll default
        # slightly higher than Screen IR's own since a live OCR pass
        # is real work on top of the same screenshot capture, not just
        # a cheap correlation.
        self._pending_ocr_enabled = False
        self._pending_ocr_confidence = 0.75
        self._pending_ocr_timeout_ms = 10000
        self._pending_ocr_poll_ms = 300
        # True for the whole duration of one freeze/select/zoom
        # session (from the moment the toggle hotkey starts it until
        # it finishes or is cancelled) -- what a second press of the
        # SAME toggle hotkey checks to know "cancel the in-progress
        # one" vs. "start a new one" (see _hotkey_screen_ir_toggle).
        self._screen_ir_active = False
        # Always True whenever a Screen IR session actually starts --
        # Screen IR now refuses to start at all while the recording is
        # already manually paused (see _hotkey_screen_ir_toggle's own
        # early-return for that case), so every session that DOES
        # start is, by construction, the one that paused it. Kept as
        # an explicit flag (rather than just inferred from
        # self._recording/is_paused at the point it's read) purely
        # because _run_screen_ir_worker's own tail still reads it
        # alongside its own reset -- not load-bearing for any decision
        # anymore beyond that. NOT used to decide whether to auto-
        # resume: Screen IR never calls Recorder.resume() itself under
        # any circumstance (cancelled, saved, or failed) -- resuming a
        # paused recording is always a deliberate, manual action from
        # here on, never something decided on the person's behalf.
        self._screen_ir_initiated_pause = False
        # The live _ScreenIRApi instance for whichever session is
        # currently active, if any -- stashed here purely so a second
        # toggle-hotkey press has something to call .cancel() on (see
        # overlay.py's open_screen_ir_window on_started callback).
        self._screen_ir_api = None
        # 1-based counter for this recording session's own Screen IR
        # steps, used only to name template PNGs (step_0001.png, ...)
        # uniquely within the task's image_recognition/ folder -- reset
        # at the start of every new recording (_actually_start_recording),
        # deliberately NOT tied to len(events) or any other count that
        # could collide/reorder if a step is later deleted in Edit Task.
        self._screen_ir_step_counter = 1

        # -- Screen IR insertion from Edit Task (mirrors Insert Mouse/
        # Keyboard Events' own arm-then-wait shape -- see
        # begin_special_action_recording/_special_action_recording_state
        # above, and begin_screen_ir_edit_recording below for this
        # one's own version). Entirely separate from the live-Recording
        # fields above: self._screen_ir_active/_screen_ir_api are
        # shared (only one freeze session can ever be open at a time
        # regardless of which context started it), but this state
        # machine only ever matters when nothing is being Recorded.
        self._screen_ir_edit_state = "idle"  # idle | waiting_for_start
        self._screen_ir_edit_position: Optional[int] = None
        self._screen_ir_edit_timeout_stop: Optional[threading.Event] = None
        self._screen_ir_edit_error = ""
        self._screen_ir_edit_toast = ""
        # -- ffmpeg auto-download state (see ffmpeg_installer.py) -----------
        # download_ffmpeg() runs the actual download/extract in a
        # background thread (it can take a while -- the real archives
        # are 100-170MB) and pushes updates to these via
        # _push_record_state() as it goes, the same way a running
        # recording's own countdown does; get_ffmpeg_download_status()
        # is the same information available on demand, for a remote/
        # web session to poll (see this module's own docstring on why
        # a push alone doesn't reach a remote session -- app.js's
        # pollFfmpegDownloadStatus is what does the polling).
        self._ffmpeg_download_active = False
        self._ffmpeg_download_percent = 0
        self._ffmpeg_download_stage = ""
        self._ffmpeg_download_error = ""
        self._ffmpeg_download_toast = ""
        # Queried once and cached, not on every state push (which
        # happens as often as every countdown tick) -- PortAudio device
        # enumeration is cheap but not *that* cheap, and the device
        # list can't meaningfully change while this app is running
        # anyway. Refreshed on demand via refresh_microphones() (called
        # from the frontend when the Record screen is shown).
        self._microphones_cache: list = _screen_recorder.list_microphones()
        # Defaults to the system default mic (per spec: "this radio
        # should always be default unless user select another radio
        # button") -- found by scanning the cache we just populated,
        # rather than trusting index 0, since the default device isn't
        # necessarily first in PortAudio's own device list.
        self._pending_mic_device_index: Optional[int] = next(
            (d["index"] for d in self._microphones_cache if d.get("is_default")),
            (self._microphones_cache[0]["index"] if self._microphones_cache else None),
        )

        # -- Play section state (independent of Describe) --
        self._play_loaded_task: Optional[Task] = None
        self._play_loaded_task_path: Optional[Path] = None
        self._play_select_error = ""
        self._play_select_toast = ""    # one-shot success message
        self._play_unload_toast = ""    # one-shot yellow "Unloaded: X" info message
        self._playing = False  # true for the whole session: waiting-for-start AND looping
        self._play_thread: Optional[threading.Thread] = None
        self._play_stop_event: Optional[threading.Event] = None
        self._play_log_id: Optional[int] = None
        self._play_pause_event: Optional[threading.Event] = None
        self._play_paused = False
        self._play_pause_toast = ""     # one-shot "Task paused/resumed successfully." message
        self._play_countdown_value = ""
        self._play_status = ""
        self._last_play_result = None
        self._last_play_summary = ""

        # -- live per-action progress panel (Play section) --
        # Populated as soon as a task is loaded (see _load_play_task),
        # not just while actually playing, so the panel can show "0/N"
        # with everything pending right away.
        self._play_action_texts: list = []
        self._play_total_actions_count = 0
        self._play_current_action_index = 0  # 0 = nothing reached yet, else 1-based step number
        # Per-step-index outcome from the MOST RECENT play run's own
        # ImageRecognitionEvent steps -- {step_index: "found"|"fallback"}
        # (see ReplayResult.image_recognition_outcomes' own docstring
        # in player.py, keyed there by raw event index; translated to
        # step index here the same way _play_current_action_index's
        # own on_step() callback already does, since that's the
        # indexing this file's own Play-screen step list uses). Reset
        # to {} at the start of every new play attempt (see
        # _play_worker's own reset of self._last_play_result) so a
        # fresh run never shows a stale outcome left over from a
        # previous one while it's still executing.
        self._play_image_recognition_outcomes: dict = {}
        # Same shape and same reasoning as _play_image_recognition_
        # outcomes just above, for OcrTextEvent's own equivalent field
        # (ReplayResult.ocr_text_outcomes) instead.
        self._play_ocr_text_outcomes: dict = {}
        # Screen-recording progress, live during Play (see _play_worker's
        # own on_step, which sets/clears these) -- None whenever no
        # screen recording is currently active mid-playback. The
        # frontend ticks its own "time remaining" countdown locally
        # from these two values (no per-second backend push needed for
        # that -- see renderPlayState's own comment) rather than this
        # being re-computed here every second the way Schedule's own
        # "time remaining" column is.
        self._play_screen_recording_started_at: Optional[datetime] = None
        self._play_screen_recording_duration: Optional[float] = None  # seconds, or None if unknown
        self._play_focus_wait_text = ""  # non-"" while paused waiting for the recorded window to regain focus

        # -- loop/schedule fields (Play section) --
        self._repeat_count_error = ""
        self._start_time_error = ""
        self._stop_time_error = ""
        # Day/month/year errors are kept separate from the HH:MM:SS
        # errors above -- see _validate_play_settings's own docstring
        # for why: they're two different field groups in the UI (the
        # Day fields vs the Time fields), and folding both kinds of
        # problem into one message meant the *same* error text used to
        # get shown twice -- once under Day, once under Time -- even
        # when only one of the two was actually wrong.
        self._start_day_error = ""
        self._stop_day_error = ""
        self._play_loop_current = 0     # 1-based index of the loop currently running
        self._play_loop_total = 0       # 0 while idle; set from the form when Play begins
        self._play_start_wait_display = ""   # "HH:MM:SS" countdown to the scheduled start, or ""
        self._play_stop_deadline_display = ""  # "HH:MM:SS" countdown to the auto-stop deadline, or ""
        self._play_stop_deadline_at: Optional[datetime] = None
        self._play_queue_toast = ""     # one-shot "Added to queue." confirmation

        # -- Playback tuning (click delay / speed / focus check /
        # window-state restoration) -- see playback_settings.py's
        # module docstring for what each one controls and why they
        # exist. Loaded once here at launch; _play_worker/
        # _queue_worker/screen-recording playback all read
        # self._playback_settle_ms / _playback_speed /
        # _playback_verify_focus / _playback_restore_window_state at
        # the moment they build a Player (not cached anywhere else),
        # so a change saved from the Play screen takes effect on the
        # very next Play/Queue/Preview run, no restart needed.
        _pb_settings = _playback_settings.load_settings()
        self._playback_settle_ms = _pb_settings["settle_ms"]
        self._playback_speed = _pb_settings["speed"]
        self._playback_verify_focus = _pb_settings["verify_focus"]
        self._playback_restore_window_state = _pb_settings["restore_window_state"]
        self._playback_settings_error = ""
        self._playback_settings_toast = ""   # one-shot "Playback settings saved." message

        # -- Preview (dry-run step-through of a loaded task, see
        # begin_preview below) -- separate state from _playing/_play_*
        # above (its own thread, its own stop/step events, its own
        # progress counters), but still mutually exclusive with a real
        # Play/Queue session -- see _any_play_active(), which now
        # covers this flag too -- since both read/replay the same
        # loaded task and drive the same Player machinery underneath.
        self._preview_active = False
        self._preview_thread: Optional[threading.Thread] = None
        self._preview_stop_event: Optional[threading.Event] = None
        self._preview_step_event: Optional[threading.Event] = None
        self._preview_current_index = 0     # 0 = nothing reached yet, else 1-based step number
        self._preview_total_steps = 0
        self._preview_action_texts: list = []
        self._preview_focus_wait_text = ""  # non-"" while paused waiting for the right window
        self._preview_finished_toast = ""   # one-shot "Preview finished." message
        self._preview_select_error = ""

        # -- Describe section state (independent of Play) --
        self._describe_loaded_task: Optional[Task] = None
        self._describe_loaded_task_path: Optional[Path] = None
        self._describe_select_error = ""
        self._describe_select_toast = ""    # one-shot success message
        self._describe_unload_toast = ""    # one-shot yellow "Unloaded: X" info message

        # -- Edit Task section state (independent of everything else) --
        self._edit_loaded_task: Optional[Task] = None
        self._edit_loaded_task_path: Optional[Path] = None
        self._edit_select_error = ""
        self._edit_select_toast = ""    # one-shot success message
        self._edit_unload_toast = ""    # one-shot yellow "Unloaded: X" info message
        self._edit_save_error = ""

        self._edit_save_toast = ""      # one-shot success message
        self._edit_insert_toast = ""    # one-shot success message (insert_special_action)

        # -- Insert Mouse/Keyboard Events (a real recorded action,
        # spliced into the currently-edited task, rather than a plain
        # SpecialActionEvent -- see begin_special_action_recording and
        # friends for the full flow). "idle" the overwhelming majority
        # of the time; F5/F6 (see hotkeys.DEFAULT_SPECIAL_ACTION_*) are
        # harmless no-ops whenever this isn't "waiting_for_start" or
        # "recording" -- see _hotkey_special_action_toggle/_cancel's
        # own guard.
        self._special_action_recording_state = "idle"  # idle | waiting_for_start | recording
        self._special_action_recording_kind: Optional[str] = None   # "mouse" | "keyboard"
        self._special_action_recording_position: Optional[int] = None
        self._special_action_recorder: Optional[Recorder] = None
        self._special_action_recording_timeout_stop: Optional[threading.Event] = None
        self._special_action_recording_error = ""
        self._special_action_recording_toast = ""    # one-shot success message

        # -- Logs section state -- the ActivityLog itself is written to
        # from worker threads across every other section; this is just
        # the little bit of extra state the Logs *screen* itself needs.
        self._log = ActivityLog()
        self._log_export_error = ""     # one-shot -- see export_log's own _clear_toast_soon calls
        self._log_export_toast = ""     # one-shot success message
        self._log_clear_toast = ""      # one-shot success/info message -- see _log_clear_toast_kind
        self._log_clear_toast_kind = "success"

        # Scans for any screen recording left mid-write by a crash/
        # power-loss last session -- see screen_recorder.py's own
        # scan_and_repair_orphaned_recordings docstring for the full
        # "why" (this mirrors schedule_persistence's own reboot catch-
        # up just below, for the identical underlying situation: real
        # work interrupted by something ungraceful, discovered and
        # dealt with the next time anyone's actually here to see it).
        # Run BEFORE the schedule catch-up logging just below so that
        # loop can mention a repair outcome inline when the two turn
        # out to be related -- see recording_repair_outcomes' own use
        # just below.
        recording_repair_outcomes = _screen_recorder.scan_and_repair_orphaned_recordings(
            [RECORDINGS_DIR, _effective_play_recordings_dir()])
        for outcome in recording_repair_outcomes:
            if outcome["outcome"] == "repaired":
                self._log.log_instant(
                    outcome["display_name"], "Recording Repaired After Interruption",
                    f"'{outcome['path']}' was still being written when the app last "
                    "closed unexpectedly (a crash or power loss). It's been repaired "
                    "and should play normally.",
                    "record")
            else:
                self._log.log_instant(
                    outcome["display_name"], "Recording Could Not Be Repaired",
                    f"'{outcome['path']}' was still being written when the app last "
                    "closed unexpectedly (a crash or power loss), and could not be "
                    "repaired -- it may be unplayable. The footage was kept, but "
                    "renamed to flag this.",
                    "record", status="failed")

        # Surfaces whatever schedule_persistence.load_scheduled_items()
        # (called earlier in this same __init__, before self._log
        # existed yet -- see that assignment above) found it had to
        # catch up on: an item whose window fully passed while the app
        # was closed (marked "missed"), one still marked "running" on
        # disk -- meaning it was actually executing when the app last
        # closed ungracefully, not merely closed while its window
        # passed (see schedule_persistence.py's own docstring section
        # on this distinction; missed_reason == "interrupted_mid_run"
        # is how that module flags it) -- or a recurring item fast-
        # forwarded past one or more skipped occurrences. Exactly the
        # "runs unattended" operational visibility the notifications
        # feature itself was built for -- a person checking Logs after
        # a reboot can see this happened without having to notice a
        # "missed" badge on the Schedule screen themselves.
        any_recording_interrupted = any(
            o["outcome"] in ("repaired", "unrepairable") for o in recording_repair_outcomes)
        for entry in _schedule_persistence.pop_last_catchup():
            interrupted = entry.get("missed_reason") == "interrupted_mid_run"
            if entry["kind"] == "missed":
                if interrupted:
                    description = (
                        "This item was still running when the app last closed "
                        "unexpectedly (a crash or power loss) -- it did not finish, "
                        "and has been marked missed rather than resumed partway.")
                    # A missed schedule item and an orphaned recording
                    # found in the SAME launch are very likely two
                    # views of the same interruption (this item's own
                    # run was probably what was doing the recording) --
                    # mentioned here as a pointer, not a hard link
                    # (there's no shared id between a scheduled item
                    # and a ScreenRecorder instance to correlate them
                    # more precisely than "both happened"), so a person
                    # reading Logs top-to-bottom gets one coherent
                    # picture instead of two seemingly-unrelated lines.
                    if any_recording_interrupted:
                        description += (
                            " A screen recording was also found interrupted this launch -- "
                            "see the Recording Repaired/Could Not Be Repaired entry above "
                            "for whether it was recovered.")
                    self._log.log_instant(
                        entry["name"], "Schedule Missed -- Interrupted Mid-Run",
                        description, "schedule", status="cancelled")
                else:
                    self._log.log_instant(
                        entry["name"], "Schedule Missed",
                        "Its window passed while the app was closed -- reschedule it from "
                        "the Schedule section if it's still needed.",
                        "schedule", status="cancelled")
            else:
                if interrupted:
                    description = (
                        "This occurrence was still running when the app last closed "
                        "unexpectedly (a crash or power loss); the series itself is "
                        "unaffected -- fast-forwarded to its next real occurrence.")
                    if any_recording_interrupted:
                        description += (
                            " A screen recording was also found interrupted this launch -- "
                            "see the Recording Repaired/Could Not Be Repaired entry above.")
                    self._log.log_instant(
                        entry["name"], "Schedule Caught Up -- Interrupted Mid-Run",
                        description, "schedule")
                else:
                    self._log.log_instant(
                        entry["name"], "Schedule Caught Up",
                        "One or more occurrences were skipped while the app was closed; "
                        "fast-forwarded to its next real occurrence.",
                        "schedule")

        # -- Public Access auto-resume (opt-in via the "Keep Public
        # Access on across restarts" checkbox -- see the save logic in
        # enable_public_access/disable_public_access below). Unlike
        # the deliberate friction Public Access otherwise keeps (see
        # self._tunnel's own init comment above, right after Network
        # API's own auto-start block), a person who already explicitly
        # checked that box and had it take effect once has made that
        # choice deliberately -- honoring it here on every subsequent
        # launch is what "stays on until you turn it off again"
        # actually means. expose_settings is still the same dict
        # loaded for Network API's own auto-start above (Python
        # doesn't scope it away just because other code ran in
        # between); reused rather than reloaded for that reason.
        #
        # Requires Network API to have ACTUALLY started above (Public
        # Access has never been able to run without it) and
        # cloudflared to already be installed -- silently skipped
        # otherwise, logged either way. No user is necessarily present
        # to see an error dialog at launch time (this may be running
        # in the background/from autostart), so a failure here is
        # recorded to the log for whenever someone next opens the app,
        # not surfaced as an urgent popup.
        if expose_settings.get("public_access_keep_alive") and self._expose_server.is_running():
            cloudflared = _tunnel.find_cloudflared()
            if cloudflared is None:
                self._log.log_instant(
                    "", "Public Access",
                    "Skipped auto-resume on launch: cloudflared isn't installed.",
                    "expose_api")
            else:
                start_ok, start_error = self._tunnel.start(expose_settings["port"])
                if start_ok:
                    self._log.log_instant(
                        "", "Public Access",
                        "Tunnel auto-resumed on launch (kept on from last session).",
                        "expose_api")
                    try:
                        threading.Thread(
                            target=self._watch_public_access_tunnel_startup,
                            daemon=True,
                        ).start()
                    except Exception:
                        pass
                else:
                    self._log.log_instant(
                        "", "Public Access",
                        f"Auto-resume on launch failed: {start_error}", "expose_api")

        # -- Queue section state --
        # Each entry: {"task": Task, "path": Path|None, "repeat_count": int,
        # "start_fields": (h,m,s)|None, "stop_fields": (h,m,s)|None,
        # "completed": bool}. Positions (the "task id" the reorder/delete
        # UI works with) are always 1-based list indices, recomputed on
        # every render -- nothing else tracks a persistent id, since the
        # positional model means the id *is* the position.
        self._task_queue: list = []
        self._current_queue_name: Optional[str] = None  # set on save/load, shown read-only
        self._current_queue_path: Optional[Path] = None  # set on save/load, drives the picker's "selected" highlight
        self._queue_playing = False
        self._queue_active_position = 0   # 1-based position currently running, 0 if none
        self._queue_thread: Optional[threading.Thread] = None
        self._queue_stop_event: Optional[threading.Event] = None
        self._queue_log_id: Optional[int] = None
        # Skip/Previous support -- lets the currently-running entry's
        # turn be aborted from outside and the worker loop redirected
        # to a specific position, rather than just advancing by one.
        self._queue_current_entry_stop_event: Optional[threading.Event] = None
        self._queue_jump_to_index: Optional[int] = None
        self._queue_skip_requested = False
        self._queue_skip_prev_toast = ""
        self._queue_pause_event: Optional[threading.Event] = None
        self._queue_paused = False
        self._queue_pause_toast = ""      # one-shot "Queue paused/resumed successfully." message
        self._queue_status = ""
        self._queue_start_wait_display = ""
        self._queue_stop_deadline_display = ""
        self._queue_reorder_error = ""
        self._queue_reorder_toast = ""    # one-shot success message
        self._queue_delete_error = ""
        self._queue_delete_toast = ""     # one-shot success message
        self._queue_save_error = ""
        self._queue_save_toast = ""       # one-shot success message
        self._queue_load_error = ""
        self._queue_load_toast = ""       # one-shot success message
        self._queue_unload_toast = ""     # one-shot yellow "Unloaded: X" info message

        # -- global hotkeys: one isolated subprocess for the app's
        #    entire lifetime (see hotkey_process.py for why a separate
        #    process, not just a thread) --
        self._hotkey_process = None
        self._hotkey_queue = None
        self._hotkey_reader_stop: Optional[threading.Event] = None
        self._hotkey_reader_thread: Optional[threading.Thread] = None
        self._hotkey_watchdog_stop: Optional[threading.Event] = None
        self._hotkey_watchdog_thread: Optional[threading.Thread] = None
        self._hotkey_restart_count = 0
        self._hotkey_customize_error = ""
        self._hotkey_customize_toast = ""    # one-shot success message

        # -- Task Hotkeys: per-task/queue global hotkey triggers, a
        #    completely separate registry from the 14 built-in
        #    actions above (see task_hotkey_persistence.py's own
        #    module docstring for the full "why a separate store"
        #    reasoning). {identifier: {"kind": "task"|"queue",
        #    "combo": pynput-format string}}, identifier being the
        #    exact same task.json/queue-folder path string Schedule's
        #    own scheduled items already key task/queue assignments
        #    by. Loaded once here at startup; every mutation below
        #    (save_task_hotkey/reset_task_hotkeys) both updates this
        #    in-memory copy AND persists the whole thing via
        #    task_hotkey_persistence.save_task_hotkeys, the same
        #    "mutate in memory, then re-save the full registry"
        #    pattern _schedule_worker already uses for
        #    _scheduled_items/schedule_persistence.
        self._task_hotkey_assignments = _task_hotkey_persistence.load_task_hotkeys()
        # {synthetic_action_name: (kind, identifier)} -- rebuilt every
        # time _start_hotkey_listener runs (see that method) so the
        # hotkey reader thread (_hotkey_reader_loop) can tell a
        # task/queue hotkey's own synthetic action name apart from one
        # of the 14 real ACTIONS keys and dispatch accordingly.
        self._task_hotkey_dispatch = {}
        self._task_hotkey_error = ""
        self._task_hotkey_toast = ""      # one-shot success message
        self._task_hotkey_field_error = ""  # the one hotkey-combo field's own error

    def _set_window(self, window: webview.Window):
        self._window = window

    def _eval(self, js: str):
        if self._window is not None:
            try:
                self._window.evaluate_js(js)
            except Exception:
                pass

    def _push(self, fn: str, *args):
        """Pushes one state update to EVERY frontend currently listening:
        the desktop window (directly, via _eval -> evaluate_js) and any
        remote browser sessions (via the Network API's live SSE stream).

        Before this existed, a remote session only ever saw what it had
        explicitly asked for -- a countdown ticking, a recording finishing,
        or a queue advancing never reached it until something happened to
        trigger a fresh request. Routing the existing pushes through here
        closes that gap without any per-screen plumbing: the same call that
        already updated the desktop now also reaches the browser.

        What may actually leave this machine is decided entirely by
        expose_api.broadcast (deny-by-default allowlist + the same
        per-section visibility gating the /api/* path enforces) -- not
        here, so there is exactly one place that answers "is this allowed
        out". A remote broadcast failing can never disturb the desktop
        push, which has already happened by then."""
        self._eval(f"window.{fn}({', '.join(json.dumps(a) for a in args)})")
        server = getattr(self, "_expose_server", None)
        if server is not None:
            try:
                server.broadcast(fn, list(args))
            except Exception:
                pass

    def _show_floating_toast(self, message: str, kind: str = "success"):
        """Fires a floating, top-right notification (see app.js's own
        showFloatingToast and style.css's #floating-toast-container
        comment for the full design) -- visible regardless of which
        section is currently on screen, unlike the section-scoped
        inline toasts (self._play_select_toast and friends, rendered
        via app.js's plain showToast). Reserved for messages worth
        seeing even if the user isn't looking at the section they're
        about -- e.g. a task auto-reloading in Play/Describe/Edit as a
        side effect of re-recording while still on the Record screen,
        where the equivalent inline toast would render into a section
        that's currently display:none and never actually be seen.

        Deliberately a plain one-off _eval call, not a piece of
        persisted state threaded through one of the *_state_dict
        methods: a floating toast manages its own lifecycle entirely
        client-side (its own auto-dismiss timer, its own removal from
        the DOM) once shown, so there's nothing about "is one currently
        showing" worth the backend tracking as state at all -- this
        only ever needs to say "show this once, right now", exactly
        like a JS function call, not a render.

        A pure best-effort desktop-window nicety: unlike the inline
        toasts above, this has no remote/HTTP equivalent (there's no
        live push to a remote browser at all -- see _clear_toast_soon's
        own docstring on why -- and a one-off imperative call has
        nothing for a later poll-based refresh to even pick up), so a
        remote session simply never sees these. That's an acceptable
        gap for what's fundamentally a convenience layered on top of
        the inline toasts, not a replacement for them."""
        self._push("showFloatingToast", message, kind)

    def _report_window_drift(self, ctx, expected, actual, log_id: Optional[int]) -> None:
        """Shared drift-reporting logic for Play and Queue (see each
        one's own on_window_drift callback, passed into Player as
        on_window_drift -- see that class's own docstring for exactly
        when this fires: once per window the first time it's touched
        in a replay, and only when it still doesn't match closely
        enough even after any restoration attempt).

        Surfaces the SAME piece of information two ways, matching how
        this app already treats "something worth noticing regardless
        of which section you're on" (see _show_floating_toast's own
        docstring): a floating toast for immediate, in-the-moment
        visibility, and a permanent note on the run's own Activity Log
        entry (append_description -- the same mechanism screen-
        recording step logging already uses) so a scheduled/unattended
        run nobody was watching still leaves a real, inspectable
        record of what drifted and how, not just a toast that came and
        went with nobody there to see it.

        Message wording is deliberately specific about WHICH kind of
        mismatch this is (window not open at all, vs. wrong minimized/
        maximized state, vs. just moved/resized) rather than one
        generic "drift detected" for every case -- the three cases
        call for different responses from a person reading this
        (reopen the app vs. nothing to do, it'll still likely work vs.
        maybe re-record this step), and collapsing them into one
        message would hide that."""
        window_label = ctx.window_title or ctx.app_name or "a window"
        if actual is None:
            message = f"'{window_label}' doesn't appear to be open -- this step may not work as recorded."
        elif expected.window_state != actual.window_state:
            message = (f"'{window_label}' is {actual.window_state} but was recorded "
                        f"{expected.window_state} -- this step may not work as recorded.")
        else:
            message = f"'{window_label}' has moved or resized since this task was recorded."
        self._show_floating_toast(message, kind="info")
        if log_id is not None:
            self._log.append_description(log_id, f"Drift: {message}")

    def _play_sound_async(self, fn):
        """Queues `fn` (one of sound.py's own play_*_sound functions,
        passed by reference, never called with () first) onto sound.py's
        own GLOBAL, process-wide sound thread (see sound.play_async's
        own docstring for the full "why global, not per-Api-instance"
        reasoning) -- a thin pass-through kept here so every existing
        webui_app.py call site (self._play_sound_async(...)) didn't
        need touching when the actual queue moved to live in sound.py
        itself. That move was the real fix for a genuinely reported
        bug: a per-Api-instance queue here only ever covered sound
        calls made through THIS class -- it never covered recorder.py's
        own direct play_start_sound/play_stop_sound calls (made on
        whatever thread triggers Recorder.start()/stop(), completely
        uncoordinated against this queue, since Recorder has no access
        to it), which could still race a queued call here and cause a
        winsound.Beep to fail outright, exactly the intermittent
        "sound sometimes doesn't play" symptom that kept recurring even
        after this per-instance version was already in place."""
        _sound.play_async(fn)

    def _clear_toast_soon(self, attr_name: str, delay: float = 2.0):
        """Clears a one-shot toast/message attribute a little while
        after it was set and pushed, instead of immediately within the
        very same method call that set it.

        Doesn't change anything for the desktop window: its push
        (self._eval -> window.evaluate_js, happening inside that same
        earlier call, before this delay even starts) already delivered
        the message synchronously, so clearing the underlying
        attribute a moment later has no visible effect there either
        way -- the window already rendered the real value.

        It matters for a remote/HTTP session specifically: there's no
        live push over HTTP (see expose_api.py's module docstring), so
        a remote browser only ever sees this value through its own,
        separate, slightly-later refresh (app.js's
        window.__onRemoteApiCall / refreshRemoteState, fired after the
        original request's response already came back). Clearing
        immediately, within the same request that set it, meant that
        by the time that follow-up refresh arrived, the value was
        already back to "" again -- the message was set and erased
        entirely within the original request, and a remote user would
        never see it at all. This delay just needs to outlast that one
        follow-up round trip (generous at 2 seconds for anything on a
        local network) without leaving the value around indefinitely,
        so a much later, unrelated refresh doesn't resurrect an old
        message.
        """
        timer = threading.Timer(delay, lambda: setattr(self, attr_name, ""))
        timer.daemon = True
        timer.start()

    # -- initial state (called once on page load) ---------------------------

    # -- Authentication -----------------------------------------------------
    #
    # Gates the two things that actually matter for the current (local
    # desktop, no network listener yet) threat model: the full state
    # dump get_initial_state() returns (see below -- refuses outright
    # while unauthenticated, rather than trusting the frontend not to
    # ask), and the global hotkey listener (only started from
    # _finish_login below, once, on first successful login -- see
    # launch(), which no longer starts it unconditionally at process
    # start the way it used to, specifically so a hotkey can't
    # trigger a real action, e.g. starting a recording, before login).
    #
    # Individual Api methods beyond those two are NOT separately
    # gated in this pass -- every one of them today is only ever
    # called from this same process's own JS (there is no network
    # listener yet for an outside caller to reach them through at
    # all), and the frontend itself never renders or wires up the
    # main UI until authenticated (see webui/app.js's boot sequence).
    # When the network-exposed surface in README.md's Authentication
    # section actually gets built, *that* is the point individual
    # state-mutating methods need their own explicit session-token
    # check too, since at that point there's a real caller these
    # methods need defending against that isn't just "this app's own
    # trusted local JS" anymore.

    def get_auth_state(self) -> dict:
        if self._expose_server.is_remote_call():
            # THIS request's own session validity -- not
            # self._authenticated, which is the desktop window's own,
            # entirely separate login state (shared process-wide).
            # Without this split, any remote client would appear
            # "already logged in" simply because the desktop's owner
            # happens to be logged in on their own machine, and would
            # see the real app UI (with real data, since
            # get_initial_state would still correctly 401 it) render
            # empty and broken underneath instead of ever being shown
            # a login form. error/lockedSeconds are deliberately left
            # at their empty defaults here too, rather than reusing
            # the desktop's own _auth_error/_auth_locked_seconds --
            # those describe the desktop window's last login attempt,
            # not this session's; login()/setup_credentials() already
            # return this session's own error directly in their
            # response instead (see their remote branches).
            return {
                "needsSetup": self._needs_setup,
                "authenticated": self._expose_server.is_remote_call_authenticated(),
                "error": "",
                "lockedSeconds": 0,
            }
        return {
            "needsSetup": self._needs_setup,
            "authenticated": self._authenticated,
            "error": self._auth_error,
            "lockedSeconds": self._auth_locked_seconds,
        }

    def _push_auth_state(self):
        self._eval(f"window.renderAuthState({json.dumps(self.get_auth_state())})")

    def setup_credentials(self, username: str, password: str, confirm_password: str):
        """First-run only -- see _needs_setup. Refuses if credentials
        already exist (changing an existing password is a separate,
        already-authenticated flow -- see change_password below -- not
        this one), so this can't be called a second time to silently
        reset someone else's already-configured login."""
        is_remote = self._expose_server.is_remote_call()

        def _fail(error: str) -> dict:
            if is_remote:
                # This session's own error, returned directly -- a
                # remote client never receives the push _push_auth_state
                # below sends (see pywebview_shim.js's own docstring on
                # why), so the response itself has to carry it.
                return {"ok": False, "error": error}
            self._auth_error = error
            self._push_auth_state()
            return {"ok": False}

        if not self._needs_setup:
            return _fail("Setup has already been completed.")

        username = (username or "").strip()
        username_error = _auth.validate_new_username(username)
        if username_error:
            return _fail(username_error)
        if password != confirm_password:
            return _fail("Passwords don't match.")
        error = _auth.validate_new_password(password, username)
        if error:
            return _fail(error)

        _auth.set_credentials(username, password)
        self._needs_setup = False

        if is_remote:
            # Deliberately does NOT auto-authenticate this connection
            # the way the desktop branch below does for itself --
            # expose_api.py's do_POST issues this session its own
            # fresh cookie right after this returns {"ok": True},
            # which is what actually logs this particular
            # browser/device in. Nothing here touches
            # self._authenticated, the hotkey listener, or pushes
            # anything to the desktop window; those describe the
            # desktop window's own, unrelated login state, which a
            # first-run setup performed from across the network must
            # never be able to flip on its behalf.
            self._auth_error = ""
            return {"ok": True}

        self._auth_error = ""
        # Auto-authenticate straight after setup -- the person just
        # typed this exact password into this exact form a moment
        # ago; making them immediately retype it into a second, login
        # form right after would be security theater, not a real
        # additional check (there was never a point between the two
        # forms where someone else could have taken over the
        # keyboard that a second prompt would meaningfully guard
        # against).
        self._finish_login()
        return {"ok": True}

    def check_password_requirements(self, password: str, username: str = "") -> dict:
        """Live, client-facing breakdown of validate_new_password's own
        requirements -- called (debounced) on every keystroke by the Auth
        Setup and Change Password forms' own live requirement checklists
        (see webui/app.js) so the UI can show a real-time checkmark per
        requirement without duplicating auth.py's own rules -- especially
        the common-weak-password list -- a second time in JavaScript,
        where they could silently drift out of sync. Read-only and
        side-effect-free: safe to call as often as the UI likes, including
        from the pre-authentication Auth Setup screen (see expose_api.py's
        own pre-auth allowlist, which this method is added to for exactly
        that reason)."""
        return _auth.password_requirement_checks(password or "", username or "")

    def check_username_requirements(self, username: str) -> dict:
        """Live, client-facing breakdown of validate_new_username's own
        format rules -- called (debounced) by the Auth Setup screen's own
        username field as someone types, so the checklist can show a
        real-time checkmark per requirement without duplicating the
        regex-based rules a second time in JavaScript. Read-only and
        side-effect-free. Reachable pre-authentication (see expose_api.py's
        own pre-auth allowlist, which this is added to for the same reason
        check_password_requirements already is)."""
        return _auth.username_requirement_checks(username or "")

    def login(self, username: str, password: str):
        is_remote = self._expose_server.is_remote_call()

        def _fail(error: str, locked_seconds: int = 0) -> dict:
            if is_remote:
                # This session's own error/lockout, returned directly
                # -- a remote client never receives the push
                # _push_auth_state below sends (see
                # pywebview_shim.js's own docstring on why), so the
                # response itself has to carry it.
                return {"ok": False, "error": error, "lockedSeconds": locked_seconds}
            self._auth_error = error
            self._auth_locked_seconds = locked_seconds
            self._push_auth_state()
            return {"ok": False}

        if self._needs_setup:
            return _fail("Set up a username and password first.")

        locked, remaining = _auth.get_lockout_status(username)
        if locked:
            return _fail(f"Too many failed attempts. Try again in {remaining}s.", remaining)

        ok, error = _auth.verify_credentials(username, password)
        if not ok:
            still_locked, remaining = _auth.get_lockout_status(username)
            return _fail(error, remaining if still_locked else 0)

        if is_remote:
            # This browser/device's own session cookie is what
            # actually authenticates it from here -- expose_api.py's
            # do_POST issues a fresh one the instant this returns
            # {"ok": True}. Deliberately doesn't touch
            # self._authenticated, the hotkey listener, or push
            # anything to the desktop window: those describe the
            # DESKTOP window's own, entirely separate login state,
            # which a phone or another PC logging in over the network
            # must never be able to flip on its behalf (imagine
            # someone else's phone login silently switching what the
            # desktop owner sees on their own screen, mid-use).
            return {"ok": True}

        self._finish_login()
        return {"ok": True}

    def _finish_login(self):
        self._authenticated = True
        self._session_token = _auth.create_session_token()
        self._auth_error = ""
        self._auth_locked_seconds = 0
        self._push_auth_state()
        # Hotkeys are only ever live once authenticated -- see this
        # section's own opening comment for why they can't be started
        # any earlier than this.
        self._start_hotkey_listener()

    def try_auto_login(self):
        """Skips the login screen entirely for this launch if -- and
        only if -- credentials already exist AND the person previously
        opted into this on THIS computer (see auth.py's own
        is_auto_login_enabled docstring for the full "why off by
        default" reasoning). Reuses _finish_login wholesale, so an
        auto-logged-in session is indistinguishable from a manually
        logged-in one in every other way (same session token, same
        hotkey-listener start, same state push) -- there's no separate
        "auto" code path anywhere else in this app to keep in sync.

        Deliberately NOT called from inside __init__ itself, the same
        reasoning as resume_persisted_schedule's own docstring:
        _finish_login starts a real background hotkey-listener process
        before __init__ has necessarily finished setting up every
        field that process's own reader thread might touch -- called
        once, right after Api() is fully constructed, from launch(),
        same as that method.

        This ONLY ever applies to the local desktop window's own
        authentication -- the network-exposed surface (expose_api.py's
        own session-cookie system) has no concept of this at all and
        is entirely unaffected; a remote browser/device still always
        has to log in itself, regardless of what this computer's own
        local preference is set to."""
        if self._authenticated or self._needs_setup:
            return
        if _auth.is_auto_login_enabled():
            self._finish_login()

    def set_auto_login(self, enabled: bool, current_password: str):
        """The Account section's own toggle for is_auto_login_enabled.
        Requires the current password to change either direction --
        same "every sensitive Account action re-authenticates, even
        locally, even to turn something OFF" consistency the rest of
        this section already follows (change_password, change_username,
        reset_account, uninstall_app all do the same)."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        username = _auth.get_username() or ""
        ok, _ = _auth.verify_credentials(username, current_password or "")
        if not ok:
            return {"ok": False, "error": "Current password is incorrect."}
        _auth.set_auto_login_enabled(bool(enabled))
        self._log.log_instant(
            "", "Auto-Login",
            "Enabled -- this computer will skip the login screen from now on."
            if enabled else "Disabled -- this computer will ask to log in again.",
            "account")
        self._push_log_state()
        return {"ok": True, "enabled": bool(enabled)}

    def get_auto_login_state(self) -> dict:
        if not self._authenticated:
            return {"enabled": False}
        return {"enabled": _auth.is_auto_login_enabled()}

    def logout(self):
        """Refuses outright while a recording or any playback is
        actively in progress -- logging out stops the global hotkey
        listener (see _finish_login's own comment on why it can't run
        pre-auth), and the main UI becomes hidden behind the login
        screen at the same moment, so an in-progress recording/
        playback that logout didn't block would become strandable:
        no hotkey and no visible STOP button left to end it with.
        Recording/playback itself keeps running regardless (it's
        driven by Recorder/Player's own OS-level hooks, not by
        whether anyone's authenticated), just with no way left to stop
        it short of closing the whole app -- exactly what this guard
        exists to prevent.

        A remote call takes a completely different, much simpler path
        (see the early return below): it only ever ends THAT one
        session, never the desktop window's own login state, and none
        of the recording/playback guarding above is a remote concern
        in the first place -- Record is always blocked over the
        network regardless of login state (see expose_api.py), and
        nothing about ending one remote session strands anything the
        desktop window itself is doing."""
        if self._expose_server.is_remote_call():
            self._expose_server.invalidate_current_session()
            return {"ok": True}
        if self._recording or self._counting_down or self._any_play_active():
            return {"ok": False,
                    "error": "Can't log out while a recording or task is in progress. "
                             "Stop it first."}
        self._authenticated = False
        self._session_token = None
        self._stop_hotkey_listener()
        self._push_auth_state()
        return {"ok": True}

    def change_password(self, current_password: str, new_password: str, confirm_new_password: str):
        """Requires the *current* password, not just an already-
        authenticated session -- someone who left the app open and
        unlocked shouldn't be able to lock the real owner out entirely
        by silently swapping the password to one only they know."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}

        username = _auth.get_username() or ""
        ok, _ = _auth.verify_credentials(username, current_password or "")
        if not ok:
            return {"ok": False, "error": "Current password is incorrect."}
        if new_password != confirm_new_password:
            return {"ok": False, "error": "New passwords don't match."}
        error = _auth.validate_new_password(new_password, username)
        if error:
            return {"ok": False, "error": error}

        _auth.set_credentials(username, new_password)
        self._log.log_instant("", "Change Password", "Password changed.", "account")
        self._push_log_state()
        return {"ok": True}

    def change_username(self, new_username: str, current_password: str):
        """Requires the current password -- see change_password's own
        docstring for why. Delegates the actual validation/verification
        to auth.change_username; this wrapper only adds the same
        "must be an already-authenticated session" gate change_password
        has."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        old_username = _auth.get_username() or ""
        ok, error = _auth.change_username(new_username, current_password or "")
        if not ok:
            return {"ok": False, "error": error}
        self._log.log_instant("", "Change Username",
                               f"Changed from '{old_username}' to '{new_username}'.", "account")
        self._push_log_state()
        return {"ok": True, "username": new_username}

    def get_current_username(self) -> dict:
        if not self._authenticated:
            return {"username": ""}
        return {"username": _auth.get_username() or ""}

    def reset_account(self, current_password: str):
        """The Account section's own "factory reset" -- deletes
        EVERYTHING this app has ever written under ~/.memory_asst
        (credentials, every setting, every scheduled item) and every
        recorded task/queue/screen recording, returning the app to
        exactly the state a genuinely fresh install would be in (the
        next launch shows first-run setup again, not a login screen).
        Requires the current password -- same reasoning as
        change_password/change_username's own docstrings, just for a
        meaningfully more destructive action: someone who left the app
        open and unlocked shouldn't be able to wipe the real owner's
        entire task library and account by walking up to an already-
        open window.

        Refuses outright while anything is actively recording/playing
        (see _any_automation_active) rather than trying to gracefully
        interrupt it mid-action and THEN wipe everything out from
        under it -- simpler and safer than the alternative, and
        consistent with how several other sensitive actions in this
        app already handle the same conflict (see save_custom_hotkeys'
        own identical guard, for one).

        self._authenticated (and every remote session -- see
        invalidate_all_sessions below) is flipped OFF the moment the
        password check succeeds and reset genuinely begins, BEFORE any
        of the actual deletion work -- not at the end, the way the
        in-memory-field reset further down still happens. This is a
        real, backend-enforced lockout, not just a frontend visual
        one: every other API method in this app already independently
        checks self._authenticated before doing anything (see
        change_password, save_custom_hotkeys, begin_play, and so on),
        so flipping it this early means every one of them already,
        automatically refuses for the whole rest of this method's own
        execution -- no separate "reset in progress" flag needed to
        thread through the rest of the app, and no window where a
        request that happened to interleave mid-deletion could still
        succeed against half-deleted data.

        Deletes the whole ~/.memory_asst directory in one recursive
        removal (auth.AUTH_DIR's own parent) rather than enumerating
        every individual settings file/subdirectory by name -- the
        complete, always-correct-even-as-new-features-add-new-files
        way to guarantee "everything" actually means everything, not
        whatever this method happened to remember to list. Following
        that, the in-memory fields that would otherwise still reflect
        the now-deleted data are explicitly reset too (see the targeted
        list below) -- re-running __init__ on a live, already-running
        instance was deliberately avoided: it would recreate locks/
        thread references over ones already in use, a real correctness
        risk for no benefit over just resetting the specific fields
        that actually need it.

        Does NOT reload the window itself -- see finish_reset_and_reload,
        called separately by the frontend once it's shown a success
        message for a moment (see app.js's own runResetProgress). A
        full page reload is what guarantees every OTHER section's own
        JS-side fields/error messages genuinely reset too, rather than
        this method trying to reach into and clear each one
        individually from the backend."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._any_automation_active():
            return {"ok": False,
                     "error": "Can't reset while a recording or playback is in progress."}

        username = _auth.get_username() or ""
        ok, _ = _auth.verify_credentials(username, current_password or "")
        if not ok:
            return {"ok": False, "error": "Current password is incorrect."}

        # Everything from here on is real, committed reset work -- see
        # this method's own docstring for why the lockout happens now,
        # not after.
        self._authenticated = False
        self._needs_setup = True
        self._session_token = None
        try:
            if self._expose_server.is_running():
                self._expose_server.stop()
            else:
                self._expose_server.invalidate_all_sessions()
        except Exception:
            pass
        self._push_auth_state()

        try:
            self._stop_hotkey_listener()
        except Exception:
            pass
        try:
            self._stop_hotkey_watchdog()
        except Exception:
            pass
        if _autostart.is_enabled():
            try:
                _autostart.disable()
            except Exception:
                pass

        try:
            if _auth.AUTH_DIR.is_dir():
                shutil.rmtree(_auth.AUTH_DIR)
            reset_ok = True
        except OSError as e:
            reset_ok = False
            reset_error = f"Some files couldn't be deleted: {e}"

        # In-memory fields mirroring what was just deleted from disk --
        # see this method's own docstring for why these are reset
        # explicitly rather than via a broader re-init.
        self._scheduled_items = []
        self._recorded_tasks_cache = []
        self._saved_queues_cache = []
        self._task_queue = []
        self._current_queue_name = None
        self._current_queue_path = None
        pb_defaults = _playback_settings.load_settings()
        self._playback_settle_ms = pb_defaults["settle_ms"]
        self._playback_speed = pb_defaults["speed"]
        self._playback_verify_focus = pb_defaults["verify_focus"]
        self._playback_restore_window_state = pb_defaults["restore_window_state"]
        self._tray = None

        self._push_record_state()
        self._push_play_state()
        self._push_describe_state()
        self._push_queue_state()
        self._push_schedule_state()
        self._push_edit_state()
        self._push_manage_state()
        self._push_log_state()

        if not reset_ok:
            return {"ok": False, "error": reset_error}
        return {"ok": True}

    def finish_reset_and_reload(self):
        """Called by the frontend once it's shown a "Reset complete"
        message for a moment (see app.js's own runResetProgress),
        right before it reloads itself. This method does NOT touch
        self._window or trigger the reload itself -- see the "Real bug"
        section below for why. It exists purely as a confirmation gate:
        the frontend only reloads if this call actually succeeds,
        which only happens if reset_account() genuinely already ran
        (self._needs_setup is True, self._authenticated is False) --
        without this check, a stray/duplicate call to reload the page
        for some unrelated reason would have nothing stopping it.

        Local-desktop-only, like every other method that touches
        self._window-adjacent state -- a remote caller has no window
        of its own for this to mean anything for.

        # Real bug, reported twice from live Windows runs, second time
        # after an initial fix attempt that still wasn't enough

        First report: self._window.load_url() called SYNCHRONOUSLY,
        from within the very API call the frontend's own JS was still
        awaiting a return value from, froze the app --
        webview.errors.WebViewException: Main window failed to start,
        raised from inside pywebview's own return-value delivery
        machinery (evaluate_js() trying to hand this call's own return
        value back to a JS callback registry that the reload had
        already invalidated).

        First fix attempt: deferred the load_url() call to a background
        thread with a short delay, reasoning that letting the return
        value finish delivering first before reloading would resolve
        the conflict. Confirmed by re-testing that this fixed THAT
        specific timing window -- but the SAME freeze recurred on a
        second live run regardless, meaning the deferred-thread
        approach didn't fully eliminate the underlying problem, only
        narrowed when it could occur. Rather than keep guessing at
        additional timing adjustments to the same fundamentally fragile
        approach (Python code, on some background thread, telling the
        webview control to navigate out from under whatever the JS
        engine is currently doing), this switches to a categorically
        different fix: self._window.load_url() is not called from
        Python at all anymore. The actual reload is now
        window.location.reload() called directly from app.js's own
        runResetProgress, after this call resolves -- a plain,
        standard, purely client-side browser API with no cross-thread
        Python/webview-control interaction of any kind, and therefore
        no version of this specific class of race condition to hit."""
        if self._expose_server.is_remote_call():
            return {"ok": False, "error": "Not available remotely."}
        if not self._needs_setup or self._authenticated:
            return {"ok": False, "error": "Nothing to finish."}
        return {"ok": True}

    def uninstall_app(self, current_password: str):
        """The Account section's own "remove memory_asst entirely" --
        see uninstall.py's own module docstring for the full mechanics
        (a detached helper process does the actual deletion, since a
        running program generally can't remove itself). This method's
        own job is narrow: verify the password, confirm nothing's
        actively running, gather known child-process PIDs, hand off to
        the helper, and -- only once that hand-off genuinely succeeded
        -- perform the exact same graceful shutdown-and-exit sequence
        the tray's own Quit action already uses (see webui_app.py's own
        _tray_quit), so the app actually closes and releases its own
        files for the helper to then safely remove.

        Known child PIDs (the hotkey listener process, a running
        QuickTunnel/cloudflared process) are captured HERE, before any
        shutdown happens -- see _uninstall.start_uninstall's own
        extra_pids parameter. This is a defense-in-depth safety net on
        top of _shutdown itself actually stopping each of them (see
        that method's own comment on the tunnel specifically, added
        after a confirmed report that a still-running tunnel process,
        left over because _shutdown never stopped it, kept this app's
        own folder open as its inherited current directory long enough
        to leave an empty, undeleted folder behind even after the
        launching terminal was closed): the uninstall helper will now
        wait for these PIDs to genuinely exit too, not just the main
        process, regardless of whether _shutdown's own per-process
        stop calls succeed.

        Deliberately does NOT delete anything itself before handing
        off -- see uninstall.py's own module docstring for why data
        removal has to happen from the detached helper, after this
        process has fully exited, not from here.

        If the helper fails to even start (uninstall.start_uninstall
        returns False), nothing has been touched yet at all -- this
        returns an error and the app keeps running completely
        normally, exactly as if this had never been called."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._any_automation_active():
            return {"ok": False,
                     "error": "Can't uninstall while a recording or playback is in progress."}

        username = _auth.get_username() or ""
        ok, _ = _auth.verify_credentials(username, current_password or "")
        if not ok:
            return {"ok": False, "error": "Current password is incorrect."}

        extra_pids = []
        try:
            if self._hotkey_process is not None and self._hotkey_process.is_alive():
                extra_pids.append(self._hotkey_process.pid)
        except Exception:
            pass
        try:
            tunnel_pid = self._tunnel.get_pid()
            if tunnel_pid:
                extra_pids.append(tunnel_pid)
        except Exception:
            pass

        if not _uninstall.start_uninstall(os.getpid(), extra_pids):
            return {"ok": False,
                     "error": "Could not start the uninstall process. Nothing has been changed."}

        self._log.log_instant("", "Uninstall", "Uninstall started; app is closing.", "account")
        self._show_floating_toast(
            "Uninstalling -- the app will close now and finish removing itself "
            "in the background.", kind="info")

        def _do_quit():
            if self._window is not None:
                _tray_quit(self, self._window)

        threading.Thread(target=_do_quit, daemon=True).start()
        return {"ok": True}

    # -- Expose API -----------------------------------------------------------

    def get_expose_api_state(self) -> dict:
        if not self._authenticated:
            return {}
        settings = _expose_api.load_settings()
        state = {
            "enabled": settings["enabled"],
            "port": settings["port"],
            "visibility": settings["visibility"],
            "sections": _expose_api.ALL_SECTIONS,
            "running": self._expose_server.is_running(),
            "error": self._expose_api_error,
            "toast": self._expose_api_toast,
            # LAN IP, not "localhost" -- this is now the address other
            # devices on the same network (a phone, another PC) need,
            # since the server binds to 0.0.0.0. See expose_api.py's
            # get_lan_ip for how it's determined and its fallback.
            "link": f"http://{_expose_api.get_lan_ip()}:{settings['port']}" if self._expose_server.is_running() else "",
            "publicAccess": self._public_access_state_dict(),
        }
        self._clear_toast_soon("_expose_api_toast")  # one-shot
        return state

    def save_expose_api_settings(self, enabled: bool, port_str: str, visibility: dict):
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}

        self._expose_api_error = ""
        port_str = (port_str or "").strip()
        # An empty port field falls back to the default rather than
        # being treated as an error -- "leave it blank to use the
        # default" matches how this was specified, same convention
        # Record's own delay fields already use.
        port = _expose_api.DEFAULT_PORT if not port_str else port_str
        ok, error, settings = _expose_api.save_settings(enabled, port, visibility)
        if not ok:
            self._expose_api_error = error
            self._push_expose_api_state()
            return {"ok": False, "error": error}

        # Bring the server's actual running state in line with what
        # was just saved -- stop it if it's running but shouldn't be,
        # (re)start it on its (possibly new) port if it should be
        # running, restart it if the port changed while already
        # running.
        was_running = self._expose_server.is_running()
        if was_running:
            self._expose_server.stop()
        if settings["enabled"]:
            start_ok, start_error = self._expose_server.start(settings["port"])
            if not start_ok:
                self._expose_api_error = start_error
                self._push_expose_api_state()
                return {"ok": False, "error": start_error}

        # A Public Access tunnel (see tunnel.py) points at a specific
        # local port -- if Network API just got turned off, or moved
        # to a different port, entirely, whatever tunnel was pointing
        # at the *old* setup is now either dangling or (worse) still
        # reachable but pointing at nothing useful. Stopping it here
        # rather than leaving it running is the same "don't silently
        # keep something this sensitive alive out from under a
        # settings change" reasoning _expose_server.stop() above
        # already gets for free from this same method.
        if self._tunnel.is_running() and (not settings["enabled"] or not was_running):
            self._tunnel.stop()

        self._expose_api_toast = "Settings saved."
        detail = f"Network API {'enabled' if settings['enabled'] else 'disabled'}"
        if settings["enabled"]:
            detail += f", port {settings['port']}"
        self._log.log_instant("", "Save Expose API Settings", detail + ".", "expose_api")
        self._push_log_state()
        self._push_expose_api_state()
        return {"ok": True}

    def reset_expose_api_settings(self):
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._expose_server.is_running():
            self._expose_server.stop()
        if self._tunnel.is_running():
            self._tunnel.stop()
        _expose_api.reset_settings()
        self._expose_api_error = ""
        self._expose_api_toast = "Settings reset to defaults."
        self._log.log_instant("", "Reset Expose API Settings", "Reset to defaults.", "expose_api")
        self._push_log_state()
        self._push_expose_api_state()
        return {"ok": True}

    def _push_expose_api_state(self):
        self._eval(f"window.renderExposeApiState({json.dumps(self.get_expose_api_state())})")

    # -- Public Access (Cloudflare Tunnel -- see tunnel.py) ---------------------
    #
    # Makes the already-running Network API server reachable from the
    # public internet, not just the local network. Two deliberate
    # points of friction on top of Network API's own settings, per the
    # earlier discussion this feature came out of: (1) never auto-
    # resumes on app launch (see __init__'s own comment on
    # self._tunnel), and (2) enabling it requires re-entering the
    # account password, which is then checked *both* for correctness
    # and for meeting the same strength bar new passwords are held to
    # (see auth.py's validate_new_password) -- a weak password is a
    # much bigger liability once the login page behind it is reachable
    # by anyone on the internet, not just this LAN.

    def download_cloudflared(self):
        """Same shape as download_ffmpeg -- runs the real download in
        a background thread, pushes progress via _push_expose_api_state
        as it goes. See that method's own docstring for the pattern
        this mirrors."""
        if self._tunnel_download_active:
            return {"ok": False}
        if not _tunnel.is_supported_platform():
            system, arch = _tunnel._current_platform_key()
            self._tunnel_download_error = (
                f"Automatic download isn't available for {system} ({arch}). "
                f"Install cloudflared yourself from "
                f"https://github.com/cloudflare/cloudflared/releases and make "
                f"sure it's on your PATH.")
            self._push_expose_api_state()
            return {"ok": False}

        self._tunnel_download_active = True
        self._tunnel_download_percent = 0
        self._tunnel_download_stage = "downloading"
        self._tunnel_download_error = ""
        self._push_expose_api_state()

        def progress_cb(percent: int, stage: str):
            self._tunnel_download_percent = percent
            self._tunnel_download_stage = stage
            self._push_expose_api_state()

        def worker():
            ok, result = _tunnel.download_and_install_cloudflared(
                progress_callback=progress_cb)
            self._tunnel_download_active = False
            if ok:
                self._tunnel_download_toast = "cloudflared downloaded and ready to use."
                self._clear_toast_soon("_tunnel_download_toast")
            else:
                self._tunnel_download_error = result
            self._push_expose_api_state()

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    def enable_public_access(self, password: str, keep_alive: bool = False):
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}

        self._public_access_error = ""
        if not self._expose_server.is_running():
            self._public_access_error = (
                "Turn on Network API first -- Public Access shares that "
                "same connection with the internet, it doesn't run on its "
                "own.")
            self._push_expose_api_state()
            return {"ok": False, "error": self._public_access_error}

        username = _auth.get_username() or ""
        verify_ok, verify_error = _auth.verify_credentials(username, password or "")
        if not verify_ok:
            self._public_access_error = verify_error
            self._push_expose_api_state()
            return {"ok": False, "error": verify_error}

        # Re-entering the *correct* password isn't enough on its own --
        # see this section's own comment above for why a weak-but-
        # correct password is specifically checked for and refused
        # here, not just accepted the way it would be for an ordinary
        # login.
        strength_error = _auth.validate_new_password(password or "", username)
        if strength_error:
            self._public_access_error = (
                f"Your account password isn't strong enough for public "
                f"internet access: {strength_error} Change your password "
                f"in Account, then try again.")
            self._push_expose_api_state()
            return {"ok": False, "error": self._public_access_error}

        cloudflared = _tunnel.find_cloudflared()
        if cloudflared is None:
            self._public_access_error = (
                "cloudflared isn't installed yet -- download it below, "
                "then try again.")
            self._push_expose_api_state()
            return {"ok": False, "error": self._public_access_error}

        settings = _expose_api.load_settings()
        start_ok, start_error = self._tunnel.start(settings["port"])
        if not start_ok:
            self._public_access_error = start_error
            self._push_expose_api_state()
            return {"ok": False, "error": start_error}

        # Everything from here on is best-effort reporting/bookkeeping
        # -- the tunnel itself is ALREADY running at this point (the
        # start_ok check above already passed), so nothing below this
        # line is allowed to prevent {"ok": True} from being returned.
        # A failure in any one piece (a bad log write, a settings-file
        # hiccup) must never look, from the frontend's side, like the
        # whole enable attempt silently died -- that's exactly what
        # leaves a person staring at a stuck "enabling..." button with
        # no public URL ever appearing, even though Public Access
        # genuinely did turn on in the background.
        try:
            # Persisted AFTER the tunnel actually started successfully,
            # not before -- a checked box that never took effect (a
            # bad password, cloudflared missing, the start call itself
            # failing) must not be remembered as "keep this on" for
            # next launch, since nothing was ever actually turned on
            # to keep.
            _expose_api.save_public_access_keep_alive(bool(keep_alive))
        except Exception:
            pass

        try:
            self._push_expose_api_state()
        except Exception:
            pass

        try:
            detail = "Tunnel starting."
            if keep_alive:
                detail += " Will auto-resume on future launches until turned off."
            self._log.log_instant("", "Enable Public Access", detail, "expose_api")
            self._push_log_state()
        except Exception:
            pass

        try:
            threading.Thread(
                target=self._watch_public_access_tunnel_startup,
                daemon=True,
            ).start()
        except Exception:
            pass
        return {"ok": True}

    def _watch_public_access_tunnel_startup(self):
        """Waits for a just-started tunnel to either get a public URL
        or die trying, then makes sure BOTH outcomes end up somewhere
        visible -- not just the success case. Shared by
        enable_public_access (spawned right after a manual Enable
        click succeeds) and Api.__init__'s own auto-resume-at-launch
        block, so a crash shortly after starting gets the same
        treatment regardless of which path started the tunnel.

        Real, confirmed gap this closes: previously, a tunnel that
        started successfully (self._tunnel.start() returning True) but
        then crashed moments later -- confirmed directly: a real
        cloudflared binary, run against a network that blocks its own
        registration request, exits within about a second every time
        -- left the Activity Log showing a plain "COMPLETED" entry for
        the original start, with nothing anywhere ever recording that
        it had actually died. The UI's own polling would eventually
        notice self._tunnel.is_running() had gone False and revert to
        the enable form (see renderPublicAccessState's own
        canOfferEnable), but the WHY was silently lost -- a person
        checking the log afterward, like this session's own report,
        would see only a success that contradicted what they'd
        actually watched happen on screen."""
        for _ in range(150):  # 30s at 0.2s/poll -- generous, not infinite
            if self._tunnel.public_url or not self._tunnel.is_running():
                break
            time.sleep(0.2)

        if self._tunnel.public_url:
            self._maybe_trigger_send_link(self._tunnel.public_url)
        elif not self._tunnel.is_running():
            # Started, then died before ever getting a URL -- log this
            # for real, with whatever real error tunnel.py's own
            # reader thread captured (see QuickTunnel's own _read_output),
            # and surface it as the current error too, so it's visible
            # even to someone who navigates away and back rather than
            # sitting and watching this happen live.
            failure_detail = (self._tunnel.error
                               or "cloudflared stopped running before a public "
                                  "address was assigned, for an unknown reason.")
            try:
                self._public_access_error = failure_detail
                self._log.log_instant("", "Public Access", failure_detail, "expose_api")
                self._push_log_state()
            except Exception:
                pass
        else:
            # Still running, just slow to register -- not an error,
            # simply not resolved within this generous window; the
            # frontend's own ongoing polling (see renderPublicAccessState's
            # own health-check fallback) will pick up the URL whenever
            # it does land, however long that turns out to take.
            pass

        try:
            self._push_expose_api_state()
        except Exception:
            pass

    def disable_public_access(self):
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        self._tunnel.stop()
        # Unconditional, regardless of what the checkbox currently
        # shows in the frontend -- clicking Disable IS the "turn it
        # off manually" action the checkbox's own label promises (see
        # expose_api.py's own save_public_access_keep_alive docstring).
        # A future launch must never auto-resume something that was
        # just deliberately turned off.
        _expose_api.save_public_access_keep_alive(False)
        self._public_access_error = ""
        self._public_access_toast = "Public access turned off."
        self._log.log_instant("", "Disable Public Access", "Tunnel stopped.", "expose_api")
        self._push_log_state()
        self._push_expose_api_state()
        self._clear_toast_soon("_public_access_toast")  # one-shot
        return {"ok": True}

    def get_cloudflared_download_status(self):
        """Read-only poll target, same reasoning as get_ffmpeg_
        download_status -- for a remote/web session, which doesn't
        receive the push get_expose_api_state's own toast/state
        fields go out on automatically."""
        return {
            "active": self._tunnel_download_active,
            "percent": self._tunnel_download_percent,
            "stage": self._tunnel_download_stage,
            "error": self._tunnel_download_error,
            "installed": _tunnel.find_cloudflared() is not None,
        }

    def _send_link_task_qualification(self, kind: str) -> dict:
        """kind: "whatsapp" or "email". Returns whether the exact-
        named task this send-link slot needs currently exists and
        qualifies (Extreme priority) -- and if not, EXACTLY why, so
        the frontend can show a specific, actionable reason under the
        checkbox instead of a generic "unavailable". Looked up live
        from _recorded_tasks_cache every call, never cached, so a task
        being recorded, renamed, deleted, or re-prioritized elsewhere
        in the app is reflected the very next time this is checked.

        Deliberately does NOT require allow_interrupt on THIS task --
        WhatsApp/Email are the ones doing the interrupting here, not
        the ones being interrupted. allow_interrupt matters on
        whatever ELSE happens to be running at send time (checked
        live, at that moment -- see _send_link_worker), not as a
        qualification gate on the sender itself. The frontend's own
        instructions separately tell the person to make sure whatever
        they DO want interruptible has its own allow_interrupt set --
        see index.html's own Send Link section copy."""
        required_name = SEND_LINK_TASK_NAMES[kind]
        task_entry = None
        for entry in self._recorded_tasks_cache:
            if entry.get("name") == required_name:
                task_entry = entry
                break
        if task_entry is None:
            return {
                "qualifies": False,
                "reason": (f"No task named exactly \"{required_name}\" exists yet -- "
                           f"record one (or rename an existing task to match) to enable this."),
                "path": None,
            }
        if task_entry.get("priority") != "extreme":
            return {
                "qualifies": False,
                "reason": (f"The task \"{required_name}\" exists, but its priority isn't "
                           f"set to Extreme -- change it in Edit Task to enable this."),
                "path": task_entry.get("path"),
            }
        return {"qualifies": True, "reason": "", "path": task_entry.get("path")}

    def _send_link_state_dict(self) -> dict:
        """Embedded in _public_access_state_dict below -- recomputed
        on every single call, same "always live, never cached"
        reasoning _send_link_task_qualification itself already
        follows.

        Auto-disable: if send_link_settings (loaded fresh from disk)
        says a checkbox was left enabled, but that slot's own task no
        longer qualifies (renamed, deleted, or re-prioritized away
        from Extreme since it was last checked), it's turned back off
        HERE, persisted immediately, and logged -- the reported real
        request this satisfies: a person shouldn't have to notice on
        their own that something silently stopped working, and the
        Activity Log should carry a real record of when and why. The
        auto-disable only ever fires once per actual transition (the
        very next state computation after a checkbox is turned off
        already reads it as off, so this naturally never re-logs the
        same event twice)."""
        settings = _expose_api.load_settings()["send_link_settings"]
        whatsapp_q = self._send_link_task_qualification("whatsapp")
        email_q = self._send_link_task_qualification("email")

        changed = False
        if settings["whatsapp_enabled"] and not whatsapp_q["qualifies"]:
            settings["whatsapp_enabled"] = False
            changed = True
            self._log.log_instant(
                SEND_LINK_TASK_NAMES["whatsapp"], "Send Link Auto-Disabled",
                whatsapp_q["reason"], "expose_api")
        if settings["email_enabled"] and not email_q["qualifies"]:
            settings["email_enabled"] = False
            changed = True
            self._log.log_instant(
                SEND_LINK_TASK_NAMES["email"], "Send Link Auto-Disabled",
                email_q["reason"], "expose_api")
        if changed:
            _expose_api.save_send_link_settings(settings["whatsapp_enabled"], settings["email_enabled"])
            self._push_log_state()

        return {
            "whatsappEnabled": settings["whatsapp_enabled"],
            "emailEnabled": settings["email_enabled"],
            "whatsappQualifies": whatsapp_q["qualifies"],
            "whatsappReason": whatsapp_q["reason"],
            "emailQualifies": email_q["qualifies"],
            "emailReason": email_q["reason"],
            "whatsappTaskName": SEND_LINK_TASK_NAMES["whatsapp"],
            "emailTaskName": SEND_LINK_TASK_NAMES["email"],
            "activeKind": self._send_link_active_kind,
            "paused": self._send_link_paused,
            "statusText": self._send_link_status_text,
            "error": self._send_link_error,
            "toast": self._send_link_toast,
        }

    def _maybe_trigger_send_link(self, url: str):
        """Called the moment a tunnel's own public_url first becomes
        known (see _watch_public_access_tunnel_startup). Debounces
        against a flaky, rapidly-flapping URL by waiting a short
        settle window (_SEND_LINK_DEBOUNCE_SECONDS) and re-confirming
        the SAME url is still current before ever actually triggering
        a send -- if the tunnel restarted again in that window, or
        died, this quietly does nothing (the next real settle, if any,
        gets its own fresh chance). Never re-triggers for a url
        already sent for (_send_link_last_sent_url), so a later state
        push re-checking things can't cause a duplicate send."""
        if url == self._send_link_last_sent_url:
            return

        def _debounced_trigger():
            time.sleep(_SEND_LINK_DEBOUNCE_SECONDS)
            if self._tunnel.public_url != url or not self._tunnel.is_running():
                return  # changed again or died within the settle window -- not stable
            self._send_link_last_sent_url = url
            self._send_link_worker(url)

        threading.Thread(target=_debounced_trigger, daemon=True).start()

    def _send_link_worker(self, url: str):
        """Runs the WhatsApp-then-Email send sequence for a newly
        settled public URL -- see _maybe_trigger_send_link for the
        debounce that calls this. Order is fixed (WhatsApp, then
        Email), not configurable -- the frontend's own instructions
        tell the person this up front. Each slot is skipped silently
        (no error logged) if it isn't currently enabled+qualifying --
        see _send_link_task_qualification -- since "not opted in" is
        the ordinary, expected case here, not a problem to report.

        A manual Stop (see stop_send_link_task) aborts the WHOLE
        sequence, not just the one task in flight -- if WhatsApp gets
        stopped, Email does not then run in its place; a deliberate
        Stop is read as "not right now", not "skip ahead"."""
        self._send_link_stop_event = threading.Event()
        for kind in ("whatsapp", "email"):
            if self._send_link_stop_event.is_set():
                break
            settings = _expose_api.load_settings()["send_link_settings"]
            if not settings.get(f"{kind}_enabled"):
                continue
            qualification = self._send_link_task_qualification(kind)
            if not qualification["qualifies"]:
                continue
            self._run_one_send_link_task(kind, qualification["path"], url)
        self._send_link_stop_event = None

    def _run_one_send_link_task(self, kind: str, task_path: str, url: str):
        """Actually runs one of the two Send Link tasks -- pausing
        whatever's currently active first if it's genuinely safe to
        (see below), copying the CURRENT url to the clipboard right
        before playing (never earlier -- something else could still
        be running between when this was decided and when it's this
        task's actual turn), running it via its own isolated player
        (its own Pause/Resume/Stop, entirely separate from the
        ordinary Play screen's, since this doesn't touch
        self._playing/_play_pause_event at all), then resuming
        whatever was paused, if anything, afterward.

        What counts as "safe to pause": only an actively PLAYING
        single task (self._playing) whose own loaded task has
        allow_interrupt set -- the exact same rule ordinary Tier-2
        preemption already uses (see _preemption_watcher), no special
        bypass for these two tasks (confirmed design: WhatsApp/Email
        can only interrupt something that itself opted in). A running
        QUEUE, an active recording, or an active Preview are never
        paused -- this simply WAITS for them to finish naturally
        first, matching how recording specifically is already treated
        as never-interruptible elsewhere in this app."""
        label = SEND_LINK_TASK_NAMES[kind]
        stop_event = self._send_link_stop_event

        # -- Wait out anything that must never be interrupted --
        while self._recording or self._counting_down or self._preview_active or self._queue_playing:
            if stop_event.is_set():
                return
            time.sleep(0.5)

        # -- Pause a currently-playing single task, only if it opted in --
        paused_play = False
        if self._playing and self._play_loaded_task is not None and self._play_loaded_task.allow_interrupt:
            self._play_pause_event.set()
            for _ in range(40):  # up to ~10s to actually reach a checkpoint and pause
                if self._play_paused or stop_event.is_set():
                    break
                time.sleep(0.25)
            paused_play = True
        elif self._playing:
            # Not interruptible -- wait for it to finish naturally instead.
            while self._playing:
                if stop_event.is_set():
                    return
                time.sleep(0.5)

        if stop_event.is_set():
            if paused_play:
                self._play_pause_event.clear()
                self._play_paused = False
                self._push_play_state()
            return

        self._send_link_active_kind = kind
        self._send_link_paused = False
        self._send_link_status_text = f"Sending link via {'WhatsApp' if kind == 'whatsapp' else 'Email'}..."
        self._send_link_error = ""
        self._push_expose_api_state()

        if not _copy_url_to_clipboard(url):
            self._send_link_error = (
                f"Could not copy the URL to the clipboard -- {label} may paste "
                f"something stale or nothing at all.")

        try:
            task = Task.load(Path(task_path))
            self._send_link_pause_event = threading.Event()
            Player().play(task.events, stop_event=stop_event,
                          pause_event=self._send_link_pause_event, task_name=task.name,
                          task_dir=Path(task_path).parent)
            outcome = "cancelled" if stop_event.is_set() else "completed"
            outcome_detail = (f"Stopped manually. (URL: {url})" if stop_event.is_set()
                               else f"Sent public URL: {url}")
        except Exception as e:
            outcome = "failed"
            outcome_detail = f"Failed to run: {e} (URL: {url})"
            self._send_link_error = f"{label} failed: {e}"

        self._log.log_instant(label, "Send Link", outcome_detail, "expose_api", status=outcome)
        self._push_log_state()

        self._send_link_active_kind = None
        self._send_link_paused = False
        self._send_link_pause_event = None
        self._send_link_status_text = ""
        self._push_expose_api_state()

        if paused_play:
            self._play_pause_event.clear()
            self._play_paused = False
            self._push_play_state()

    def pause_resume_send_link_task(self):
        """Pause/Resume for whichever Send Link task (WhatsApp or
        Email) is currently mid-run -- entirely separate from Play's
        own pause_resume_play, since this runs via its own isolated
        player, not the shared Play-screen state (see
        _run_one_send_link_task's own docstring). Reported real need
        this exists for: someone needing their mouse/keyboard back
        right now, mid-send, without waiting for it to finish on its
        own."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._send_link_active_kind is None or self._send_link_pause_event is None:
            return {"ok": False}
        label = SEND_LINK_TASK_NAMES[self._send_link_active_kind]
        if self._send_link_paused:
            self._send_link_pause_event.clear()
            self._send_link_paused = False
            self._log.log_instant(label, "Send Link Resumed", "Resumed manually.", "expose_api")
        else:
            self._send_link_pause_event.set()
            self._send_link_paused = True
            self._log.log_instant(label, "Send Link Paused", "Paused manually.", "expose_api")
        self._push_log_state()
        self._push_expose_api_state()
        return {"ok": True}

    def stop_send_link_task(self):
        """Stops whichever Send Link task is currently mid-run --
        aborts the rest of the sequence too (see _send_link_worker's
        own docstring on why a manual Stop doesn't just skip ahead to
        the next one). player.py's own play() already honors
        stop_event even while blocked on pause_event, so this doesn't
        need to explicitly unpause first for the stop to take
        effect."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._send_link_active_kind is None or self._send_link_stop_event is None:
            return {"ok": False}
        label = SEND_LINK_TASK_NAMES[self._send_link_active_kind]
        self._send_link_stop_event.set()
        self._log.log_instant(label, "Send Link Stopped", "Stopped manually by the user.", "expose_api")
        self._push_log_state()
        self._push_expose_api_state()
        return {"ok": True}

    def save_send_link_settings(self, whatsapp_enabled: bool, email_enabled: bool):
        """The WhatsApp/Email checkboxes' own Save button. Refuses to
        persist a checkbox as enabled if its own task doesn't
        currently qualify -- the backend is the real guarantee here,
        not just a frontend nicety (same "don't trust the client
        alone for something this consequential" reasoning
        create_blank_task's own overwrite_confirmed parameter already
        established) -- a checkbox visually greyed out in the
        frontend must never be persistable as True regardless of what
        the request itself claims."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        whatsapp_q = self._send_link_task_qualification("whatsapp")
        email_q = self._send_link_task_qualification("email")
        final_whatsapp = bool(whatsapp_enabled) and whatsapp_q["qualifies"]
        final_email = bool(email_enabled) and email_q["qualifies"]
        _expose_api.save_send_link_settings(final_whatsapp, final_email)
        self._send_link_toast = "Send Link settings saved."
        self._push_expose_api_state()
        self._clear_toast_soon("_send_link_toast")
        return {"ok": True}

    def _public_access_state_dict(self) -> dict:
        state = {
            "supported": _tunnel.is_supported_platform(),
            "cloudflaredInstalled": _tunnel.find_cloudflared() is not None,
            "running": self._tunnel.is_running(),
            "url": self._tunnel.public_url,
            "error": self._public_access_error or self._tunnel.error,
            "toast": self._public_access_toast,
            "downloadActive": self._tunnel_download_active,
            "downloadPercent": self._tunnel_download_percent,
            "downloadStage": self._tunnel_download_stage,
            "downloadError": self._tunnel_download_error,
            "downloadToast": self._tunnel_download_toast,
            # The persisted "keep this on across restarts" choice (see
            # expose_api.py's own save_public_access_keep_alive) --
            # read fresh from disk each time rather than cached, so
            # the checkbox always reflects what's actually saved, the
            # same reasoning every other *_state_dict method here
            # already follows.
            "keepAlive": _expose_api.load_settings()["public_access_keep_alive"],
            "sendLink": self._send_link_state_dict(),
        }
        self._clear_toast_soon("_tunnel_download_toast")  # one-shot
        self._clear_toast_soon("_send_link_toast")  # one-shot
        return state

    def get_initial_state(self) -> dict:
        # self._authenticated is the DESKTOP window's own, entirely
        # separate login flag (see get_auth_state's own docstring,
        # right above this one) -- checking ONLY that here was a real,
        # confirmed bug for a remote/browser client that logs in over
        # the Network API without the desktop window itself ever being
        # logged in this same process: the transport layer
        # (expose_api.py's do_POST) already requires a genuinely valid
        # session before this method is even reached, so a remote
        # caller getting this far HAS authenticated -- just not via
        # this flag -- and was wrongly handed the same empty stub as a
        # truly logged-out caller, permanently, with no real state
        # ever rendering. is_remote_call() is checked first specifically
        # because it's already guaranteed true+valid by that same gate
        # (there's nothing further to verify), and stays independent of
        # self._authenticated either way, exactly like every other
        # remote-vs-desktop split in this class.
        authenticated = self._authenticated or self._expose_server.is_remote_call()
        if not authenticated:
            # No task names, no recording state, nothing -- just
            # enough for the frontend to know which of the two auth
            # screens (setup vs. login) to show. Every other field in
            # this dict (recordState, playState, every task/queue
            # name in every list, ...) is real user data and stays
            # withheld until login actually succeeds.
            return {"authenticated": False, "needsSetup": self._needs_setup}

        state = {
            "authenticated": True,
            "initialSection": self._initial_section,
            # None on a session where capture works, which is the
            # normal case; a string to display prominently otherwise.
            # Sent with the initial state rather than fetched
            # separately so the warning is on screen before the person
            # can start a recording that could not possibly work --
            # see display_server.py.
            "environmentWarning": _display_server.startup_warning(),
            "hotkeys": self._hotkeys_dict(),
            "recordState": self._record_state_dict(),
            "playState": self._play_state_dict(),
            "describeState": self._describe_state_dict(),
            "queueState": self._queue_state_dict(),
            "scheduleState": self._schedule_state_dict(),
            "editState": self._edit_state_dict(),
            "manageState": self._manage_state_dict(),
            "screenRecordingState": self._screen_recording_state_dict(),
            "hotkeyCustomizeState": self.get_hotkey_customize_state(),
            "taskHotkeysState": self.get_task_hotkeys_state(),
            "logState": self._log_state_dict(),
            "hiddenSections": [],
        }

        if self._expose_server.is_remote_call():
            # Only actually matters for a remote/HTTP caller -- the
            # desktop window always sees every section regardless of
            # these settings (they only ever govern what's exposed
            # over the Network API, never what the app's own owner can
            # see on their own machine).
            settings = _expose_api.load_settings()
            hidden = [s for s, private in settings["visibility"].items() if private]
            state["hiddenSections"] = hidden
            # Blank out the actual per-section data for anything
            # hidden, not just tell the frontend which nav buttons to
            # hide -- nav-hiding alone is a UI nicety a tampered or
            # hand-crafted client could ignore; this is what actually
            # keeps e.g. Manage's full recorded-task list, or Logs'
            # entries, out of the response body at all when that
            # section is marked private. (Account and Expose API have
            # no entry here to begin with -- their data only ever
            # comes back from their own dedicated methods, which are
            # separately blocked; see expose_api.py's do_POST.)
            section_state_keys = {
                "record": "recordState", "play": "playState", "describe": "describeState",
                "queue": "queueState", "edit": "editState", "manage": "manageState",
                "logs": "logState", "schedule": "scheduleState",
                "screen-recording": "screenRecordingState",
                "customize-hotkeys": "hotkeyCustomizeState",
                "task-hotkeys": "taskHotkeysState",
            }
            for section, key in section_state_keys.items():
                if section in hidden:
                    state[key] = {}

            # Always Play, not whatever the desktop window's own
            # _initial_section happens to be (its own last-used tab,
            # or a CLI launch flag -- neither means anything to a
            # phone or another PC connecting fresh). Record is always
            # hidden remotely, so Play is also the natural "first
            # useful thing to land on" default, not just an arbitrary
            # choice. Falls back further only in the (unusual) case
            # Play itself has been explicitly marked private too.
            state["initialSection"] = "play" if "play" not in hidden else (
                next((s for s in _expose_api.ALL_SECTIONS if s not in hidden), self._initial_section))

        return state

    def copy_to_clipboard_fallback(self, text: str):
        """navigator.clipboard.writeText should handle this from JS in
        the vast majority of cases; this only exists as a backstop so
        the JS promise chain still resolves cleanly if that ever throws
        (e.g. an unusual permission policy)."""
        pass

    # -- Record section ---------------------------------------------------------

    def _record_state_dict(self) -> dict:
        locked = self._recording or self._counting_down or self._create_task_active
        return {
            "recording": self._recording,
            "countingDown": self._counting_down,
            "countdownValue": self._record_countdown_value,
            "statusText": self._record_status,
            "errorText": self._record_error,
            "saveToast": self._record_save_toast,
            "recordBtnEnabled": not locked,
            # Explicitly gated on "not finishing" as well as the
            # recording/counting-down check itself -- self._recording
            # deliberately stays True for the whole duration of
            # _finish_stop_record's own background work (only flipped
            # False partway through that method, not by stop_record()
            # itself before spawning it), so without this, Stop/Cancel
            # would still show enabled -- and be clickable again,
            # re-entering this same code path a second time -- for the
            # entire multi-second window that background thread is
            # doing its own Recorder.stop() (or Recorder.stop()-
            # discarding, for Cancel) work. See _record_finishing's own
            # docstring in __init__ for the fuller "why this flag
            # exists at all" story.
            "stopBtnEnabled": (self._recording or self._counting_down) and not self._record_finishing,
            "cancelBtnEnabled": (self._recording or self._counting_down) and not self._record_finishing,
            # Only meaningful (and only enabled) while a recording is
            # genuinely in progress -- pausing a countdown, or pausing
            # while Stop/Cancel is already finishing up, isn't a
            # sensible action, so this deliberately does NOT reuse the
            # broader (self._recording or self._counting_down) check
            # stopBtnEnabled/cancelBtnEnabled above use. Also disabled
            # for the whole duration of an active Screen IR session --
            # confirmed as a real, needed guard, not just extra
            # caution: Screen IR already owns the pause/resume state
            # for that entire window (see _hotkey_screen_ir_toggle's
            # own pause() call), so a person clicking this at the same
            # time would be fighting Screen IR's own pause bookkeeping,
            # not doing anything meaningful. The frontend hiding/
            # disabling the button is only half of this -- see
            # pause_resume_record's own matching, server-side check,
            # since disabling a button in the DOM is not something a
            # backend can actually trust ITS OWN correctness to.
            "pauseResumeBtnEnabled": self._recording and not self._record_finishing and not self._screen_ir_active,
            "recordPaused": self._recorder.is_paused if self._recorder is not None else False,
            "createTaskBtnEnabled": not locked,
            "createTaskError": self._create_task_error,
            "createTaskToast": self._create_task_toast,
            "createTaskActive": self._create_task_active,
            "cancelToast": self._record_cancel_toast,
            "screenRecordWarning": self._screen_record_warning,
            "ffmpegAvailable": self._ffmpeg_path is not None,
            "ffmpegDownloadSupported": _ffmpeg_installer.is_supported_platform(),
            "ffmpegDownloadActive": self._ffmpeg_download_active,
            "ffmpegDownloadPercent": self._ffmpeg_download_percent,
            "ffmpegDownloadStage": self._ffmpeg_download_stage,
            "ffmpegDownloadError": self._ffmpeg_download_error,
            "ffmpegDownloadToast": self._ffmpeg_download_toast,
            "ocrTesseractAvailable": _ocr.find_tesseract() is not None,
            # Fully-formed, platform-specific instructions -- shown
            # alongside (not instead of) the download button below on
            # Windows; still the ONLY thing shown on Linux/macOS,
            # where there is no portable download to offer at all (see
            # tesseract_installer.py's own module docstring for the
            # fuller "why" -- a real package-manager operation is the
            # only genuine install path there).
            "ocrTesseractMissingMessage": _tesseract_missing_message(),
            # "Download Tesseract" -- same ffmpeg-style self-managed
            # download button, see tesseract_installer.py's own module
            # docstring for why this is Windows-only and can fail
            # (a previously-hit HTTP 403 on the installer URL is a
            # real, known risk, not hypothetical) -- surfaced through
            # tesseractDownloadError exactly like ffmpeg's own.
            "tesseractDownloadSupported": _tesseract_installer.is_supported_platform(),
            "tesseractDownloadActive": self._tesseract_download_active,
            "tesseractDownloadPercent": self._tesseract_download_percent,
            "tesseractDownloadStage": self._tesseract_download_stage,
            "tesseractDownloadError": self._tesseract_download_error,
            "tesseractDownloadToast": self._tesseract_download_toast,
            "screenRecordFieldsLocked": locked,
            "screenRecordEnabled": self._pending_screen_record,
            "audioMode": self._pending_audio_mode,
            "micDeviceIndex": self._pending_mic_device_index,
            "microphones": self._list_microphones_state(),
            "framerateMin": _screen_recorder.MIN_FRAMERATE,
            "framerateMax": _screen_recorder.MAX_FRAMERATE,
            "framerate": self._pending_framerate,
            "qualityLabels": [p.label for p in _screen_recorder.QUALITY_PRESETS],
            "qualityIndex": self._pending_quality_index,
            "screenIREnabled": self._pending_screen_ir_enabled,
            "screenIRConfidence": self._pending_screen_ir_confidence,
            "screenIRTimeoutMs": self._pending_screen_ir_timeout_ms,
            "screenIRPollMs": self._pending_screen_ir_poll_ms,
            "screenIRActive": self._screen_ir_active,
            "ocrEnabled": self._pending_ocr_enabled,
            "ocrConfidence": self._pending_ocr_confidence,
            "ocrTimeoutMs": self._pending_ocr_timeout_ms,
            "ocrPollMs": self._pending_ocr_poll_ms,
            # Same underlying flag as screenIRActive above -- ONE
            # shared freeze-and-select window serves both features
            # (see overlay.py's own open_screen_ir_window, its mode
            # parameter), so "is that window open right now" is a
            # single fact regardless of which of the two hotkeys
            # opened it. Exposed under both keys anyway so the
            # frontend's own OCR-specific UI doesn't need to know
            # that detail -- it just reads its own name for "is
            # anything using the shared window right now".
            "ocrActive": self._screen_ir_active,
            # Purely for the frontend's own "does a task with this name
            # already exist" pre-check (see app.js's own beginRecord/
            # createBlankTask) -- the same taskList shape every other
            # section already exposes from this same cache, just newly
            # needed here now that Record itself has a reason to look
            # at it.
            "taskList": self._recorded_tasks_cache,
        }

    def _list_microphones_state(self) -> list:
        return self._microphones_cache

    def refresh_microphones(self):
        """Called from the frontend when the Record screen is shown, so
        the device list reflects whatever's actually plugged in right
        now without querying PortAudio on every single state push (see
        the comment on _microphones_cache in __init__)."""
        try:
            self._microphones_cache = _screen_recorder.list_microphones()
        except Exception:
            self._microphones_cache = []
        # If the previously-selected mic disappeared (unplugged), fall
        # back to the system default again rather than silently keeping
        # a now-invalid index around.
        if self._pending_mic_device_index not in {d["index"] for d in self._microphones_cache}:
            self._pending_mic_device_index = next(
                (d["index"] for d in self._microphones_cache if d.get("is_default")),
                (self._microphones_cache[0]["index"] if self._microphones_cache else None),
            )
        self._push_record_state()
        return {"ok": True}

    def _push_record_state(self):
        self._push("renderRecordState", self._record_state_dict())

    def download_ffmpeg(self):
        """Starts the "Download ffmpeg" flow (see the Record screen's
        own "ffmpeg wasn't found" state) in a background thread --
        returns immediately rather than blocking this request for
        however long the real download (100-170MB) takes. Progress is
        pushed via _push_record_state() as it goes, the same way a
        running recording's own countdown is -- which reaches the
        desktop window immediately, but not a remote/web session (see
        this file's own module docstring on why); get_ffmpeg_download_
        status() below is the same information available on demand,
        for app.js's pollFfmpegDownloadStatus to poll from a remote
        session instead."""
        if self._ffmpeg_download_active:
            return {"ok": False}
        if not _ffmpeg_installer.is_supported_platform():
            self._ffmpeg_download_error = (
                f"Automatic download isn't available for {platform.system()}. "
                + ("Install ffmpeg with Homebrew (`brew install ffmpeg`) and make "
                   "sure it's on your PATH." if platform.system() == "Darwin" else
                   "Install ffmpeg yourself and make sure it's on your PATH."))
            self._push_record_state()
            return {"ok": False}

        self._ffmpeg_download_active = True
        self._ffmpeg_download_percent = 0
        self._ffmpeg_download_stage = "downloading"
        self._ffmpeg_download_error = ""
        self._push_record_state()

        def progress_cb(percent: int, stage: str):
            self._ffmpeg_download_percent = percent
            self._ffmpeg_download_stage = stage
            self._push_record_state()

        def worker():
            ok, result = _ffmpeg_installer.download_and_install_ffmpeg(
                progress_callback=progress_cb)
            self._ffmpeg_download_active = False
            if ok:
                self._ffmpeg_path = result
                self._ffmpeg_download_toast = "ffmpeg downloaded and ready to use."
                self._clear_toast_soon("_ffmpeg_download_toast")
            else:
                self._ffmpeg_download_error = result
            self._push_record_state()

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    def get_ffmpeg_download_status(self):
        """A plain, read-only snapshot of the same download-progress
        fields recordState already carries -- see download_ffmpeg's
        own docstring for why this exists as its own pollable method
        rather than relying solely on the push those fields also get."""
        return {
            "active": self._ffmpeg_download_active,
            "percent": self._ffmpeg_download_percent,
            "stage": self._ffmpeg_download_stage,
            "error": self._ffmpeg_download_error,
            "available": self._ffmpeg_path is not None,
        }

    def download_tesseract(self):
        """Starts the "Download Tesseract" flow -- same shape as
        download_ffmpeg above (background thread, progress pushed via
        _push_record_state, get_tesseract_download_status below for a
        remote/web session to poll), see tesseract_installer.py's own
        module docstring for why this is Windows-only and can fail on
        a download it doesn't control."""
        if self._tesseract_download_active:
            return {"ok": False}
        if not _tesseract_installer.is_supported_platform():
            self._tesseract_download_error = (
                f"Automatic download isn't available for {platform.system()}. "
                "Install tesseract with your system package manager instead -- e.g. "
                "`sudo apt install tesseract-ocr` on Debian/Ubuntu, or `brew install "
                "tesseract` on macOS -- and make sure it's on your PATH.")
            self._log.log_instant("", "Download Tesseract", self._tesseract_download_error,
                                   "record", status="failed")
            self._push_record_state()
            self._push_log_state()
            return {"ok": False}

        self._tesseract_download_active = True
        self._tesseract_download_percent = 0
        self._tesseract_download_stage = "downloading"
        self._tesseract_download_error = ""
        self._push_record_state()

        def progress_cb(percent: int, stage: str):
            self._tesseract_download_percent = percent
            self._tesseract_download_stage = stage
            self._push_record_state()

        log_id = self._log.start("", "Download Tesseract", "Download started.", "record")

        def worker():
            ok, result = _tesseract_installer.download_and_install_tesseract(
                progress_callback=progress_cb)
            self._tesseract_download_active = False
            if ok:
                self._tesseract_path = result
                self._tesseract_download_toast = "Tesseract downloaded and ready to use."
                self._clear_toast_soon("_tesseract_download_toast")
                self._log.finish(log_id, "completed", "Tesseract downloaded and ready to use.")
            else:
                self._tesseract_download_error = result
                self._log.finish(log_id, "failed", f"Could not download tesseract: {result}")
            self._push_record_state()
            self._push_log_state()

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    def get_tesseract_download_status(self):
        """A plain, read-only snapshot of the same download-progress
        fields recordState already carries -- see download_tesseract's
        own docstring, and get_ffmpeg_download_status just above,
        which this mirrors exactly."""
        return {
            "active": self._tesseract_download_active,
            "percent": self._tesseract_download_percent,
            "stage": self._tesseract_download_stage,
            "error": self._tesseract_download_error,
            "available": self._tesseract_path is not None,
        }

    def set_screen_record_options(self, enabled: bool = False, audio_mode: str = "internal",
                                   mic_device_index=None, framerate: int = None,
                                   quality_index: int = None):
        """Called by the frontend whenever any of the new screen-record
        controls change, so the Python side always has the current
        choice ready by the time Record is actually pressed (mirrors
        how record_mouse_movements etc. are instead passed directly as
        begin_record() arguments -- these couldn't be, since some of
        them, like the mic list, need a round trip to Python to
        populate in the first place, so keeping all of this group's
        state pushed incrementally is simpler than a mixed approach)."""
        if self._recording or self._counting_down:
            return {"ok": False}
        self._pending_screen_record = bool(enabled)
        if audio_mode in ("internal", "microphone", "both", "none"):
            self._pending_audio_mode = audio_mode
        if mic_device_index is not None:
            try:
                self._pending_mic_device_index = int(mic_device_index)
            except (TypeError, ValueError):
                pass
        if framerate is not None:
            try:
                fr = int(framerate)
                self._pending_framerate = max(_screen_recorder.MIN_FRAMERATE,
                                               min(_screen_recorder.MAX_FRAMERATE, fr))
            except (TypeError, ValueError):
                pass
        if quality_index is not None:
            try:
                self._pending_quality_index = max(
                    0, min(len(_screen_recorder.QUALITY_PRESETS) - 1, int(quality_index)))
            except (TypeError, ValueError):
                pass
        return {"ok": True}

    def set_screen_ir_options(self, enabled: bool = False, confidence=None,
                               timeout_ms=None, poll_interval_ms=None):
        """Same incremental-push shape as set_screen_record_options
        above, for the "Image on screen recognition" checkbox's own
        sub-options -- see that method's docstring for why. These three
        numbers apply globally to every Screen IR step recorded in the
        NEXT recording session (copied onto each ImageRecognitionEvent
        at the moment it's captured -- see _save_screen_ir_step), not
        retroactively to steps already saved in a previous one."""
        if self._recording or self._counting_down:
            return {"ok": False}
        self._pending_screen_ir_enabled = bool(enabled)
        if confidence is not None:
            try:
                self._pending_screen_ir_confidence = max(0.1, min(1.0, float(confidence)))
            except (TypeError, ValueError):
                pass
        if timeout_ms is not None:
            try:
                self._pending_screen_ir_timeout_ms = max(100, int(timeout_ms))
            except (TypeError, ValueError):
                pass
        if poll_interval_ms is not None:
            try:
                self._pending_screen_ir_poll_ms = max(20, int(poll_interval_ms))
            except (TypeError, ValueError):
                pass
        return {"ok": True}

    def set_ocr_options(self, enabled: bool = False, confidence=None,
                         timeout_ms=None, poll_interval_ms=None):
        """Same incremental-push shape as set_screen_ir_options just
        above, for the "OCR text on screen recognition" checkbox's own
        sub-options -- see that method's docstring for the fuller
        reasoning, which applies identically here. confidence's own
        valid range (0.1-1.0) happens to be the same numeric bounds as
        Screen IR's own, but is a different SCALE/meaning underneath
        (a fuzzy text-similarity ratio, not an image-correlation
        score) -- see OcrTextEvent's own confidence field docstring in
        events.py."""
        if self._recording or self._counting_down:
            return {"ok": False}
        self._pending_ocr_enabled = bool(enabled)
        if confidence is not None:
            try:
                self._pending_ocr_confidence = max(0.1, min(1.0, float(confidence)))
            except (TypeError, ValueError):
                pass
        if timeout_ms is not None:
            try:
                self._pending_ocr_timeout_ms = max(100, int(timeout_ms))
            except (TypeError, ValueError):
                pass
        if poll_interval_ms is not None:
            try:
                self._pending_ocr_poll_ms = max(20, int(poll_interval_ms))
            except (TypeError, ValueError):
                pass
        return {"ok": True}

    def begin_record(self, name: str, delay_before_str: str, delay_after_str: str,
                      record_mouse_movements: bool = True, record_click_delays: bool = True,
                      record_keyboard_delays: bool = True,
                      include_delay_before: bool = True, include_delay_after: bool = True,
                      priority: str = _DEFAULT_PRIORITY, allow_interrupt: bool = False,
                      record_mouse_events: bool = True, record_keyboard_events: bool = True,
                      record_other_delays: bool = True):
        if self._recording or self._counting_down:
            return {"ok": False}
        if self._any_play_active():
            # Recording captures whatever real input exists; Play/
            # Queue/Preview inject synthetic mouse/keyboard input to
            # replay a task. Starting a recording while any of those
            # is running would capture that synthetic input as if it
            # were something the user actually did, corrupting the new
            # recording with a tangled mix of real and replayed
            # actions -- the same class of conflict
            # _any_automation_active() already exists to prevent in
            # the other direction (see that method's own docstring for
            # the Schedule-worker case this mirrors).
            self._record_error = "Can't start recording while a task is playing or previewing."
            self._push_record_state()
            return {"ok": False}
        name = (name or "").strip()
        if not name:
            self._record_error = "Name of task can't be empty."
            self._push_record_state()
            return {"ok": False}
        if priority not in _PRIORITY_LEVELS:
            # Required field -- a real, valid selection, not silently
            # defaulted, since the whole point of priority-based
            # scheduling ordering is that it's a deliberate choice, not
            # something that happens to be whatever the select
            # element's own first option was.
            self._record_error = "Select a task priority."
            self._push_record_state()
            return {"ok": False}
        try:
            delay_before = _parse_delay(delay_before_str, "Delay before recording")
            delay_after = _parse_delay(delay_after_str, "Delay after recording")
        except ValueError as e:
            self._record_error = str(e)
            self._push_record_state()
            return {"ok": False}

        self._record_error = ""
        self._pending_name = name
        self._pending_priority = priority
        self._pending_allow_interrupt = bool(allow_interrupt)
        self._pending_delay_before = delay_before
        self._pending_delay_after = delay_after
        self._pending_record_mouse_movements = bool(record_mouse_movements)
        self._pending_record_click_delays = bool(record_click_delays)
        self._pending_record_keyboard_delays = bool(record_keyboard_delays)
        self._pending_record_other_delays = bool(record_other_delays)
        # Master on/off switches for each whole input category -- see
        # Recorder's own capture_mouse_events/capture_keyboard_events
        # docstring for the full "why" (in short: this is what lets a
        # task consist purely of Image Recognition/hotkey-triggered
        # steps, with zero raw mouse/keyboard events recorded alongside
        # them). Deliberately NOT used to override the three flags just
        # above when False -- the frontend already disables those
        # checkboxes' own inputs the instant their master is unchecked
        # (see index.html/app.js), and Recorder's own gating in
        # _on_click/_on_scroll/_on_move/_on_key_press/_on_key_release
        # suppresses every mouse/keyboard event outright before any of
        # those three sub-options would even matter -- so there's
        # nothing for a stale/inconsistent sub-option value to corrupt
        # here even if it somehow arrived that way.
        self._pending_record_mouse_events = bool(record_mouse_events)
        self._pending_record_keyboard_events = bool(record_keyboard_events)
        self._pending_include_delay_before = bool(include_delay_before)
        self._pending_include_delay_after = bool(include_delay_after)

        # Every recorded task gets its own folder (task.json, plus
        # recording.mp4 if screen recording is on) instead of a bare
        # .json file directly under Recorded Tasks -- created up front,
        # not just at Stop, so ffmpeg/audio capture can write straight
        # into their final home instead of a separate temp location
        # that then has to be moved.
        #
        # Exactly one task folder per (sanitized) name -- see
        # sanitize_task_folder_name -- so recording a second task under
        # a name that's already used is meant to replace the first,
        # not sit alongside it. When screen recording is on, ffmpeg
        # starts writing into this folder immediately below (before the
        # countdown even begins), so any stale same-named folder has to
        # be cleared out right here, up front, rather than waiting for
        # Stop -- Cancel during the countdown/recording still means
        # nothing new gets saved, but in this one case (screen
        # recording enabled) it also means the old task's folder is
        # already gone, an accepted tradeoff for not fighting an
        # actively-writing ffmpeg process later. When screen recording
        # is off, the equivalent cleanup instead happens in
        # _actually_start_recording -- only once the countdown has
        # actually finished without being cancelled -- so a cancelled
        # countdown leaves the previous same-named task fully intact.
        self._pending_task_dir = ensure_recordings_dir() / _sanitize_task_folder_name(name)
        self._screen_record_warning = ""
        self._screen_recorder = None
        if self._pending_screen_record:
            # Blocked, not silently skipped (per this feature's own
            # design decision) -- proceeding without ffmpeg would just
            # mean Stop discovers the failure after the whole
            # countdown+recording already happened.
            if self._ffmpeg_path is None:
                self._record_error = (
                    "Screen record for debugging is checked, but ffmpeg wasn't found on "
                    "PATH. Install ffmpeg (and make sure it's on PATH), or uncheck "
                    "'Screen record for debugging' to record without it.")
                self._push_record_state()
                return {"ok": False}
            try:
                if self._pending_task_dir.exists():
                    shutil.rmtree(self._pending_task_dir, ignore_errors=True)
                self._pending_task_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                self._record_error = f"Could not create the task folder: {e}"
                self._push_record_state()
                return {"ok": False}
            self._screen_recorder = _screen_recorder.ScreenRecorder(
                video_tmp_path=self._pending_task_dir / "_recording_tmp.mp4",
                audio_tmp_path=self._pending_task_dir / "_audio_tmp.wav",
                final_path=self._pending_task_dir / "recording.mp4",
                framerate=self._pending_framerate,
                crf=_screen_recorder.crf_for_quality_index(self._pending_quality_index),
                audio_mode=self._pending_audio_mode,
                mic_device_index=self._pending_mic_device_index,
            )
            ok, message = self._screen_recorder.start()
            if not ok:
                self._record_error = f"Could not start screen recording: {message}"
                self._screen_recorder = None
                shutil.rmtree(self._pending_task_dir, ignore_errors=True)
                self._push_record_state()
                return {"ok": False}
            if message:  # started, but degraded (e.g. no audio device found)
                self._screen_record_warning = message

        self._counting_down = True
        # The countdown is captured by the screen recording too (it
        # starts here, not in _actually_start_recording) -- per this
        # feature's own spec, watching the countdown back is useful
        # context ("was I actually on the right window when it began?").
        self._record_status = "Recording will begin... switch to the window you want to record."
        self._record_log_id = self._log.start(
            name, "Record", f"Delay before: {delay_before:g}s, delay after: {delay_after:g}s.",
            "record")
        self._push_record_state()
        self._push_log_state()

        self._record_cancel = threading.Event()
        threading.Thread(target=self._record_countdown_worker,
                          args=(int(math.ceil(delay_before)), self._record_cancel),
                          daemon=True).start()
        return {"ok": True}

    def _restore_task_dir_backup(self):
        """Undoes _backup_existing_dir's own rename -- the old,
        pre-re-record task folder moves back to its real name, fully
        intact, as if the re-record attempt never touched it. Called
        whenever the new recording ends up NOT being saved (Cancel, or
        Stop's own task.save() failing) -- see _discard_task_dir_backup
        for the opposite outcome. A no-op if there's no backup to
        restore (a brand new task, never re-recording anything)."""
        if self._pending_task_dir_backup is None:
            return
        try:
            if self._pending_task_dir is not None and not self._pending_task_dir.exists():
                self._pending_task_dir_backup.rename(self._pending_task_dir)
        except OSError:
            pass
        self._pending_task_dir_backup = None

    def _discard_task_dir_backup(self):
        """The opposite of _restore_task_dir_backup -- called once the
        NEW recording has actually, successfully replaced the old one
        (Stop, with task.save() having genuinely succeeded), so the
        old version sitting renamed-aside is no longer needed and can
        be permanently deleted. A no-op if there's no backup (a brand
        new task)."""
        if self._pending_task_dir_backup is None:
            return
        shutil.rmtree(self._pending_task_dir_backup, ignore_errors=True)
        self._pending_task_dir_backup = None

    def _abort_screen_recording(self):
        """Stops and discards any in-progress screen recording (and its
        temp files/task folder) without producing anything -- shared by
        both cancel paths (during the countdown, and during active
        recording), since either one means the whole task is being
        thrown away, video included. Also restores a re-record's own
        backed-up previous version, if there is one (see
        _restore_task_dir_backup) -- Cancel must never be the reason a
        previously-saved, same-named task disappears with nothing new
        to show for it."""
        if self._screen_recorder is not None:
            try:
                self._screen_recorder.stop()
            except Exception:
                pass
            self._screen_recorder = None
        if self._pending_task_dir is not None:
            shutil.rmtree(self._pending_task_dir, ignore_errors=True)
            self._restore_task_dir_backup()
            self._pending_task_dir = None

    def _record_countdown_worker(self, remaining: int, cancel: threading.Event):
        self._countdown_overlay.show()
        while remaining > 0:
            if cancel.is_set():
                self._counting_down = False
                self._record_countdown_value = ""
                # Not "Cancelled." here -- that would duplicate
                # cancel_record()'s own _record_cancel_toast (the
                # boxed confirmation the person actually sees), which
                # sets this same _record_status back to "" itself.
                # Leaving a plain-text copy of the same message here
                # risked both showing at once, racing with whichever
                # push (this background thread's or cancel_record()'s
                # own) happened to land last.
                self._record_status = ""
                self._countdown_overlay.hide()
                self._push_record_state()
                return
            self._record_countdown_value = str(remaining)
            self._countdown_overlay.update(
                "Delay before recording:",
                f"{remaining} second{'s' if remaining != 1 else ''}",
                section="record")
            self._push_record_state()
            self._play_sound_async(_sound.play_tick_sound)
            end = time.monotonic() + 1.0
            while time.monotonic() < end:
                if cancel.is_set():
                    self._counting_down = False
                    self._record_countdown_value = ""
                    self._record_status = ""  # see the outer loop's identical check just above
                    self._countdown_overlay.hide()
                    self._push_record_state()
                    return
                time.sleep(min(0.05, max(0.0, end - time.monotonic())))
            remaining -= 1
        self._counting_down = False
        self._record_countdown_value = ""
        self._countdown_overlay.hide()
        self._actually_start_recording()

    def _actually_start_recording(self):
        # Only reached once the countdown has finished without being
        # cancelled -- the right moment to actually commit to
        # overwriting a previous same-named task's folder (see the
        # long comment in begin_record). Skipped when screen recording
        # is on: that path already cleared/created the folder up front
        # in begin_record, since ffmpeg needs it to exist before this
        # point.
        #
        # Renamed aside instead of deleted outright -- confirmed as a
        # real, not just theoretical, data-loss gap: this only runs
        # once the countdown finishes, but Cancel remains available
        # for the whole ACTIVE recording that follows too, and
        # cancelling there never saves anything new -- meaning the old
        # task, already wiped right here to make room, was gone for
        # good with nothing to replace it. See _abort_screen_recording
        # (restores this backup on Cancel) and _finish_stop_record
        # (discards it once the new recording is actually, successfully
        # saved) for the other two ends of this.
        if (self._pending_task_dir is not None and self._screen_recorder is None
                and self._pending_task_dir.exists()):
            self._pending_task_dir_backup = _backup_existing_dir(self._pending_task_dir)
        # Captured right here, at the moment real capture actually
        # starts (not earlier, at begin_record's own initial click --
        # the person may still be switching windows/setting up during
        # the countdown) -- see Task's own recorded_desktop_size
        # docstring for what this is used for (the resolution-mismatch
        # warning shown when importing a task exported from a
        # different machine). None (skipped entirely, not a fake
        # placeholder) if the query itself fails for any reason -- see
        # _get_screen_size's own docstring; this is purely
        # informational metadata, never something a real recording
        # should be blocked over.
        try:
            size = _get_screen_size()
            self._pending_recorded_desktop_size = list(size) if size is not None else None
        except Exception:
            self._pending_recorded_desktop_size = None
        self._recorder = Recorder(
            capture_mouse_moves=self._pending_record_mouse_movements,
            capture_mouse_events=self._pending_record_mouse_events,
            capture_keyboard_events=self._pending_record_keyboard_events,
        )
        self._recorder.start()
        self._screen_ir_step_counter = 1
        self._recording = True
        self._play_sound_async(_sound.play_start_sound)
        self._record_status = ""
        self._push_record_state()
        threading.Thread(target=self._poll_recording_status_worker, daemon=True).start()

    def _poll_recording_status_worker(self):
        while self._recording and self._recorder is not None and not self._record_finishing:
            # While paused, pause_resume_record()'s own "Paused." status
            # is left alone -- this loop still keeps running (so it's
            # immediately ready to resume updating the instant the
            # recording is un-paused, no restart needed), it just skips
            # overwriting that message with a live event count that
            # isn't changing anyway (event capture itself is frozen --
            # see Recorder.pause()) while paused.
            if not self._recorder.is_paused:
                n = self._recorder.live_event_count()
                self._record_status = (
                    f"Recording... {n} event(s) captured. "
                    f"Press Stop ({_hotkeys.format_hotkey_for_display(_hotkeys.get_hotkey('record_toggle'))}) when done.")
                self._push_record_state()
            time.sleep(_RECORD_POLL_S)

    def stop_record(self):
        if self._counting_down and self._record_cancel is not None:
            self._record_cancel.set()
            if self._record_log_id is not None:
                self._log.finish(self._record_log_id, "cancelled", "Cancelled during countdown.")
                self._push_log_state()
            return {"ok": True}

        if not self._recording or self._recorder is None or self._record_finishing:
            return {"ok": False}

        # Everything from here on used to run synchronously on this
        # same call -- including Recorder.stop()'s own bounded (but
        # multi-second, occasionally longer) listener joins -- see
        # _record_finishing's own docstring in __init__ for why that
        # was a real, confirmed bug, not just a theoretical one. Set
        # BEFORE spawning the worker (not inside it) so the very next
        # _push_record_state() -- including the one called from this
        # same method, right below -- already reflects "finishing", not
        # a stale "still recording" a moment before the thread's own
        # first line runs.
        self._record_finishing = True
        self._record_status = "Stopping... this can take a few seconds."
        self._push_record_state()
        threading.Thread(target=self._finish_stop_record, daemon=True).start()
        return {"ok": True, "pending": True}

    def _finish_stop_record(self):
        """The actual Stop work -- see stop_record's own docstring on
        this split. Runs entirely on its own background thread; every
        exit path below ends with self._record_finishing = False and a
        final _push_record_state(), the same way stop_record's old
        synchronous body always eventually returned one way or another,
        just no longer blocking the API-bridge thread (and everything
        waiting behind it) to get there."""
        try:
            self._cancel_active_screen_ir()
            events = self._recorder.stop()
            self._recording = False
            self._play_sound_async(_sound.play_stop_sound)
            # See Recorder.stop()'s own comment on this flag -- surfaced
            # here as an actual visible note (appended to whichever
            # message ends up shown below) instead of only the stderr
            # print that flag's own setter already does, which is
            # invisible in a packaged GUI app with no attached console.
            stuck_note = (
                " (Note: input handling didn't fully release -- if clicks/keys "
                "behave oddly elsewhere, restarting memory_asst will clear it.)"
                if self._recorder.last_stop_had_stuck_listener else "")

            if not events:
                # On Wayland this outcome was guaranteed before the
                # countdown even started, so asking whether the person
                # interacted with anything blames them for something
                # that could not have worked. See display_server.py.
                if _display_server.is_wayland():
                    self._record_error = _display_server.wayland_message("record")
                else:
                    self._record_error = (
                        "No events were captured (did you interact with anything "
                        "while recording?). Nothing was saved." + stuck_note)
                self._record_status = ""
                self._abort_screen_recording()  # nothing to debug-record either
                if self._record_log_id is not None:
                    self._log.finish(self._record_log_id, "cancelled", "No events captured; nothing saved.")
                    self._push_log_state()
                return

            normalize_event_timings(
                events,
                keep_click_delays=self._pending_record_click_delays,
                keep_keyboard_delays=self._pending_record_keyboard_delays,
                keep_other_delays=self._pending_record_other_delays,
            )
            task = Task(events, name=self._pending_name,
                        record_delay=self._pending_delay_before,
                        post_play_delay=self._pending_delay_after,
                        include_delay_before=self._pending_include_delay_before,
                        include_delay_after=self._pending_include_delay_after,
                        priority=self._pending_priority,
                        allow_interrupt=self._pending_allow_interrupt,
                        recorded_desktop_size=self._pending_recorded_desktop_size)
            task.generate_description()
            task_dir = self._pending_task_dir or ensure_recordings_dir() / _sanitize_task_folder_name(
                self._pending_name)
            # Whether this is replacing a previous same-named task --
            # can no longer just check whether task_dir/task.json
            # currently exists (see _actually_start_recording's own
            # backup-rename fix: a re-record's old folder is renamed
            # aside up front now, not deleted outright, specifically so
            # Cancel can restore it -- meaning by the time this runs,
            # the old task.json genuinely isn't at task_dir anymore
            # even though this WAS a re-record). A pending backup is
            # the correct, up-to-date signal for that instead.
            was_overwrite = self._pending_task_dir_backup is not None
            task_dir.mkdir(parents=True, exist_ok=True)
            out_path = task_dir / "task.json"
            try:
                task.save(out_path)
            except OSError as e:
                # Confirmed real gap: this call had no error handling at
                # all, unlike save_edit_task/save_queue's own identical
                # try/except around their own task.save() calls -- a
                # full disk, a permissions problem, or any other OSError
                # here would previously propagate as an unhandled
                # exception straight out of stop_record() itself, right
                # after self._recording was already set to False above
                # (see that assignment a few lines up in this same
                # method), for what's arguably the single most consequential
                # save in the whole app: the ENTIRE just-captured recording,
                # otherwise gone with no clear error and no data preserved.
                self._record_error = f"Could not save the recording: {e}" + stuck_note
                self._record_status = ""
                self._abort_screen_recording()
                if self._record_log_id is not None:
                    self._log.finish(self._record_log_id, "cancelled",
                                      f"Recording captured but could not be saved: {e}")
                    self._push_log_state()
                return

            video_note = ""
            if self._screen_recorder is not None:
                ok, message = self._screen_recorder.stop()
                self._screen_recorder = None
                if ok:
                    if message:  # e.g. finished, but no audio was captured
                        video_note = f" ({message})"
                else:
                    video_note = f" (screen recording failed: {message})"
            self._pending_task_dir = None
            # The new recording is genuinely, successfully saved as of
            # task.save() above -- the old version (if this was a
            # re-record) is no longer needed. See _actually_start_
            # recording's own backup-rename fix for the fuller story.
            self._discard_task_dir_backup()

            self._record_error = ""
            self._record_status = ""
            # A one-shot success confirmation, not the general-purpose
            # statusText field above -- statusText is for ongoing/
            # transient states ("Recording will begin...", a countdown)
            # that keep changing while something is happening; this is a
            # single terminal result once it's over, so it gets the same
            # boxed toast treatment as every other action's success
            # message (see cancelToast just above for the same pattern on
            # Cancel), rather than sitting in the plain, unboxed status
            # line where it used to live.
            #
            # Distinct wording for the overwrite case (was_overwrite,
            # detected above before mkdir) -- confirmed real request: a
            # person who just confirmed "yes, replace the existing task"
            # via the frontend's own pre-record confirm dialog deserves an
            # explicit "that replacement actually happened" message, not
            # the same generic "Saved" toast a brand-new task gets.
            self._record_save_toast = (
                f"Task '{task_dir.name}' was overwritten successfully.{video_note}" if was_overwrite
                else f"Saved: {task_dir.name}{video_note}"
            ) + stuck_note
            self._show_floating_toast(self._record_save_toast, kind="success")
            # Same reasoning as save_queue's own refresh: without this, a
            # freshly recorded task doesn't show up in Play/Describe/Edit
            # Task's picker lists until the user leaves Record and comes
            # back to one of those screens, which reads as "the app didn't
            # notice I just recorded something."
            self._recorded_tasks_cache = _discover_recorded_tasks()
            # Recording again under a name that already had a task folder
            # always replaces that task in place (see begin_record's own
            # comment on why -- exactly one folder per sanitized name). If
            # Play/Describe/Edit Task happen to have *that exact task*
            # loaded from *before* this re-record, it would otherwise keep
            # showing the old step list/description -- quietly out of sync
            # with what's now actually on disk (and what would actually
            # play), until the user happened to unload and reselect it
            # themselves. Transparently reloading it here instead (rather
            # than just unloading it) means whatever screen they're on
            # keeps working with the task they're actually looking at,
            # already up to date, without an extra manual step. See each
            # _reload_*_if_path_matches's own docstring for why this is
            # safe to do unconditionally.
            #
            # Their inline "Reloaded: ..." toasts (set as a side effect of
            # each call above) only render into a section that's currently
            # visible -- exactly the section(s) this reload just touched,
            # which the user is very possibly NOT looking at right now
            # (they're on Record, watching this Stop button). A single
            # combined floating toast, naming only whichever of the three
            # sections were genuinely affected, is what actually surfaces
            # this to someone who stayed on Record the whole time.
            reloaded_sections = []
            if self._reload_play_task_if_path_matches(out_path):
                reloaded_sections.append("Play")
            if self._reload_describe_task_if_path_matches(out_path):
                reloaded_sections.append("Describe")
            if self._reload_edit_task_if_path_matches(out_path):
                reloaded_sections.append("Edit Task")
            if reloaded_sections:
                self._show_floating_toast(
                    f"Reloaded in {', '.join(reloaded_sections)} (just re-recorded).",
                    kind="info")
            self._push_play_state()
            self._push_describe_state()
            self._push_edit_state()
            self._push_schedule_state()
            if self._record_log_id is not None:
                self._log.finish(self._record_log_id, "completed",
                                  f"Saved: {task_dir.name} ({len(events)} event(s)){video_note}.")
                self._push_log_state()
        finally:
            # Defensive, not redundant with the self._recording = False
            # assignment a few lines up in the try block above --
            # confirmed as a real, not just theoretical, gap: if
            # _cancel_active_screen_ir() or self._recorder.stop() ITSELF
            # raised (both run BEFORE that assignment), the exception
            # would propagate straight out of this whole method with
            # self._recording never actually reset, permanently stuck
            # True -- leaving the Stop button showing enabled forever
            # afterward even though nothing is actually recording
            # anymore, since stopBtnEnabled reads self._recording
            # directly. By the time this finally block runs at all, the
            # recording session is unconditionally over one way or
            # another (successfully saved, or however it failed) --
            # there's no path through this method where still being
            # "recording" is ever correct once it's reached.
            self._recording = False
            self._record_finishing = False
            self._push_record_state()
            self._clear_toast_soon("_record_save_toast")  # one-shot

    def pause_resume_record(self):
        """Toggles Recorder.pause()/resume() (see that class's own
        docstrings for exactly what pausing does/doesn't capture and
        how it keeps timestamps gap-free) -- usable any time a live
        recording is genuinely in progress, for any reason, not tied
        to Screen IR specifically. Screen IR's own toggle (see
        _hotkey_screen_ir_toggle) calls Recorder.pause() itself before
        opening its own window and resume() again -- no wait, never
        resume(), see that method's own comment -- this is the SAME
        underlying pause, just also reachable directly, e.g. to step
        away for a moment mid-recording without losing anything or
        ending the session.

        Refuses outright while Screen IR/OCR is genuinely still active
        and open (self._screen_ir_active) -- not just left disabled in
        the UI -- see _record_state_dict's own pauseResumeBtnEnabled
        comment for why this server-side check is the one that
        actually matters: a disabled button in the DOM is a courtesy
        for someone using the app normally, not something this
        method's own correctness can depend on (dev tools, or any
        other way of firing this call directly, can trivially bypass a
        disabled attribute).

        Waits briefly (up to _SCREEN_IR_CLOSE_GRACE_S, polling) for
        that flag to clear before giving up outright, rather than
        refusing the instant it's seen True -- confirmed as a real,
        reported bug otherwise, not a theoretical race: _screen_ir_
        active only flips back to False once _run_ocr_text_worker's
        own finally block actually runs, on ITS OWN background thread,
        after open_screen_ir_window() fully returns -- a real (if
        normally brief) gap exists between "the window is visibly gone
        on screen" and "this flag has actually caught up", and a
        person who's learned to press the resume hotkey right after
        closing that window can land squarely inside it. The old
        behavior silently dropped that entire resume request with zero
        feedback -- no sound, no error, no resume -- indistinguishable
        from having done nothing at all. A short, bounded wait here
        can't cause a false resume while the window is genuinely still
        open and in active use: that flag stays True for as long as
        the person is actually still there, far longer than this grace
        period, so the refusal still correctly happens in that case --
        this only ever changes the outcome for the brief-gap race."""
        if not self._recording or self._recorder is None or self._record_finishing:
            return {"ok": False}
        if self._screen_ir_active:
            deadline = time.monotonic() + _SCREEN_IR_CLOSE_GRACE_S
            while self._screen_ir_active and time.monotonic() < deadline:
                time.sleep(0.05)
            if self._screen_ir_active:
                return {"ok": False}
        if self._recorder.is_paused:
            self._recorder.resume()
            self._record_status = ""
            self._play_sound_async(_sound.play_resume_sound)
        else:
            self._recorder.pause()
            self._record_status = "Paused."
            self._play_sound_async(_sound.play_pause_sound)
        self._push_record_state()
        return {"ok": True, "paused": self._recorder.is_paused}

    def cancel_record(self):
        """Unlike Stop, this always discards whatever was captured (or
        abandons a still-running countdown) without saving anything,
        and is the one action that also resets the Name/delay fields
        back to blank -- Stop deliberately leaves them as-is, in case
        you want to try the same task again right away.

        The countdown-cancel path stays fully synchronous below (fast,
        no listener join involved). The recording-cancel path is
        backgrounded exactly like stop_record's own _finish_stop_record
        split -- see _record_finishing's own docstring in __init__ for
        why: Recorder.stop() is the same potentially-multi-second call
        either way, and Cancel deserves the identical "don't freeze the
        whole app to get there" fix Stop needed, not just a copy of the
        bug living on in a second place."""
        if self._counting_down and self._record_cancel is not None:
            self._record_cancel.set()
            self._abort_screen_recording()
            self._finish_cancel_record_sync()
            return {"ok": True}

        if self._recording and self._recorder is not None and not self._record_finishing:
            self._record_finishing = True
            self._record_status = "Cancelling... this can take a few seconds."
            self._push_record_state()
            threading.Thread(target=self._finish_cancel_record_recording, daemon=True).start()
            return {"ok": True, "pending": True}

        return {"ok": False}

    def _finish_cancel_record_sync(self):
        """Shared tail end for the fast (countdown) cancel path -- see
        cancel_record's own docstring. Doesn't touch
        self._record_finishing at all: that flag exists specifically
        to cover the slow, backgrounded recording-cancel path below, so
        the countdown path (already synchronous and fast) has no
        reason to set or check it."""
        try:
            if self._record_log_id is not None:
                self._log.finish(self._record_log_id, "cancelled", "Cancelled by user; nothing saved.")
                self._push_log_state()
        finally:
            # In a finally block for the same defensive reason as
            # _finish_stop_record/_finish_cancel_record_recording's own
            # identical fix -- if _log.finish/_push_log_state itself
            # raised, self._recording would otherwise be left
            # permanently stuck True, well past a countdown that was
            # just deliberately cancelled.
            self._recording = False
            self._counting_down = False
            self._record_countdown_value = ""
            self._record_error = ""
            self._record_status = ""
            self._record_cancel_toast = "Recording cancelled."
            self._push_record_state()
            self._clear_toast_soon("_record_cancel_toast")  # one-shot

    def _finish_cancel_record_recording(self):
        """The backgrounded recording-cancel path -- see cancel_record's
        own docstring for why this runs on its own thread rather than
        the API-bridge thread cancel_record() itself was called on."""
        try:
            self._cancel_active_screen_ir()
            try:
                self._recorder.stop()  # discard whatever it returns
            except Exception:
                pass
            # See _finish_stop_record's own identical note -- same
            # underlying flag, same reasoning, just appended to the
            # cancel toast instead of the save one since Cancel has no
            # save-result message to attach it to.
            stuck_note = (
                " (Note: input handling didn't fully release -- if clicks/keys "
                "behave oddly elsewhere, restarting memory_asst will clear it.)"
                if self._recorder is not None and self._recorder.last_stop_had_stuck_listener else "")
            self._abort_screen_recording()
            self._play_sound_async(_sound.play_cancel_sound)

            if self._record_log_id is not None:
                self._log.finish(self._record_log_id, "cancelled", "Cancelled by user; nothing saved.")
                self._push_log_state()

            self._recording = False
            self._record_error = ""
            self._record_cancel_toast = "Recording cancelled." + stuck_note
            self._clear_toast_soon("_record_cancel_toast")  # one-shot
        finally:
            # Defensive, not redundant with the self._recording = False
            # assignment a few lines up -- see _finish_stop_record's own
            # identical fix and comment for the full reasoning: if
            # _cancel_active_screen_ir() itself raised (runs before that
            # assignment), self._recording would otherwise be left
            # permanently stuck True.
            self._recording = False
            self._record_finishing = False
            self._record_status = ""
            self._push_record_state()

    # -- shared across Play (single) and Queue (batch) sessions -----------------

    def _any_play_active(self) -> bool:
        """True while a single Play session, a Queue run, or a Preview
        (dry-run step-through) is in progress -- all three are
        mutually exclusive, since they all read/replay the same loaded
        task and drive the same Player machinery underneath. Used to
        cross-disable each other's controls."""
        return self._playing or self._queue_playing or self._preview_active

    def _any_automation_active(self) -> bool:
        """_any_play_active() plus recording -- the single fact the
        Schedule worker (see _schedule_worker) needs before it's safe
        to start a due item: recording doesn't *inject* synthetic
        mouse/keyboard input the way playback does, but it does
        *capture* whatever real input exists, and a scheduled task
        starting mid-recording would inject exactly the kind of
        synthetic events a person recording something manually right
        now would never want mixed into their own recording."""
        return self._any_play_active() or self._recording or self._counting_down

    # -- Play section -------------------------------------------------------------

    def refresh_recorded_task_list(self):
        """Called from the frontend when Play, Describe, or Edit Task is
        shown -- re-scans RECORDINGS_DIR and pushes the refreshed list
        to all three (they all show the same tasks), since any of them
        recording a new task, or a folder being renamed/deleted on
        disk, should be reflected in whichever picker the user opens
        next, not frozen at app-launch time."""
        self._recorded_tasks_cache = _discover_recorded_tasks()
        self._push_play_state()
        self._push_describe_state()
        self._push_edit_state()
        self._push_schedule_state()
        return {"ok": True}

    def _play_state_dict(self) -> dict:
        any_active = self._any_play_active()
        base = {
            "selectBtnEnabled": not any_active,
            "taskList": self._recorded_tasks_cache,
            "selectError": self._play_select_error,
            "selectToast": self._play_select_toast,
            "unloadToast": self._play_unload_toast,
            "loaded": self._play_loaded_task is not None,
            "playing": self._playing,
            "repeatCountError": self._repeat_count_error,
            "startTimeError": self._start_time_error,
            "stopTimeError": self._stop_time_error,
            "startDayError": self._start_day_error,
            "stopDayError": self._stop_day_error,
            "queueToast": self._play_queue_toast,
            "screenRecordingActive": self._play_screen_recording_started_at is not None,
            "screenRecordingStartedAt": (
                self._play_screen_recording_started_at.isoformat()
                if self._play_screen_recording_started_at is not None else None),
            "screenRecordingDurationSeconds": self._play_screen_recording_duration,
            # -- Playback tuning (click delay / speed / focus check) --
            # always included, editable any time nothing's actively
            # playing/previewing, regardless of whether a task happens
            # to be loaded right now -- see playback_settings.py.
            "playbackSettleMs": self._playback_settle_ms,
            "playbackSpeed": self._playback_speed,
            "playbackVerifyFocus": self._playback_verify_focus,
            "playbackRestoreWindowState": self._playback_restore_window_state,
            "playbackSettingsEditable": not any_active,
            "playbackSettingsError": self._playback_settings_error,
            "playbackSettingsToast": self._playback_settings_toast,
            "playbackSettlePresetsMs": _playback_settings.SETTLE_PRESETS_MS,
            "playbackSpeedPresets": _playback_settings.SPEED_PRESETS,
            "playbackMinSettleMs": _playback_settings.MIN_SETTLE_MS,
            "playbackMaxSettleMs": _playback_settings.MAX_SETTLE_MS,
            "playbackMinSpeed": _playback_settings.MIN_SPEED,
            "playbackMaxSpeed": _playback_settings.MAX_SPEED,
        }
        if self._play_loaded_task is None:
            return base
        task = self._play_loaded_task
        base.update({
            "loadedFileName": self._play_loaded_task_path.name if self._play_loaded_task_path else "",
            "loadedPath": str(self._play_loaded_task_path) if self._play_loaded_task_path else "",
            "taskName": task.name,
            "delayBefore": f"{task.record_delay:g}",
            "delayAfter": f"{task.post_play_delay:g}",
            # Whether those two numbers actually get replayed as a
            # pre-roll/post-roll wait -- see Task.include_delay_before/
            # include_delay_after in task.py. The Play form itself has
            # no control for this (it's set once, at record time); this
            # is purely informational so the read-only delay fields
            # don't silently look like they'll be honored when they
            # won't be.
            "includeDelayBefore": task.include_delay_before,
            "includeDelayAfter": task.include_delay_after,
            "playBtnEnabled": not any_active,
            "stopBtnEnabled": self._playing,
            "pauseResumeBtnEnabled": self._playing,
            "paused": self._play_paused,
            "pauseToast": self._play_pause_toast,
            "saveToQueueBtnEnabled": not any_active,
            "countdownValue": self._play_countdown_value,
            "statusText": self._play_status or self._last_play_summary,
            "loopCurrent": self._play_loop_current,
            "loopTotal": self._play_loop_total,
            "startWaitDisplay": self._play_start_wait_display,
            "stopDeadlineDisplay": self._play_stop_deadline_display,
            "actionTexts": self._play_action_texts,
            "totalActionsForTask": self._play_total_actions_count,
            "currentActionIndex": self._play_current_action_index,
            # {step_index: "found"|"fallback"} for any ImageRecognitionEvent
            # steps actually played during the most recent run -- see
            # ReplayResult.image_recognition_outcomes' own docstring in
            # player.py, and _play_worker's own translation of it into
            # this step-index keying. Empty until a play run has
            # actually reached at least one such step.
            "imageRecognitionOutcomes": self._play_image_recognition_outcomes,
            "ocrTextOutcomes": self._play_ocr_text_outcomes,
            # -- Preview (dry-run step-through) --
            "previewBtnEnabled": not any_active,
            "previewActive": self._preview_active,
            "previewCurrentIndex": self._preview_current_index,
            "previewTotalSteps": self._preview_total_steps,
            "previewActionTexts": self._preview_action_texts,
            "previewFocusWaitText": self._preview_focus_wait_text,
            "previewFinishedToast": self._preview_finished_toast,
            "previewSelectError": self._preview_select_error,
            "focusWaitText": self._play_focus_wait_text,
        })
        return base

    def _push_play_state(self):
        self._push("renderPlayState", self._play_state_dict())

    # -- Playback tuning (click delay / speed / focus check) ---------------------

    def get_ui_setting(self, key: str, default=None):
        """Reads back one arbitrary per-user UI preference (see
        ui_settings.py) -- e.g. Screen IR's per-panel floater-collapsed
        state, keyed by panel id, so a panel someone previously
        expanded stays expanded across app restarts instead of
        resetting to collapsed every session."""
        return _ui_settings.get(key, default)

    def set_ui_setting(self, key: str, value) -> dict:
        ok = _ui_settings.set(key, value)
        return {"ok": ok}

    def save_playback_settings(self, settle_ms_str, speed_str, verify_focus: bool = False,
                                restore_window_state: bool = False):
        """Persists the Play screen's playback-tuning controls to disk
        (see playback_settings.py) and takes effect immediately for
        the next Play/Queue/Preview run -- no restart, no re-launch.
        Refused while anything is actively playing/previewing, same
        reasoning as Schedule's own fields locking mid-run: changing
        the speed or click delay out from under a session already in
        flight would be confusing at best (which value actually
        applied to the step that's running *right now*?) and at worst
        a stuck partial state if the change landed between two events
        of the same click."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._any_play_active():
            self._playback_settings_error = (
                "Can't change playback settings while a task is playing or previewing.")
            self._push_play_state()
            return {"ok": False, "error": self._playback_settings_error}

        ok, err, settings = _playback_settings.save_settings(
            settle_ms_str, speed_str, verify_focus=bool(verify_focus),
            restore_window_state=bool(restore_window_state))
        if not ok:
            self._playback_settings_error = err
            self._push_play_state()
            return {"ok": False, "error": err}

        self._playback_settings_error = ""
        self._playback_settle_ms = settings["settle_ms"]
        self._playback_speed = settings["speed"]
        self._playback_verify_focus = settings["verify_focus"]
        self._playback_restore_window_state = settings["restore_window_state"]
        self._playback_settings_toast = "Playback settings saved."
        self._show_floating_toast(self._playback_settings_toast, kind="success")
        self._push_play_state()
        self._clear_toast_soon("_playback_settings_toast")  # one-shot
        return {"ok": True}

    def reset_playback_settings(self):
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._any_play_active():
            self._playback_settings_error = (
                "Can't change playback settings while a task is playing or previewing.")
            self._push_play_state()
            return {"ok": False, "error": self._playback_settings_error}

        settings = _playback_settings.reset_settings()
        self._playback_settings_error = ""
        self._playback_settle_ms = settings["settle_ms"]
        self._playback_speed = settings["speed"]
        self._playback_verify_focus = settings["verify_focus"]
        self._playback_restore_window_state = settings["restore_window_state"]
        self._playback_settings_toast = "Playback settings reset to defaults."
        self._push_play_state()
        self._clear_toast_soon("_playback_settings_toast")  # one-shot
        return {"ok": True}

    # -- Background/tray mode + autostart -----------------------------------------

    def get_background_settings_state(self) -> dict:
        """The Settings screen's own read of both halves of this
        feature: the person's own saved preference
        (background_settings.py) and whether autostart is ACTUALLY
        registered with the OS right now (autostart.py's own
        is_enabled) -- kept as two separate fields deliberately (not
        collapsed into one "enabled" flag) so a genuine drift between
        them -- someone manually deleted the .desktop file, or a
        previous save's own autostart.enable() call failed silently
        for some reason -- is something the UI can actually show
        honestly, rather than reporting a preference that may not
        reflect what's really registered."""
        return {
            "enabled": _background_settings.load_settings()["enabled"],
            "autostartActuallyRegistered": _autostart.is_enabled(),
            "autostartAvailable": _autostart.is_available(),
        }

    def save_background_settings(self, enabled: bool):
        """Saves the person's own preference AND, in the same call,
        brings the OS-level autostart registration in line with it --
        see background_settings.py's own module docstring for why
        these two are never allowed to be set independently. If the
        preference saves correctly but the autostart step itself fails
        (permissions, an unsupported platform, or -- on Windows -- the
        registry call failing), the preference is still saved as
        given, but the response's own `autostartWarning` tells the
        frontend to surface that specific half didn't fully succeed --
        background/tray mode (hide-on-close, the tray icon itself)
        still works for the rest of THIS session regardless of whether
        autostart registration succeeded; only "survives the next
        reboot" specifically depends on that second step."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}

        ok, err, settings = _background_settings.save_settings(bool(enabled))
        if not ok:
            return {"ok": False, "error": err}

        autostart_ok = True
        if _autostart.is_available():
            autostart_ok = _autostart.enable() if settings["enabled"] else _autostart.disable()

        # Live-apply the tray icon itself for the REST OF THIS SESSION,
        # not just next launch -- confirmed real, reported bugs: toggling
        # this on used to only persist the preference (the tray icon
        # itself only ever got created once, in launch(), before
        # webview.start() -- see that function's own comment), so it
        # never actually appeared until the app was restarted; toggling
        # it off left a stale self._tray around, so _on_closing (which
        # checks self._tray, not this setting, precisely so a tray that
        # failed to start doesn't wedge closing -- see that attribute's
        # own docstring) kept treating the window close as "just hide",
        # leaving the process (and the now-supposedly-disabled tray
        # icon) running until the person found and used the tray menu's
        # own Quit -- even though they'd just told the app not to do
        # that any more.
        if settings["enabled"]:
            if self._tray is None and self._window is not None:
                tray_controller = _tray.TrayController(
                    on_open=lambda: _tray_open(self, self._window),
                    on_quit=lambda: _tray_quit(self, self._window),
                    icon_path=_resolve_icon_path(),
                )
                if tray_controller.start():
                    self._tray = tray_controller
        else:
            if self._tray is not None:
                try:
                    self._tray.stop()
                except Exception:
                    pass
                self._tray = None

        self._show_floating_toast(
            "Background mode enabled -- this app will keep running "
            "(hidden, in the tray) when you close the window."
            if settings["enabled"] else
            "Background mode disabled -- closing the window now fully quits the app.",
            kind="success" if autostart_ok else "info")
        result = {"ok": True, "enabled": settings["enabled"]}
        if not autostart_ok:
            result["autostartWarning"] = (
                "Settings saved, but the system startup registration itself "
                "didn't succeed -- background mode still works for this "
                "session, but the app won't automatically relaunch after a "
                "restart until this is resolved.")
        self._log.log_instant(
            "", "Background & Autostart",
            (f"Enabled (autostart {'registered' if autostart_ok else 'FAILED'})."
             if settings["enabled"] else "Disabled."),
            "settings", status=("completed" if autostart_ok else "failed"))
        self._push_log_state()
        return result

    def get_notification_settings(self) -> dict:
        """The Settings screen's own read of notifications.py's
        persisted settings -- desktop/webhook enable, per-event-type
        toggles, and the "about to..." lead time. See that module's
        own docstring for the full unified desktop/webhook system this
        configures."""
        return _notifications.load_settings()

    def save_notification_settings(self, desktop_enabled: bool, webhook_url: str,
                                    events_enabled: dict, lead_time_seconds) -> dict:
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        try:
            settings = _notifications.save_settings(
                desktop_enabled=bool(desktop_enabled),
                webhook_url=webhook_url or "",
                events_enabled=events_enabled or {},
                lead_time_seconds=lead_time_seconds)
        except (TypeError, ValueError) as e:
            return {"ok": False, "error": f"Could not save: {e}"}
        self._log.log_instant(
            "", "Save Notification Settings",
            f"Desktop {'on' if settings['desktopEnabled'] else 'off'}, "
            f"webhook {'set' if settings['webhookUrl'] else 'not set'}.",
            "settings")
        self._push_log_state()
        return {"ok": True, "settings": settings}

    def _notify(self, event_type: str, label: str,
                details: Optional[dict] = None, message_override: Optional[str] = None) -> None:
        """Thin wrapper around notifications.notify() -- every real
        call site in this class goes through this instead of calling
        that directly, so a failed webhook delivery (connection error,
        DNS failure, timeout -- see notifications.py's own
        _post_webhook) gets surfaced in the Activity Log, not just
        silently swallowed the way notify() itself must (a broken
        webhook must never take down whatever scheduled run triggered
        it). Deliberately does NOT log a routine successful send --
        that would be many entries per run (up to one per event type)
        for something with no actionable follow-up, out of step with
        how coarse-grained this log already is everywhere else; a
        failed delivery is the one outcome actually worth a person's
        attention, the same "surface failures, not every routine step"
        precedent _play_worker's own result.errors handling already
        set. `details`/`message_override` are passed straight through
        to notifications.notify() -- see that function's own docstring
        for why a scheduler-side "the session was locked" run wants a
        more specific message than the generic per-event-type default."""
        result = _notifications.notify(self._tray, event_type, label,
                                        details=details, message_override=message_override)
        if result.get("webhook_attempted") and result.get("webhook_ok") is False:
            self._log.log_instant(
                label, "Webhook Notification",
                f"Could not deliver the '{event_type}' webhook -- connection failed or timed out.",
                "settings", status="failed")
            self._push_log_state()

    def get_notifications_master_enabled(self) -> bool:
        """Account section's own master on/off switch for every
        notification this app can send -- separate from and layered
        on top of the detailed per-event settings above (see
        notifications.py's own notify(), which checks this same key
        first and no-ops entirely when it's False, before even
        looking at desktopEnabled/webhookUrl/eventsEnabled). Defaults
        to True (enabled) when never set, so a fresh install or an
        existing install upgrading from before this setting existed
        keeps working exactly as before."""
        return bool(_ui_settings.get(_notifications.MASTER_ENABLED_KEY, True))

    def set_notifications_master_enabled(self, enabled: bool) -> dict:
        ok = _ui_settings.set(_notifications.MASTER_ENABLED_KEY, bool(enabled))
        self._log.log_instant(
            "", "Notifications Master Switch",
            "Enabled." if enabled else "Disabled.", "settings",
            status="completed" if ok else "failed")
        self._push_log_state()
        return {"ok": ok}

    # -- Preview (dry-run step-through of the loaded Play task) ------------------

    def begin_preview(self):
        """Starts a Preview session: steps through the currently
        loaded Play task exactly like a real Play run would (same
        Player, same on_step-driven progress panel, same window-focus
        check if that's turned on) but with dry_run=True -- no real
        mouse movement, no real click, no real keystroke ever actually
        happens (see Player.play's own dry_run docstring). Advances
        one step at a time only when preview_next_step is called (a
        "Next step" button click), so it's safe to leave sitting mid-
        task indefinitely -- unlike a real Play, nothing is left in an
        inconsistent state by pausing here forever."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._play_loaded_task is None:
            return {"ok": False, "error": "No task loaded."}
        if self._any_play_active():
            self._preview_select_error = "Something else is already playing or previewing."
            self._push_play_state()
            return {"ok": False, "error": self._preview_select_error}

        task = self._play_loaded_task
        if task._steps is None:
            task.generate_description()

        self._preview_select_error = ""
        self._preview_finished_toast = ""
        self._preview_focus_wait_text = ""
        self._preview_active = True
        self._preview_current_index = 0
        self._preview_total_steps = len(task._steps)
        self._preview_action_texts = [s.text for s in task._steps]
        self._preview_stop_event = threading.Event()
        self._preview_step_event = threading.Event()
        self._push_play_state()

        self._preview_thread = threading.Thread(
            target=self._preview_worker,
            args=(task, self._preview_stop_event, self._preview_step_event),
            daemon=True,
        )
        self._preview_thread.start()
        return {"ok": True}

    def _preview_worker(self, task: Task, stop_event: threading.Event, step_event: threading.Event):
        event_to_step_index = {id(s.event): s.index for s in task._steps}

        def on_step(_i, evt, _variables=None):
            step_index = event_to_step_index.get(id(evt))
            if step_index is not None:
                self._preview_current_index = step_index
                self._push_play_state()

        def on_focus_mismatch(expected_title):
            self._preview_focus_wait_text = (
                f"Paused -- waiting for '{expected_title}' to be focused..."
                if expected_title else "")
            self._push_play_state()

        player = Player(speed=1000.0, on_step=on_step,
                         verify_focus=self._playback_verify_focus,
                         on_focus_mismatch=on_focus_mismatch)
        player.play(task.events, stop_event=stop_event, dry_run=True, step_event=step_event)

        self._preview_active = False
        self._preview_focus_wait_text = ""
        if not stop_event.is_set():
            self._preview_finished_toast = "Preview finished."
            self._clear_toast_soon("_preview_finished_toast")
        self._push_play_state()

    def preview_next_step(self):
        """Advances a running Preview by exactly one step -- a no-op,
        returning ok:False, if Preview isn't actually active (e.g. a
        stray click after it already finished) rather than raising."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if not self._preview_active or self._preview_step_event is None:
            return {"ok": False}
        self._preview_step_event.set()
        return {"ok": True}

    def stop_preview(self):
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if not self._preview_active:
            return {"ok": False}
        if self._preview_stop_event is not None:
            self._preview_stop_event.set()
        # Also wake up a step wait that might be blocking on
        # step_event right now, so Stop is instant even mid-wait
        # rather than only taking effect once the next step would
        # have been requested anyway.
        if self._preview_step_event is not None:
            self._preview_step_event.set()
        if self._preview_thread is not None:
            self._preview_thread.join(timeout=2)
        self._preview_active = False
        self._preview_current_index = 0
        self._preview_total_steps = 0
        self._preview_action_texts = []
        self._preview_focus_wait_text = ""
        self._push_play_state()
        return {"ok": True}

    def create_blank_task(self, name: str, delay_before_str: str, delay_after_str: str,
                           priority: str = _DEFAULT_PRIORITY, allow_interrupt: bool = False,
                           overwrite_confirmed: bool = False):
        """Builds a task with zero recorded events but real metadata --
        the same Name/Delay before/after fields the Record screen's own
        CREATE button sits right next to, reused directly rather than a
        separate form -- for starting a task from scratch by hand in
        Edit Task (inserting steps/special actions one at a time)
        rather than by literally recording one. Deliberately the *only*
        place a task gets created with an empty step list: nowhere else
        in the app builds a Task object without real recorded events
        behind it, so this is the one intentional exception, not a
        general-purpose "create any task" escape hatch.

        Reuses begin_record/stop_record's own name validation, delay
        parsing, and folder-naming convention (see
        gui_helpers.sanitize_task_folder_name) so a blank task created
        here is indistinguishable, everywhere else in the app (Play,
        Edit Task, Manage, Schedule, ...), from a normal recorded one
        -- just with an empty step list to start from.

        overwrite_confirmed: a name collision is refused UNLESS this is
        True -- the frontend's own pre-click confirm dialog (see
        app.js's own createBlankTask) is what's expected to set this,
        exactly the "the user just told me to overwrite this" signal
        that didn't used to exist for this action (unlike begin_record,
        which has always treated a same-name recording as an
        intentional re-record). Silently replacing an existing task
        without that signal would still be a surprising, destructive
        default -- this parameter is what keeps that refusal as the
        real backend guarantee, not just a frontend nicety a caller
        could bypass.

        Refuses outright (rather than queuing/waiting) while an actual
        recording or its countdown is already underway -- the two
        share the same Name/Delay fields on screen, and Record's own
        button is symmetrically disabled while a Create is in flight
        (see _record_state_dict's own `locked`), so this is the same
        mutual-exclusion begin_record's own guard already enforces the
        other direction.
        """
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._recording or self._counting_down:
            return {"ok": False, "error": "Stop or cancel the current recording first."}
        if self._create_task_active:
            return {"ok": False}  # a previous click's request is still in flight

        self._create_task_active = True
        self._create_task_error = ""
        self._push_record_state()
        try:
            name = (name or "").strip()
            if not name:
                self._create_task_error = "Name of task can't be empty."
                return {"ok": False, "error": self._create_task_error}
            try:
                delay_before = _parse_delay(delay_before_str, "Delay before recording")
                delay_after = _parse_delay(delay_after_str, "Delay after recording")
            except ValueError as e:
                self._create_task_error = str(e)
                return {"ok": False, "error": str(e)}
            if priority not in _PRIORITY_LEVELS:
                self._create_task_error = "Select a task priority."
                return {"ok": False, "error": self._create_task_error}

            task_dir = ensure_recordings_dir() / _sanitize_task_folder_name(name)
            was_overwrite = task_dir.exists()
            if was_overwrite and not overwrite_confirmed:
                self._create_task_error = (
                    f"A task named '{name}' already exists. Choose a "
                    f"different name, or rename/delete the existing one "
                    f"first (Manage).")
                return {"ok": False, "error": self._create_task_error}

            task = Task([], name=name, record_delay=delay_before, post_play_delay=delay_after,
                        priority=priority, allow_interrupt=bool(allow_interrupt))
            task.generate_description()  # empty step list -> empty description; keeps the shape normal tasks have
            task_dir.mkdir(parents=True, exist_ok=True)
            try:
                task.save(task_dir / "task.json")
            except OSError as e:
                # Same real gap already fixed in stop_record() and
                # already correctly handled in save_edit_task/
                # save_queue -- a full disk or permissions problem
                # here previously propagated as an unhandled exception
                # straight out of this method.
                self._create_task_error = f"Could not create task: {e}"
                return {"ok": False, "error": self._create_task_error}

            self._recorded_tasks_cache = _discover_recorded_tasks()
            self._create_task_toast = (
                f"Task '{name}' was overwritten successfully." if was_overwrite
                else f"Created blank task '{name}'."
            )
            self._log.log_instant(
                name, "Create Blank Task",
                "Overwrote an existing task." if was_overwrite else "", "record")
            self._push_log_state()
            self._clear_toast_soon("_create_task_toast")  # one-shot
            return {"ok": True}
        finally:
            self._create_task_active = False
            self._push_record_state()

    def select_play_task_by_path(self, path_str: str):
        """Loads a task the user clicked in the task-picker list (see
        _discover_recorded_tasks). The native-file-dialog "Browse..."
        entry point this used to have alongside the picker was removed
        (per request) once the picker covered the same ground with
        less friction -- picking a task not physically inside Recorded
        Tasks was never really the common case this app was designed
        around.

        Clicking the *already-loaded* task again toggles it back off
        instead of reloading it -- see unload_play_task below, which
        this routes to whenever the clicked path is exactly what's
        already loaded."""
        path = Path(path_str)
        if self._play_loaded_task_path is not None and self._play_loaded_task_path == path:
            return self.unload_play_task()
        return self._load_play_task(path)

    def _clear_play_loaded_state(self):
        """The actual state-clearing logic, shared by explicit unload
        (unload_play_task, below) and delete-elsewhere propagation
        (_unload_play_task_if_path_matches) -- each caller sets
        whatever toast/status message fits its own reason afterward."""
        self._play_loaded_task = None
        self._play_loaded_task_path = None
        self._play_select_error = ""
        self._play_select_toast = ""
        self._last_play_summary = ""
        self._play_queue_toast = ""
        self._play_pause_toast = ""
        self._play_status = ""
        self._play_countdown_value = ""
        self._play_loop_current = 0
        self._play_loop_total = 0
        self._play_start_wait_display = ""
        self._play_stop_deadline_display = ""
        self._play_paused = False
        self._repeat_count_error = ""
        self._start_time_error = ""
        self._stop_time_error = ""
        self._start_day_error = ""
        self._stop_day_error = ""
        self._play_action_texts = []
        self._play_total_actions_count = 0
        self._play_current_action_index = 0
        self._play_image_recognition_outcomes = {}
        self._play_ocr_text_outcomes = {}

    def unload_play_task(self):
        """Toggling an already-selected task off again -- see
        select_play_task_by_path, which routes here when the clicked
        path matches what's already loaded. Refuses the same way
        selecting a *different* task already does while something's
        actively playing -- there's nothing to "unload" out from under
        a running task anyway; Stop already exists for that."""
        if self._play_loaded_task is None:
            return {"ok": False}
        if self._any_play_active():
            self._play_select_error = "Can't unload while a task is playing."
            self._push_play_state()
            return {"ok": False}
        name = self._play_loaded_task.name
        self._clear_play_loaded_state()
        # A temporary, yellow "unloaded" info message -- the visible
        # counterpart to "Loaded: X" (see _load_play_task's own toast)
        # for the other direction of this same toggle, not an error or
        # a success: nothing failed, and there's nothing left "loaded"
        # to call a success.
        self._play_unload_toast = f"Unloaded: {name}"
        self._push_play_state()
        self._clear_toast_soon("_play_unload_toast")  # one-shot
        return {"ok": True}

    def _load_play_task(self, path: Path):
        # Enforced here, not just by disabling the picker/button in the
        # frontend -- picker items are plain clickable divs, so a stray
        # click during active playback needs a real guard, not just a
        # UI nicety the frontend is trusted to honor.
        if self._any_play_active():
            self._play_select_error = "Can't select a different task while one is playing."
            self._push_play_state()
            return {"ok": False}
        try:
            task = Task.load(path)
        except Exception as e:
            self._play_loaded_task = None
            self._play_loaded_task_path = None
            self._play_select_error = f"Could not load task: {e}"
            self._push_play_state()
            return {"ok": False}

        self._play_loaded_task = task
        self._play_loaded_task_path = path
        self._play_select_error = ""
        # Names the actual task, and is temporary (fades on its own --
        # see the one-shot clear below and app.js's showToast), the
        # same as every other action's result in this app: the task
        # *stays* loaded (the fields below keep showing its data)
        # after this fades, exactly like a "Task saved successfully"
        # toast fading doesn't undo the save.
        self._play_select_toast = f"Loaded: {task.name}"
        self._last_play_summary = ""
        # Selecting a task replaces whatever was loaded before (if
        # anything) -- so anything left over describing that *previous*
        # task's last run (a stale queue/pause toast, an in-progress
        # loop counter or countdown display, a leftover start/stop
        # deadline countdown) needs to reset here too, not linger on
        # screen describing a task that isn't loaded anymore. Playback
        # itself already can't be active while selecting (guarded
        # above), so none of this is actually live/counting down right
        # now -- it's purely stale leftover text from before.
        self._play_queue_toast = ""
        self._play_pause_toast = ""
        self._play_status = ""
        self._play_countdown_value = ""
        self._play_loop_current = 0
        self._play_loop_total = 0
        self._play_start_wait_display = ""
        self._play_stop_deadline_display = ""
        self._play_paused = False
        self._repeat_count_error = ""
        self._start_time_error = ""
        self._stop_time_error = ""
        self._start_day_error = ""
        self._stop_day_error = ""
        # Populated as soon as a task loads (not just once Play starts)
        # so the progress panel shows "0/N" with everything pending
        # right away, matching how the read-only Name/delay fields
        # already appear immediately on load.
        if task._steps is None:
            task.generate_description()
        self._play_action_texts = [s.text for s in task._steps]
        self._play_total_actions_count = len(task._steps)
        self._play_current_action_index = 0
        self._play_image_recognition_outcomes = {}
        self._play_ocr_text_outcomes = {}
        self._push_play_state()
        self._clear_toast_soon("_play_select_toast")  # one-shot
        return {"ok": True}

    def _validate_play_settings(self, repeat_count_str, start_hh, start_mm, start_ss, start_ampm,
                                 stop_hh, stop_mm, stop_ss, stop_ampm,
                                 start_day="", start_month="", start_year="",
                                 stop_day="", stop_month="", stop_year=""):
        """Shared by begin_play and save_current_to_queue -- both need
        the exact same repeat-count/start-time/stop-time validation.
        Returns (True, {"repeat_count":..., "start_fields":...,
        "stop_fields":..., "start_date":..., "stop_date":...}) or
        (False, {}) after setting the relevant *_error field for the
        caller to push.

        The day/month/year arguments default to "" (not required)
        purely so existing internal callers/tests that only pass the
        original nine positional arguments keep working unchanged --
        every real caller in this file always passes all of them.

        Clock-time problems (bad HH/MM/SS) and calendar-date problems
        (bad Day/Month/Year) are kept in separate *_time_error /
        *_day_error attributes rather than sharing one -- they're two
        different field groups in the UI (see index.html's
        schedule-start-time-error vs schedule-start-day-error), so
        folding both into a single message meant an error that was
        only ever about the date (or only ever about the time) got
        echoed under *both* field groups, wrongly telling the person
        the other field group was the problem too.
        """
        self._repeat_count_error = ""
        self._start_time_error = ""
        self._stop_time_error = ""
        self._start_day_error = ""
        self._stop_day_error = ""

        try:
            repeat_count = _parse_repeat_count(repeat_count_str)
        except ValueError as e:
            self._repeat_count_error = str(e)
            return False, {}
        try:
            start_fields = _parse_clock_time_fields(
                start_hh, start_mm, start_ss, start_ampm, "Time to start the task at")
        except ValueError as e:
            self._start_time_error = str(e)
            return False, {}
        try:
            stop_fields = _parse_clock_time_fields(
                stop_hh, stop_mm, stop_ss, stop_ampm, "Time to stop the task at")
        except ValueError as e:
            self._stop_time_error = str(e)
            return False, {}
        try:
            start_date = _parse_date_fields(
                start_day, start_month, start_year, "Day to start the task on")
        except ValueError as e:
            self._start_day_error = str(e)
            return False, {}
        try:
            stop_date = _parse_date_fields(
                stop_day, stop_month, stop_year, "Day to stop the task on")
        except ValueError as e:
            self._stop_day_error = str(e)
            return False, {}

        return True, {"repeat_count": repeat_count, "start_fields": start_fields,
                       "stop_fields": stop_fields, "start_date": start_date,
                       "stop_date": stop_date}

    def save_current_to_queue(self, repeat_count_str: str,
                               start_hh: str = "", start_mm: str = "", start_ss: str = "",
                               start_ampm: str = "AM",
                               stop_hh: str = "", stop_mm: str = "", stop_ss: str = "",
                               stop_ampm: str = "AM",
                               start_day: str = "", start_month: str = "", start_year: str = "",
                               stop_day: str = "", stop_month: str = "", stop_year: str = ""):
        """The Play screen's own form no longer collects start/stop
        day/time at all (see the Schedule section for that now) --
        every one of the date/time parameters here defaults to blank,
        so a plain `save_current_to_queue(repeat_count_str)` call from
        app.js's saveToQueue() always saves with no scheduled start/
        stop, exactly like leaving every one of those fields empty
        always has. Still accepts them explicitly (unused by the
        current frontend, but not removed) since a queue entry having
        its own start/stop is still a meaningful, valid thing to want
        -- just not something Play's own trimmed-down form offers
        anymore."""
        if self._play_loaded_task is None or self._any_play_active():
            return {"ok": False}

        ok, parsed = self._validate_play_settings(
            repeat_count_str, start_hh, start_mm, start_ss, start_ampm,
            stop_hh, stop_mm, stop_ss, stop_ampm,
            start_day, start_month, start_year, stop_day, stop_month, stop_year)
        if not ok:
            self._push_play_state()
            return {"ok": False}

        self._task_queue.append({
            "task": self._play_loaded_task,
            "path": self._play_loaded_task_path,
            "repeat_count": parsed["repeat_count"],
            "start_fields": parsed["start_fields"],
            "stop_fields": parsed["stop_fields"],
            "start_date": parsed["start_date"],
            "stop_date": parsed["stop_date"],
            "completed": False,
            "skipped": False,
        })

        self._play_queue_toast = "Added to queue."
        self._log.log_instant(self._play_loaded_task.name, "Save to Queue",
                               f"{parsed['repeat_count']} loop(s).", "play")
        self._push_play_state()
        self._clear_toast_soon("_play_queue_toast")  # one-shot -- next unrelated push won't re-trigger it

        self._push_queue_state()
        self._push_log_state()
        return {"ok": True}

    def begin_play(self, repeat_count_str: str,
                    start_hh: str = "", start_mm: str = "", start_ss: str = "",
                    start_ampm: str = "AM",
                    stop_hh: str = "", stop_mm: str = "", stop_ss: str = "",
                    stop_ampm: str = "AM",
                    start_day: str = "", start_month: str = "", start_year: str = "",
                    stop_day: str = "", stop_month: str = "", stop_year: str = ""):
        """Play's own form only ever calls this with just
        repeat_count_str now (see save_current_to_queue's own
        docstring, immediately above, for why every date/time param
        here defaults to blank) -- meaning this always starts right
        away with no automatic stop deadline, exactly like leaving
        every one of those fields empty always has. A task/queue that
        needs an actual scheduled start/stop time now goes through the
        Schedule section instead (see schedule_selected_items)."""
        if self._play_loaded_task is None or self._any_play_active():
            return {"ok": False}
        if self._recording or self._counting_down:
            # See begin_record's own comment on the reverse direction
            # of this same conflict -- Play injects real synthetic
            # input, an active recording would capture that input as
            # if a person had actually done it.
            self._play_select_error = "Can't start playing while a recording is in progress."
            self._push_play_state()
            return {"ok": False}

        ok, parsed = self._validate_play_settings(
            repeat_count_str, start_hh, start_mm, start_ss, start_ampm,
            stop_hh, stop_mm, stop_ss, stop_ampm,
            start_day, start_month, start_year, stop_day, stop_month, stop_year)
        if not ok:
            self._push_play_state()
            return {"ok": False}
        repeat_count = parsed["repeat_count"]
        start_fields = parsed["start_fields"]
        stop_fields = parsed["stop_fields"]

        # Stop time is always resolved to the next occurrence *after*
        # whenever the task actually starts -- see compute_schedule_window's
        # docstring for why an overnight-looking combination (e.g. start
        # 11 PM, stop 10 PM) is valid rather than rejected.
        try:
            start_at, stop_at = _compute_schedule_window(
                start_fields, stop_fields,
                start_date=parsed["start_date"], stop_date=parsed["stop_date"])
        except ValueError as e:
            # A specific calendar date/time that's already in the past
            # -- the one case compute_schedule_window itself rejects
            # outright rather than silently reinterpreting (see its
            # own docstring) -- surfaces as an ordinary field error,
            # same as any other invalid input here.
            if "stop" in str(e).lower():
                self._stop_time_error = str(e)
            else:
                self._start_time_error = str(e)
            self._push_play_state()
            return {"ok": False}

        self._playing = True
        self._last_play_summary = ""
        self._play_loop_current = 0
        self._play_loop_total = repeat_count
        self._play_start_wait_display = ""
        self._play_stop_deadline_display = ""
        self._play_stop_deadline_at = stop_at
        self._play_stop_event = threading.Event()
        self._play_pause_event = threading.Event()
        self._play_paused = False
        self._play_current_action_index = 0
        self._play_image_recognition_outcomes = {}
        self._play_ocr_text_outcomes = {}
        self._play_screen_recording_started_at = None
        self._play_screen_recording_duration = None
        self._play_log_id = self._log.start(
            self._play_loaded_task.name, "Play",
            f"{repeat_count} loop(s)."
            + (f" Starts at {_format_12h(*start_fields)}." if start_fields else "")
            + (f" Auto-stops at {_format_12h(*stop_fields)}." if stop_fields else ""),
            "play")
        self._push_play_state()
        self._push_log_state()

        self._play_thread = threading.Thread(
            target=self._play_worker,
            args=(self._play_loaded_task, self._play_stop_event, repeat_count, start_at, stop_at),
            daemon=True,
        )
        self._play_thread.start()
        return {"ok": True}

    def _log_screen_recording_step(self, events: list, i: int, evt, log_id: Optional[int]) -> Optional[float]:
        """Shared by Play's and Queue's own on_step callbacks (see
        _play_worker and _queue_worker) -- detects a
        screen_recording_start/stop special-action pair and, if this
        is the start half of one, computes the expected duration from
        the task's own recorded timing (the matching stop step's
        own timestamp minus this one's) and logs it against whichever
        log entry is currently open for this run. A no-op, returning
        None, for anything that isn't a screen_recording_start event
        -- callers only need to invoke this once per step, unconditionally,
        rather than checking the event type themselves first.

        Returns the computed duration (or None, if no matching stop
        step could be found -- an older/hand-edited task) so Play's
        own on_step can also drive its live countdown fields with the
        exact same value, rather than computing it a second time.
        """
        if not (isinstance(evt, SpecialActionEvent) and evt.action_id == "screen_recording_start"):
            return None
        stop_evt = next(
            (e for e in events[i + 1:]
             if isinstance(e, SpecialActionEvent) and e.action_id == "screen_recording_stop"),
            None)
        duration = max(0.0, stop_evt.t - evt.t) if stop_evt is not None else None
        if log_id is not None:
            duration_text = (f"Screen recording: {_format_hms(duration)}."
                              if duration is not None else "Screen recording started.")
            self._log.append_description(log_id, duration_text)
            self._push_log_state()
        return duration

    def _play_worker(self, task: Task, stop_event: threading.Event, repeat_count: int,
                      start_at: Optional[datetime], stop_at: Optional[datetime]):
        pause_event = self._play_pause_event

        # A stop-deadline watcher runs the *entire* time this method is
        # alive -- through the scheduled-start wait, the task's own
        # pre-roll, every loop iteration, and every inter-loop pause --
        # and forces the same abort path a manual Stop click would,
        # the instant the deadline passes, regardless of what's
        # currently happening. done_event is how it knows to stop
        # watching once the session ends on its own (loop count
        # reached) rather than running forever past that point.
        done_event = threading.Event()
        watcher_thread = None
        if stop_at is not None:
            watcher_thread = threading.Thread(
                target=self._stop_deadline_watcher, args=(stop_at, start_at, stop_event, done_event),
                daemon=True,
            )
            watcher_thread.start()

        def wait_out_pause():
            """Blocks here (not decrementing any wait's remaining time)
            while paused; returns immediately if never paused. Stop
            still works while paused -- callers check stop_event
            themselves right after this returns."""
            while pause_event is not None and pause_event.is_set():
                if stop_event.is_set():
                    return
                time.sleep(0.05)

        # Short, task-defined pre/post-roll waits (typically single-digit
        # seconds) -- ticks every second, same as before the loop/schedule
        # feature existed. Tracks *remaining* time rather than a fixed
        # end-timestamp so a pause genuinely freezes the countdown
        # instead of it silently continuing to elapse while blocked.
        def cancellable_wait_with_countdown(seconds, label):
            self._countdown_overlay.show()
            remaining_total = seconds
            last_shown = None
            while remaining_total > 0:
                if stop_event.is_set():
                    break
                wait_out_pause()
                if stop_event.is_set():
                    break
                whole = int(math.ceil(remaining_total))
                if whole != last_shown:
                    self._play_countdown_value = str(whole)
                    self._countdown_overlay.update(
                        f"{label}:",
                        f"{whole} second{'s' if whole != 1 else ''}",
                        section="play")
                    self._push_play_state()
                    self._play_sound_async(_sound.play_tick_sound)
                    last_shown = whole
                step = min(_PLAY_CANCEL_POLL_S, remaining_total)
                time.sleep(step)
                remaining_total -= step
            self._play_countdown_value = ""
            self._countdown_overlay.hide()

        # Waiting for a scheduled clock time -- potentially hours away, so
        # deliberately silent (no per-second tick; that would be absurd
        # over a long wait) with just a live HH:MM:SS display, shown in
        # the Play screen itself (display_attr, e.g.
        # _play_start_wait_display) rather than a separate native mini
        # window -- see webui_app.py's own note on why that window was
        # removed. Pausing here holds the display exactly where it is
        # (target_dt itself doesn't move, but the visible countdown
        # simply stops ticking down while wait_out_pause blocks) rather
        # than letting the scheduled moment quietly pass by unattended.
        def wait_until(target_dt, display_attr):
            last_shown = None
            while True:
                if stop_event.is_set():
                    setattr(self, display_attr, "")
                    self._push_play_state()
                    return
                wait_out_pause()
                if stop_event.is_set():
                    setattr(self, display_attr, "")
                    self._push_play_state()
                    return
                remaining = (target_dt - datetime.now()).total_seconds()
                if remaining <= 0:
                    setattr(self, display_attr, "")
                    self._push_play_state()
                    return
                whole = int(math.ceil(remaining))
                if whole != last_shown:
                    display = _format_hms(remaining)
                    setattr(self, display_attr, display)
                    self._push_play_state()
                    last_shown = whole
                time.sleep(min(_PLAY_CANCEL_POLL_S, max(0.0, remaining)))

        if start_at is not None and not stop_event.is_set():
            self._play_status = "Waiting for the scheduled start time..."
            self._push_play_state()
            wait_until(start_at, "_play_start_wait_display")

        if not stop_event.is_set() and task.record_delay > 0 and task.include_delay_before:
            self._play_status = "Playback will begin... switch to the target window."
            self._push_play_state()
            cancellable_wait_with_countdown(task.record_delay, "Delay before recording")

        # Maps each raw event this task will replay back to its
        # human-readable step number (task._steps is 1:1 with events
        # except for any event describe_event() intentionally skips),
        # so the live progress panel can highlight exactly which
        # human-readable line is currently executing, not just a raw
        # event index nobody but this file would recognize.
        if task._steps is None:
            task.generate_description()
        event_to_step_index = {id(s.event): s.index for s in task._steps}
        # Same translation, keyed by raw event INDEX instead of object
        # identity -- what ReplayResult.image_recognition_outcomes
        # itself is keyed by (see that field's own docstring in
        # player.py) -- built once here so it doesn't need to be
        # recomputed after every single loop repeat below.
        event_index_to_step_index = {
            i: event_to_step_index[id(evt)]
            for i, evt in enumerate(task.events) if id(evt) in event_to_step_index
        }

        def on_step(_i, evt, _variables=None):
            step_index = event_to_step_index.get(id(evt))
            if step_index is not None:
                self._play_current_action_index = step_index
                self._push_play_state()
            # Screen-recording progress (started-at / ending-at / time
            # remaining, shown live on the Play screen, plus the
            # logged duration -- see _log_screen_recording_step, shared
            # with Queue's own on_step below) -- detected straight from
            # this same on_step hook rather than adding a dedicated
            # callback to Player.play(), since every event (including a
            # SpecialActionEvent pair like this one) is already routed
            # through here before it actually executes.
            if isinstance(evt, SpecialActionEvent) and evt.action_id == "screen_recording_start":
                duration = self._log_screen_recording_step(task.events, _i, evt, self._play_log_id)
                self._play_screen_recording_started_at = datetime.now()
                self._play_screen_recording_duration = duration
                self._push_play_state()
            elif isinstance(evt, SpecialActionEvent) and evt.action_id == "screen_recording_stop":
                self._play_screen_recording_started_at = None
                self._play_screen_recording_duration = None
                self._push_play_state()

        self._last_play_result = None
        self._play_image_recognition_outcomes = {}
        self._play_ocr_text_outcomes = {}
        if not stop_event.is_set():
            self._play_focus_wait_text = ""

            def on_focus_mismatch(expected_title):
                self._play_focus_wait_text = (
                    f"Paused -- waiting for '{expected_title}' to be focused..."
                    if expected_title else "")
                self._push_play_state()

            def on_window_drift(event_index, ctx, expected, actual):
                self._report_window_drift(ctx, expected, actual, self._play_log_id)

            player = Player(speed=self._playback_speed, on_step=on_step,
                             move_settle_seconds=self._playback_settle_ms / 1000.0,
                             verify_focus=self._playback_verify_focus,
                             on_focus_mismatch=on_focus_mismatch,
                             restore_window_state=self._playback_restore_window_state,
                             on_window_drift=on_window_drift)
            # Snapshot BEFORE the repeat loop below -- see task.py's
            # own snapshot_known_locations docstring for the full
            # "remember location" disk-persistence feature, and why
            # this Play-screen worker needs its own copy of the same
            # before/after check Task.play() uses: this worker calls
            # Player.play() directly, in its OWN repeat loop (for live
            # progress/pause/stop support Task.play() doesn't expose),
            # rather than going through Task.play() itself. Empty when
            # no task file path is known (matching
            # persist_learned_locations_to's own "None means don't
            # bother" convention) -- there's nowhere to save to in
            # that case regardless of what a step might learn.
            location_snapshot = (snapshot_known_locations(task.events)
                                  if self._play_loaded_task_path else {})
            for i in range(1, repeat_count + 1):
                if stop_event.is_set():
                    break
                self._play_loop_current = i
                self._play_current_action_index = 0
                self._play_status = (f"Playing (loop {i} of {repeat_count})..."
                                      if repeat_count > 1 else "Playing...")
                self._push_play_state()
                self._play_sound_async(_sound.play_start_sound)
                self._last_play_result = player.play(task.events, stop_event=stop_event,
                                                       pause_event=pause_event, task_name=task.name,
                                                       task_dir=(self._play_loaded_task_path.parent
                                                                 if self._play_loaded_task_path else None))
                if self._last_play_result is not None:
                    # Overwrites (not merges) on every loop repeat --
                    # deliberately reflects only the MOST RECENT pass,
                    # same as _play_current_action_index itself only
                    # ever showing where the CURRENT loop is, not a
                    # history across repeats.
                    self._play_image_recognition_outcomes = {
                        event_index_to_step_index[ei]: outcome
                        for ei, outcome in self._last_play_result.image_recognition_outcomes.items()
                        if ei in event_index_to_step_index
                    }
                    # Same translation, same "overwrites every loop
                    # repeat" reasoning, for OcrTextEvent's own
                    # equivalent outcome field.
                    self._play_ocr_text_outcomes = {
                        event_index_to_step_index[ei]: outcome
                        for ei, outcome in self._last_play_result.ocr_text_outcomes.items()
                        if ei in event_index_to_step_index
                    }
                    self._push_play_state()

                if stop_event.is_set():
                    break
                if task.post_play_delay > 0 and task.include_delay_after:
                    self._play_status = "Waiting after playback..."
                    self._push_play_state()
                    cancellable_wait_with_countdown(task.post_play_delay, "Delay after recording")

            # Compare AFTER the repeat loop -- see this worker's own
            # snapshot comment just above the loop for the full
            # feature. Re-saves task.events straight back to the SAME
            # file this task was originally loaded from -- exactly
            # the "own file's own path" persist_learned_locations_to
            # itself always expects (see Task.play()'s own docstring).
            if self._play_loaded_task_path and known_locations_changed(task.events, location_snapshot):
                task.save(self._play_loaded_task_path)

        self._play_sound_async(_sound.play_stop_sound)
        done_event.set()
        if watcher_thread is not None:
            watcher_thread.join(timeout=1)
        self._play_finished()

    def _stop_deadline_watcher(self, stop_at: datetime, start_at: Optional[datetime],
                                stop_event: threading.Event, done_event: threading.Event):
        """Runs the *entire* time _play_worker is alive -- through the
        scheduled-start wait, the task's own pre-roll, every loop
        iteration, and every inter-loop pause -- forcing the same abort
        path a manual Stop click would the instant stop_at passes,
        regardless of what's currently happening.

        Also drives the "Time remaining before task ends:" display in
        the Play screen itself (_play_stop_deadline_display) -- but
        only once start_at has actually passed (or there was no
        scheduled start at all), so it doesn't show a stop countdown
        before the task has even started."""
        last_shown = None
        while not stop_event.is_set() and not done_event.is_set():
            started = start_at is None or datetime.now() >= start_at
            if not started:
                time.sleep(_PLAY_CANCEL_POLL_S)
                continue
            remaining = (stop_at - datetime.now()).total_seconds()
            if remaining <= 0:
                self._play_stop_deadline_display = "00:00:00"
                self._push_play_state()
                stop_event.set()
                return
            whole = int(math.ceil(remaining))
            if whole != last_shown:
                display = _format_hms(remaining)
                self._play_stop_deadline_display = display
                self._push_play_state()
                last_shown = whole
            time.sleep(min(_PLAY_CANCEL_POLL_S, max(0.0, remaining)))
        self._play_stop_deadline_display = ""
        self._push_play_state()

    def _play_finished(self):
        self._playing = False
        self._play_paused = False
        self._play_countdown_value = ""
        self._play_status = ""
        self._play_loop_current = 0
        self._play_loop_total = 0
        self._play_start_wait_display = ""
        self._play_stop_deadline_display = ""
        self._play_stop_deadline_at = None
        # Same "clear it here regardless of how the run ended" reasoning
        # as everything else in this method -- Stop mid-recording, an
        # exception, or the recording's own matching stop step just
        # never being reached (a malformed/hand-edited task) would all
        # otherwise leave a stale "recording in progress" countdown
        # showing on the Play screen after the run is already over.
        # (player.py's own finally block already force-stops the actual
        # recording process itself in every one of those cases -- this
        # only clears the *display* state on this side.)
        self._play_screen_recording_started_at = None
        self._play_screen_recording_duration = None
        self._play_focus_wait_text = ""
        # _play_current_action_index deliberately NOT reset here -- left
        # showing exactly how far the run got (all green if it finished
        # naturally, partway if stopped), same as _last_play_summary
        # staying visible until the next run starts.
        result = self._last_play_result
        if result is not None:
            summary = (f"Done: {result.matched_by_element} matched by element, "
                       f"{result.matched_by_coordinates} by coordinates, "
                       f"{result.failed} failed.")
            if result.force_released:
                summary += f" ({len(result.force_released)} key/button released automatically.)"
            # A failure count alone ("1 failed.") gave no way to tell
            # WHAT failed -- confirmed as the actual root cause behind
            # "screen recording produced nothing, with no explanation"
            # reports: a screen_recording_start/stop failure (most
            # commonly ffmpeg not being installed/on PATH -- see
            # screen_recorder.py's find_ffmpeg) raised exactly like any
            # other event's exception (see player.py's own play() loop)
            # and was silently absorbed into that one generic number.
            # Surfacing the actual message(s) here -- not just logging
            # them somewhere a person has to go looking -- is the fix:
            # this same summary is what both the Play screen's own
            # status text and the Logs entry show (see statusText's own
            # "self._play_status or self._last_play_summary" fallback,
            # and append_description just below).
            if result.errors:
                shown = result.errors[:3]
                summary += " " + " ".join(shown)
                if len(result.errors) > len(shown):
                    summary += f" (+{len(result.errors) - len(shown)} more -- see Logs.)"
        else:
            summary = "Stopped."
        self._last_play_summary = summary
        if self._play_log_id is not None:
            status = "completed" if result is not None else "cancelled"
            # append_description (not finish's own description=
            # override) -- preserves whatever was already there (the
            # loop count set when this entry started, plus a screen
            # recording's own duration if one ran during this session,
            # see _log_screen_recording_step) instead of replacing it
            # outright with just this final summary.
            self._log.append_description(self._play_log_id, summary)
            self._log.finish(self._play_log_id, status)
            self._push_log_state()
        self._push_play_state()

    def stop_play(self):
        if self._playing and self._play_stop_event is not None:
            self._play_stop_event.set()
            self._play_status = "Stopping..."
            self._push_play_state()
        return {"ok": True}

    def pause_resume_play(self):
        if not self._playing or self._play_pause_event is None:
            return {"ok": False}
        if self._play_paused:
            self._play_pause_event.clear()
            self._play_paused = False
            self._play_pause_toast = "Task resumed successfully."
            self._play_sound_async(_sound.play_resume_sound)
        else:
            self._play_pause_event.set()
            self._play_paused = True
            self._play_pause_toast = "Task paused successfully."
            self._play_sound_async(_sound.play_pause_sound)
        self._push_play_state()
        self._clear_toast_soon("_play_pause_toast")  # one-shot
        return {"ok": True}

    # -- Describe section -----------------------------------------------------

    def _describe_state_dict(self) -> dict:
        base = {
            "selectError": self._describe_select_error,
            "selectToast": self._describe_select_toast,
            "unloadToast": self._describe_unload_toast,
            "loaded": self._describe_loaded_task is not None,
            "taskList": self._recorded_tasks_cache,
            # {value, label} pairs for the Recorded Actions filter
            # dropdown -- pushed from this one source of truth
            # (gui_helpers.ACTION_TYPE_LABELS) rather than hardcoded a
            # second time in app.js, so the two can never drift apart
            # if a new event type is ever added. dict.items() preserves
            # insertion order in Python 3.7+, so this also controls the
            # dropdown's own display order.
            "actionTypeOptions": [{"value": k, "label": v} for k, v in _ACTION_TYPE_LABELS.items()],
        }
        if self._describe_loaded_task is None:
            return base
        task = self._describe_loaded_task
        if task._steps is None:
            task.generate_description()
        video_url = ""
        if self._describe_loaded_task_path is not None:
            video_path = self._describe_loaded_task_path.parent / "recording.mp4"
            if video_path.is_file():
                video_url = self._media_url("describe-video", cache_key=str(video_path.stat().st_mtime))
        base.update({
            "loadedFileName": self._describe_loaded_task_path.name
                               if self._describe_loaded_task_path else "",
            "loadedPath": str(self._describe_loaded_task_path)
                           if self._describe_loaded_task_path else "",
            "taskName": task.name,
            "delayBefore": f"{task.record_delay:g}",
            "delayAfter": f"{task.post_play_delay:g}",
            "totalActions": len(task._steps),
            "actionsText": _format_steps_plain(task),
            "actionsStructured": self._resolve_describe_ir_thumbnails(_format_steps_structured(task)),
            "videoUrl": video_url,
        })
        return base

    def _resolve_describe_ir_thumbnails(self, entries: list) -> list:
        """Turns each entry's raw imageRecognitionTemplate path (see
        gui_helpers.format_steps_structured's own docstring on why
        that function itself can't do this -- it has no access to
        _media_url or this task's own on-disk path, both Api-instance
        state) into an actually-loadable imageRecognitionTemplateUrl,
        mirroring _edit_step_dict's identical resolution for Edit
        Task's own step list. A no-op pass-through for every entry
        that doesn't have a template path at all (i.e. every non-
        Screen-IR entry, the overwhelming majority), and for the
        template field itself, which is dropped from the frontend-
        facing dict once resolved (or not) -- the frontend only ever
        needs the final URL, not the raw relative path it came from."""
        if self._describe_loaded_task_path is None:
            for e in entries:
                e.pop("imageRecognitionTemplate", None)
                e["imageRecognitionTemplateUrl"] = None
            return entries
        for e in entries:
            template = e.pop("imageRecognitionTemplate", None)
            e["imageRecognitionTemplateUrl"] = (
                self._media_url(f"describe-screen-ir-template/{template}") if template else None)
        return entries

    def _push_describe_state(self):
        self._push("renderDescribeState", self._describe_state_dict())

    def select_describe_task_by_path(self, path_str: str):
        """Clicking the already-loaded task again toggles it back off
        -- see unload_describe_task, and select_play_task_by_path's
        own docstring for the identical pattern in Play."""
        path = Path(path_str)
        if self._describe_loaded_task_path is not None and self._describe_loaded_task_path == path:
            return self.unload_describe_task()
        return self._load_describe_task(path)

    def unload_describe_task(self):
        """Toggling an already-selected task off again. Describe has
        no "is something active" guard to check (there's no playback
        or recording happening in this section, unlike Play) -- it's
        always safe to just clear."""
        if self._describe_loaded_task is None:
            return {"ok": False}
        name = self._describe_loaded_task.name
        self._describe_loaded_task = None
        self._describe_loaded_task_path = None
        self._describe_select_error = ""
        self._describe_select_toast = ""
        self._describe_unload_toast = f"Unloaded: {name}"
        self._push_describe_state()
        self._clear_toast_soon("_describe_unload_toast")  # one-shot
        return {"ok": True}

    def _load_describe_task(self, path: Path):
        try:
            task = Task.load(path)
            task.generate_description()
        except Exception as e:
            self._describe_loaded_task = None
            self._describe_loaded_task_path = None
            self._describe_select_error = f"Could not load task: {e}"
            self._push_describe_state()
            return {"ok": False}

        self._describe_loaded_task = task
        self._describe_loaded_task_path = path
        self._describe_select_error = ""
        self._describe_select_toast = f"Loaded: {task.name}"
        self._push_describe_state()
        self._clear_toast_soon("_describe_select_toast")  # one-shot
        return {"ok": True}

    # -- Edit Task section -------------------------------------------------------
    #
    # Edits overwrite the original recording in place (as requested) --
    # unlike every other file-loading section, there's no "cancel
    # clears the loaded task" -- Cancel here just leaves whatever's
    # already loaded and editable alone, since there's no "current
    # session" to abandon the way Play has.

    def select_edit_task_by_path(self, path_str: str):
        """Clicking the already-loaded task again toggles it back off
        -- see unload_edit_task, and select_play_task_by_path's own
        docstring for the identical pattern in Play."""
        path = Path(path_str)
        if self._edit_loaded_task_path is not None and self._edit_loaded_task_path == path:
            return self.unload_edit_task()
        return self._load_edit_task(path)

    def unload_edit_task(self):
        """Toggling an already-selected task off again. Unlike Play,
        there's no "is something active" guard needed -- editing isn't
        a running process that could be mid-flight the way playback
        is, and every edit (a gap change, a step move, an inserted
        special action) already writes to the in-memory task
        immediately rather than staging changes behind a
        save-or-discard flow, so there's never anything at risk of
        being silently lost by unloading."""
        if self._edit_loaded_task is None:
            return {"ok": False}
        name = self._edit_loaded_task.name
        self._edit_loaded_task = None
        self._edit_loaded_task_path = None
        self._edit_select_error = ""
        self._edit_select_toast = ""
        self._edit_save_error = ""
        self._edit_save_toast = ""
        self._edit_insert_toast = ""
        self._edit_unload_toast = f"Unloaded: {name}"
        self._push_edit_state()
        self._clear_toast_soon("_edit_unload_toast")  # one-shot
        return {"ok": True}

    def _load_edit_task(self, path: Path):
        try:
            task = Task.load(path)
            task.generate_description()
        except Exception as e:
            self._edit_select_error = f"Could not load task: {e}"
            self._push_edit_state()
            return {"ok": False}

        self._edit_loaded_task = task
        self._edit_loaded_task_path = path
        self._edit_select_error = ""
        self._edit_save_error = ""
        self._edit_select_toast = f"Loaded: {task.name}"
        self._push_edit_state()
        self._clear_toast_soon("_edit_select_toast")  # one-shot
        return {"ok": True}

    def _edit_event_index_for_step(self, step_index: int) -> int:
        """O(n) identity scan rather than a cached id->index map -- Edit
        Task methods are called one at a time from user clicks, never
        in a hot loop, so the simplicity is worth more than the
        micro-optimization, and it can never go stale after a mutation
        the way a cached map could."""
        task = self._edit_loaded_task
        step = task._steps[step_index]
        for i, evt in enumerate(task.events):
            if evt is step.event:
                return i
        raise ValueError("step event not found in task.events")

    def _edit_step_span(self, step_index: int) -> tuple:
        """A visible step's underlying event(s) -- almost always just
        one event, except a click, which is a *press* event (the one
        that becomes the visible step) immediately followed by its own
        *release* event (skipped as a separate step by describe.py, but
        still a real event that must move/delete together with its
        press, not get left behind as an orphaned button-up)."""
        task = self._edit_loaded_task
        step = task._steps[step_index]
        idx = self._edit_event_index_for_step(step_index)
        evt = step.event
        if isinstance(evt, ClickEvent) and evt.pressed and idx + 1 < len(task.events):
            nxt = task.events[idx + 1]
            if isinstance(nxt, ClickEvent) and not nxt.pressed:
                return idx, idx + 1
        return idx, idx

    def _edit_step_index_for_event_index(self, event_index: int) -> Optional[int]:
        """Reverse of _edit_event_index_for_step -- which VISIBLE step
        (task._steps index) does event_index belong to? None if it
        somehow isn't covered by any step's own span (shouldn't happen
        for a real in-range event_index, but defensive regardless).
        Same "plain O(n) scan, not a cached map" reasoning as
        _edit_event_index_for_step's own docstring -- called rarely,
        from user clicks, never a hot loop."""
        task = self._edit_loaded_task
        for i in range(len(task._steps)):
            start, end = self._edit_step_span(i)
            if start <= event_index <= end:
                return i
        return None

    def _edit_screen_ir_group_span(self, step_index: int) -> tuple:
        """Extends _edit_step_span's own single-step span outward to
        cover an immediately-adjacent WaitEvent before and/or after,
        when step_index is (or sits immediately next to) a Screen IR/
        OCR step -- see events.py's own WaitEvent docstring for why
        these always move/delete together as one unit, not
        independently. Called from BOTH sides of the pairing (the
        Screen IR/OCR step's own move/delete AND either adjacent
        WaitEvent's own) so the same full group is found and moved/
        deleted together regardless of which member of the group was
        actually clicked -- a person shouldn't be able to orphan a
        WaitEvent from its own owning step (or vice versa) just by
        clicking a different row's controls.

        Falls through to the plain _edit_step_span unchanged for every
        other step type, including a WaitEvent that ISN'T adjacent to
        a Screen IR/OCR step -- this app never generates one that
        isn't (see _wrap_screen_ir_event_with_paired_waits), but a
        hand-edited task file could still have an orphaned one, and
        such a WaitEvent has nothing to pair with, so it's just an
        ordinary, independently movable/deletable step."""
        task = self._edit_loaded_task
        start, end = self._edit_step_span(step_index)
        evt = task._steps[step_index].event

        def _is_screen_ir(e):
            return isinstance(e, (ImageRecognitionEvent, OcrTextEvent))

        def _is_wait(e):
            return isinstance(e, WaitEvent)

        if _is_screen_ir(evt):
            if start - 1 >= 0 and _is_wait(task.events[start - 1]):
                start -= 1
            if end + 1 < len(task.events) and _is_wait(task.events[end + 1]):
                end += 1
        elif _is_wait(evt):
            if end + 1 < len(task.events) and _is_screen_ir(task.events[end + 1]):
                # This wait sits BEFORE its owning step -- extend
                # forward to cover it, and (if present) that step's
                # OWN trailing wait too.
                owner_end = end + 1
                if owner_end + 1 < len(task.events) and _is_wait(task.events[owner_end + 1]):
                    owner_end += 1
                end = owner_end
            elif start - 1 >= 0 and _is_screen_ir(task.events[start - 1]):
                # This wait sits AFTER its owning step -- extend
                # backward similarly.
                owner_start = start - 1
                if owner_start - 1 >= 0 and _is_wait(task.events[owner_start - 1]):
                    owner_start -= 1
                start = owner_start

        return start, end

    def _edit_next_sibling_marker_index(self, events, start_index: int) -> int:
        """Given the index of an ElseIfEvent/ElseEvent, scans FORWARD
        at the SAME nesting depth (skipping over any nested block
        entirely -- same depth-tracking as player.py's own
        _find_matching_end_if) for whatever comes next in the SAME
        chain: another ElseIfEvent, an ElseEvent, or the block's own
        matching EndIfEvent -- whichever is reached first. Used to
        bound just ONE branch's own body for deletion (see
        _edit_conditional_group_span below), not the whole block.
        Returns len(events) if nothing is found (a malformed/missing
        EndIfEvent -- never something this app's own insertion logic
        produces)."""
        depth = 0
        j = start_index + 1
        while j < len(events):
            e = events[j]
            if isinstance(e, IfEvent):
                depth += 1
            elif isinstance(e, EndIfEvent):
                if depth == 0:
                    return j
                depth -= 1
            elif depth == 0 and isinstance(e, (ElseIfEvent, ElseEvent)):
                return j
            j += 1
        return len(events)

    def _edit_matching_if_for_end_if(self, events, end_if_index: int) -> Optional[int]:
        """Given the index of an EndIfEvent, scans BACKWARD for its
        own matching IfEvent -- the mirror of player.py's own
        _find_matching_end_if, which only ever scans forward (playback
        never needs to look backward). Same depth-tracking, just
        reversed. Returns None if malformed (an EndIfEvent with no
        matching IfEvent at all)."""
        depth = 0
        j = end_if_index - 1
        while j >= 0:
            e = events[j]
            if isinstance(e, EndIfEvent):
                depth += 1
            elif isinstance(e, IfEvent):
                if depth == 0:
                    return j
                depth -= 1
            j -= 1
        return None

    def _edit_owning_if_for_branch(self, events, branch_index: int) -> Optional[int]:
        """Given the index of an ElseIfEvent/ElseEvent, scans BACKWARD
        for the IfEvent that opens the SAME chain this branch belongs
        to -- depth-tracked (skipping over any fully-nested block
        along the way), the mirror of
        _edit_next_sibling_marker_index's own forward scan. Returns
        None if malformed."""
        depth = 0
        j = branch_index - 1
        while j >= 0:
            e = events[j]
            if isinstance(e, EndIfEvent):
                depth += 1
            elif isinstance(e, IfEvent):
                if depth == 0:
                    return j
                depth -= 1
            j -= 1
        return None

    def _edit_conditional_group_span(self, step_index: int) -> Optional[tuple]:
        """For DELETE (see edit_delete_step) -- returns the event-
        index span to remove for a step that's part of an if/else-if/
        else block's own STRUCTURE (its IfEvent, ElseIfEvent,
        ElseEvent, or EndIfEvent -- NOT a step inside one of its
        branches' own body, which deletes normally, completely
        unaffected by any of this):

        - IfEvent or EndIfEvent -> the WHOLE block, start to matching
          end, inclusive of every branch and everything nested inside
          any of them. Deleting the block's own opening or closing
          marker without the other would leave a permanently
          malformed structure (an IfEvent with no EndIfEvent, or vice
          versa), so there's no partial version of removing either of
          these two specifically.
        - ElseIfEvent or ElseEvent -> just THAT branch: its own marker
          through (but not including) whatever comes next in the SAME
          chain at the SAME depth (the next branch marker, or the
          block's own EndIfEvent if this was the last branch) --
          removing one branch while leaving the rest of the chain
          intact is a real, useful, safe edit (the chain stays
          perfectly well-formed with one fewer branch), unlike
          removing the block's own start/end.

        None if step_index isn't part of a conditional block's own
        structure at all (an ordinary step, or a step inside a
        branch's own body, including a Screen IR/OCR+WaitEvent triple
        living there) -- the caller falls back to the plain Wait-
        pairing-aware _edit_screen_ir_group_span in that case."""
        task = self._edit_loaded_task
        event_idx = self._edit_event_index_for_step(step_index)
        evt = task.events[event_idx]

        if isinstance(evt, IfEvent):
            end = _find_matching_end_if(task.events, event_idx)
            if end >= len(task.events):
                return None
            return event_idx, end
        if isinstance(evt, EndIfEvent):
            start = self._edit_matching_if_for_end_if(task.events, event_idx)
            if start is None:
                return None
            return start, event_idx
        if isinstance(evt, (ElseIfEvent, ElseEvent)):
            end = self._edit_next_sibling_marker_index(task.events, event_idx) - 1
            return event_idx, end
        return None

    def _edit_conditional_whole_block_span(self, step_index: int) -> Optional[tuple]:
        """For MOVE (see edit_move_step) -- if step_index is ANY part
        of a conditional block's own structure (its IfEvent,
        ElseIfEvent, ElseEvent, or EndIfEvent), returns the WHOLE
        block's own span (opening IfEvent to matching EndIfEvent,
        inclusive) -- unlike _edit_conditional_group_span's own
        DELETE-specific per-branch granularity above, moving just one
        branch's own position within its chain isn't something this
        app supports (a genuinely different, more complex feature than
        reordering steps elsewhere in a task) -- so every part of a
        block's own structure moves the ENTIRE block together,
        regardless of which specific marker was clicked, the same
        "always travels together" guarantee _edit_screen_ir_group_span
        already gives a Screen IR/OCR step's own paired WaitEvent(s).

        None if step_index isn't part of a conditional block's own
        structure at all."""
        task = self._edit_loaded_task
        event_idx = self._edit_event_index_for_step(step_index)
        evt = task.events[event_idx]

        if isinstance(evt, IfEvent):
            end = _find_matching_end_if(task.events, event_idx)
            if end >= len(task.events):
                return None
            return event_idx, end
        if isinstance(evt, EndIfEvent):
            start = self._edit_matching_if_for_end_if(task.events, event_idx)
            if start is None:
                return None
            return start, event_idx
        if isinstance(evt, (ElseIfEvent, ElseEvent)):
            start = self._edit_owning_if_for_branch(task.events, event_idx)
            if start is None:
                return None
            end = _find_matching_end_if(task.events, start)
            if end >= len(task.events):
                return None
            return start, end
        return None

    def _edit_loop_group_span(self, step_index: int) -> Optional[tuple]:
        """For BOTH delete and move (see _edit_group_span_for_delete/
        _edit_group_span_for_move below) -- if step_index is either
        marker of a loop's own structure (its LoopStartEvent or
        LoopEndEvent), returns the WHOLE loop's own span, inclusive.
        Unlike a conditional block's own DELETE-specific per-branch
        granularity (see _edit_conditional_group_span), a loop has no
        separate branches to partially remove -- just one body between
        two markers -- so both operations always treat it as a single,
        indivisible unit: deleting either marker without the other
        would leave a permanently malformed structure (a LoopStartEvent
        with no matching LoopEndEvent, or vice versa), and there's
        nothing else to move independently the way conditionals have
        no elif-reordering feature (see that function's own docstring
        for the same reasoning, here applying to the WHOLE thing rather
        than just move).

        None if step_index isn't part of a loop's own structure at
        all."""
        task = self._edit_loaded_task
        event_idx = self._edit_event_index_for_step(step_index)
        evt = task.events[event_idx]

        if isinstance(evt, LoopStartEvent):
            end = _find_matching_loop_end(task.events, event_idx)
            if end >= len(task.events):
                return None
            return event_idx, end
        if isinstance(evt, LoopEndEvent):
            start = _find_matching_loop_start(task.events, event_idx)
            if start is None:
                return None
            return start, event_idx
        return None

    def _edit_group_span_for_delete(self, step_index: int) -> tuple:
        """Unified group span for DELETE -- checks conditional-block
        membership FIRST (see _edit_conditional_group_span, which is
        per-BRANCH granular for ElseIfEvent/ElseEvent -- see that
        function's own docstring for why), then loop membership (see
        _edit_loop_group_span, always whole-loop), falling back to the
        existing Wait-pairing-aware _edit_screen_ir_group_span
        otherwise. A step is never part of more than one of these --
        each marker type is its own distinct class -- so there's no
        ambiguity in checking one after another."""
        cond_span = self._edit_conditional_group_span(step_index)
        if cond_span is not None:
            return cond_span
        loop_span = self._edit_loop_group_span(step_index)
        if loop_span is not None:
            return loop_span
        return self._edit_screen_ir_group_span(step_index)

    def _edit_group_span_for_move(self, step_index: int) -> tuple:
        """Unified group span for MOVE -- checks conditional-block
        membership FIRST (see _edit_conditional_whole_block_span,
        always whole-block for every part of the structure -- see that
        function's own docstring for why), then loop membership (see
        _edit_loop_group_span, same always-whole-loop reasoning),
        falling back to the existing Wait-pairing-aware
        _edit_screen_ir_group_span otherwise."""
        cond_span = self._edit_conditional_whole_block_span(step_index)
        if cond_span is not None:
            return cond_span
        loop_span = self._edit_loop_group_span(step_index)
        if loop_span is not None:
            return loop_span
        return self._edit_screen_ir_group_span(step_index)

    def _build_overview_sequence(self, events, start: int, end: int) -> dict:
        """Builds one flat {"type": "sequence", "children": [...]}
        node from events[start:end] -- used both for the WHOLE task
        (see _build_task_overview_tree) and for a single branch's own
        body inside _build_overview_if_block below. Each child is
        either a plain {"type": "step", ...} for an ordinary event, or
        a nested {"type": "if_block", "branches": [...]} for a
        conditional block -- recursively, so a block nested inside a
        branch's own body becomes its own nested if_block node, to
        whatever depth the task actually has.

        Relies on every event's own .description already being set
        (see Task.generate_description/describe.py's own
        generate_steps, which sets it on every event as a side effect)
        -- the SAME text already shown in the Edit Task step list, so
        the overview's own labels read identically to it rather than
        risking drifting out of sync with a second, separate text-
        generation path."""
        children = []
        i = start
        while i < end:
            evt = events[i]
            if isinstance(evt, IfEvent):
                block_node, next_i = self._build_overview_if_block(events, i)
                children.append(block_node)
                i = next_i
            elif isinstance(evt, LoopStartEvent):
                loop_node, next_i = self._build_overview_loop(events, i)
                children.append(loop_node)
                i = next_i
            else:
                children.append({
                    "type": "step",
                    "stepIndex": self._edit_step_index_for_event_index(i),
                    "text": evt.description or "",
                })
                i += 1
        return {"type": "sequence", "children": children}

    def _build_overview_loop(self, events, loop_start_index: int):
        """Given the index of a LoopStartEvent, builds its own
        {"type": "loop", "label": ..., "children": [...]} node -- the
        loop's own body (everything between it and its matching
        LoopEndEvent) built via _build_overview_sequence above,
        recursively (a nested loop or if-block inside this one's own
        body becomes its own nested node, same as everywhere else in
        this tree). Returns (node, index_right_after_the_matching_
        LoopEndEvent), same contract as _build_overview_if_block."""
        label = events[loop_start_index].description or ""
        loop_end_index = _find_matching_loop_end(events, loop_start_index)
        body = self._build_overview_sequence(events, loop_start_index + 1, loop_end_index)
        return {"type": "loop", "label": label, "children": body["children"]}, loop_end_index + 1

    def _build_overview_if_block(self, events, if_index: int):
        """Given the index of an IfEvent, builds its own
        {"type": "if_block", "branches": [...]} node -- walks its own
        branches (the IF itself, any ELSE IF, and an ELSE if present),
        building each branch's own body via _build_overview_sequence
        above, using the SAME depth-tracked sibling-marker scanning as
        _edit_next_sibling_marker_index/_find_matching_end_if
        elsewhere in this module (a NESTED block inside one branch's
        own body is correctly invisible to this scan, becoming that
        branch's own nested if_block node instead of being mistaken
        for a sibling of the OUTER block being built here).

        Returns (node, index_right_after_the_matching_end_if) -- the
        second value is how the caller (_build_overview_sequence's own
        while loop) knows where to resume scanning."""
        branches = []
        branch_label = events[if_index].description or ""
        branch_content_start = if_index + 1

        depth = 0
        j = if_index + 1
        while j < len(events):
            e = events[j]
            if isinstance(e, IfEvent):
                depth += 1
            elif isinstance(e, EndIfEvent):
                if depth == 0:
                    seq = self._build_overview_sequence(events, branch_content_start, j)
                    branches.append({"label": branch_label, "children": seq["children"]})
                    return {"type": "if_block", "branches": branches}, j + 1
                depth -= 1
            elif depth == 0 and isinstance(e, (ElseIfEvent, ElseEvent)):
                seq = self._build_overview_sequence(events, branch_content_start, j)
                branches.append({"label": branch_label, "children": seq["children"]})
                branch_label = e.description or ""
                branch_content_start = j + 1
            j += 1

        # Malformed -- no matching EndIfEvent (never something this
        # app's own insertion logic produces, but a hand-edited task
        # file could have one) -- close out whatever's been gathered
        # so far and run off the end, rather than looping or raising.
        seq = self._build_overview_sequence(events, branch_content_start, len(events))
        branches.append({"label": branch_label, "children": seq["children"]})
        return {"type": "if_block", "branches": branches}, len(events)

    def _build_task_overview_tree(self, events) -> dict:
        """Builds a nested tree structure from the flat events list,
        suitable for rendering as a visual flowchart-style overview
        (see app.js's own renderTaskOverview) -- groups an if/else-if/
        else block's own branches together, with each branch's own
        body as a nested sub-sequence, unlike the flat, depth-only
        view _edit_conditional_depths gives the step list. Recursive
        to arbitrary nesting depth (see _build_overview_if_block's own
        docstring)."""
        return self._build_overview_sequence(events, 0, len(events))

    def get_edit_task_overview(self):
        """Returns the currently-loaded Edit Task as a nested tree
        (see _build_task_overview_tree) for the Overview screen's own
        flowchart-style rendering (see app.js's own
        renderTaskOverview). Read-only -- nothing here mutates the
        task; actual editing still only happens through the plain step
        list."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        if task._steps is None:
            task.generate_description()
        return {"ok": True, "tree": self._build_task_overview_tree(task.events)}

    def open_doc_window(self, section_id: str = ""):
        """Opens the documentation window (see webui_app.py's own
        open_doc_window_from_running_app), optionally deep-linked to a
        specific section -- called from any "Learn more" link
        throughout this app's own UI, now that bulky inline
        explanations have been trimmed down in favor of pointing here
        instead (see index.html for where these links live)."""
        open_doc_window_from_running_app(section_id or None)
        return {"ok": True}

    @staticmethod
    def _edit_conditional_depths(events) -> list:
        """Nesting depth for every event in the list -- 0 for anything
        outside any if/else-if/else block, incrementing by one for
        each level of block a step's own body is nested inside. A
        block's own IF/ELSE IF/ELSE/END IF markers sit at the SAME
        depth as whatever contains the block (matching how an `if`
        keyword in ordinary code isn't indented any deeper than the
        code around it -- only the code INSIDE its own body is one
        level deeper). Used to drive the Edit Task step list's own
        indentation (see app.js's own rendering).

        max(0, ...) guards against a malformed task (more END IF/ELSE
        markers than IF -- never something this app's own insertion
        logic produces, but a hand-edited file could have one) without
        going negative or crashing; it just stops indenting further,
        which is a harmless, purely cosmetic degradation. Loop nesting
        (LoopStartEvent/LoopEndEvent) shares this SAME depth counter
        with if/else-if/else blocks -- a step inside a loop that's
        itself inside an if-block indents from BOTH levels, stacking
        together visually exactly as it logically should, rather than
        each kind of block having its own independent indentation
        track."""
        depths = []
        depth = 0
        for evt in events:
            if isinstance(evt, IfEvent):
                depths.append(depth)
                depth += 1
            elif isinstance(evt, (ElseIfEvent, ElseEvent)):
                depth = max(0, depth - 1)
                depths.append(depth)
                depth += 1
            elif isinstance(evt, EndIfEvent):
                depth = max(0, depth - 1)
                depths.append(depth)
            elif isinstance(evt, LoopStartEvent):
                depths.append(depth)
                depth += 1
            elif isinstance(evt, LoopEndEvent):
                depth = max(0, depth - 1)
                depths.append(depth)
            else:
                depths.append(depth)
        return depths

    def _save_screenshot_preview(self, preview_b64: str, position: int) -> Optional[str]:
        """Decodes and saves a Screenshot step's captured preview PNG
        (see insert_special_action) under the loaded task's own folder,
        in a "previews/" subfolder alongside "image_recognition/" --
        same convention, different name since these aren't recognition
        templates. Returns the path RELATIVE to the task folder (what
        gets stored in the event's own params, and what
        edit-screenshot-preview/ media requests resolve against), or
        None if there's no task folder to save into yet (a task that
        hasn't been saved to disk at all) or the image data was
        invalid -- either way the step still gets inserted, just
        without a preview (same "degrade, don't block" pattern as
        every other optional-preview path in this app)."""
        if self._edit_loaded_task_path is None:
            return None
        try:
            import base64
            raw = base64.b64decode(preview_b64)
        except Exception:
            return None
        previews_dir = self._edit_loaded_task_path.parent / "previews"
        try:
            previews_dir.mkdir(parents=True, exist_ok=True)
            filename = f"screenshot_step_{position:04d}_{int(time.time() * 1000)}.png"
            out_path = previews_dir / filename
            out_path.write_bytes(raw)
        except OSError:
            return None
        return f"previews/{filename}"

    @staticmethod
    def _find_matching_recording_stop(events: list, start_idx: int) -> Optional[int]:
        """Index of the screen_recording_stop that matches the
        screen_recording_start at start_idx, scanning forward and
        tracking nesting depth so an intervening, already-matched
        Start/Stop pair doesn't get mistaken for THIS one's own match
        -- same "next one at the same depth" logic as
        validate_special_action_sequence, just index-aware. None if
        no matching Stop exists yet (a Start with nothing after it, or
        a hand-edited/mid-edit task)."""
        depth = 1
        for j in range(start_idx + 1, len(events)):
            evt = events[j]
            if not isinstance(evt, SpecialActionEvent):
                continue
            if evt.action_id == "screen_recording_start":
                depth += 1
            elif evt.action_id == "screen_recording_stop":
                depth -= 1
                if depth == 0:
                    return j
        return None

    @staticmethod
    def _find_matching_recording_start(events: list, stop_idx: int) -> Optional[int]:
        """The mirror of _find_matching_recording_stop -- the Start
        that matches the Stop at stop_idx, scanning backward."""
        depth = 1
        for j in range(stop_idx - 1, -1, -1):
            evt = events[j]
            if not isinstance(evt, SpecialActionEvent):
                continue
            if evt.action_id == "screen_recording_stop":
                depth += 1
            elif evt.action_id == "screen_recording_start":
                depth -= 1
                if depth == 0:
                    return j
        return None

    def _recording_info_dict(self, task, events: list, real_event_index: int, evt) -> Optional[dict]:
        """Builds the little "recording details" panel's data for a
        screen_recording_start/stop step -- see app.js's own
        renderRecordingInfo. None for every other step type.

        Fixed-duration ("Mode A") vs. action-bounded ("Mode B") isn't
        a stored flag anywhere -- it's inferred purely structurally,
        from whether the matched Start/Stop pair sit IMMEDIATELY
        adjacent in task.events (nothing else was ever inserted
        between them, which is exactly what
        insert_screen_recording_with_duration's own atomic start+stop
        insert produces, and stays true unless someone later inserts a
        step between them -- at which point it genuinely, correctly,
        becomes action-bounded, since something now runs in between).
        This keeps the whole feature purely additive at the display
        layer: no new task-JSON field, so an already-saved task with a
        manually-paired Start/Stop (from before this feature existed)
        just renders as action-bounded, which is exactly what it is."""
        if evt.action_id == "screen_recording_start":
            stop_idx = self._find_matching_recording_stop(events, real_event_index)
            params = evt.params or {}
            quality_index = params.get("qualityIndex")
            quality_label = None
            if quality_index is not None:
                try:
                    quality_label = _screen_recorder.QUALITY_PRESETS[
                        max(0, min(len(_screen_recorder.QUALITY_PRESETS) - 1, int(quality_index)))
                    ].label
                except (TypeError, ValueError, IndexError):
                    quality_label = None
            info = {
                "role": "start",
                "name": (params.get("recordingName") or "").strip() or task.name,
                "audioMode": params.get("audioMode") or "none",
                "framerate": params.get("framerate") or _screen_recorder.DEFAULT_FRAMERATE,
                "qualityLabel": quality_label,
                "saveDir": str(PLAY_RECORDINGS_DIR),
                "fixedDuration": None,
                "hasMatchingStop": stop_idx is not None,
            }
            if stop_idx is not None and stop_idx == real_event_index + 1:
                info["fixedDuration"] = round(events[stop_idx].t - evt.t, 3)
            return info
        if evt.action_id == "screen_recording_stop":
            start_idx = self._find_matching_recording_start(events, real_event_index)
            if start_idx is None:
                return {"role": "stop", "hasMatchingStart": False}
            is_fixed = start_idx == real_event_index - 1
            duration = round(evt.t - events[start_idx].t, 3) if is_fixed else None
            return {
                "role": "stop",
                "hasMatchingStart": True,
                "fixedDuration": duration,
            }
        return None

    def _edit_step_dict(self, index: int, depths: Optional[list] = None) -> dict:
        task = self._edit_loaded_task
        step = task._steps[index]
        evt = step.event
        real_event_index = self._edit_event_index_for_step(index)
        d = {
            "position": index + 1,
            "text": step.text,
            "gapBefore": round(_gap_before_event(task.events, real_event_index), 3),
            "coords": None,
            "specialActionId": evt.action_id if isinstance(evt, SpecialActionEvent) else None,
            "isSessionEnding": (isinstance(evt, SpecialActionEvent)
                                 and evt.action_id in special_actions.SESSION_ENDING_ACTIONS),
            # Relative to the task's own folder (same "image_recognition/
            # step_NNNN.png" shape _build_screen_ir_event writes) --
            # resolved into an actual loadable URL via get_media_file's
            # own "edit-screen-ir-template/" prefix (see that method),
            # not just the raw relative path, since a file:// URL isn't
            # reliably loadable by every WebView engine (see
            # LocalMediaServer's own module docstring for why the app
            # already solved this exact problem for debug-recording
            # video). None for every other step type, or if this task
            # has no path on disk to resolve it against.
            "imageRecognitionTemplateUrl": (
                self._media_url(f"edit-screen-ir-template/{evt.template}")
                if isinstance(evt, ImageRecognitionEvent) and evt.template
                and self._edit_loaded_task_path is not None else None),
            # Same treatment as imageRecognitionTemplateUrl just above,
            # for a Screenshot special-action step's own captured
            # preview image (see _save_screenshot_preview) -- None for
            # every other step type, or a screenshot step saved before
            # this feature existed (no "previewImage" in its params).
            "screenshotPreviewUrl": (
                self._media_url(f"edit-screenshot-preview/{evt.params.get('previewImage')}")
                if isinstance(evt, SpecialActionEvent) and evt.action_id == "screenshot"
                and evt.params and evt.params.get("previewImage")
                and self._edit_loaded_task_path is not None else None),
            # Detail panel for a screen_recording_start/stop step (item
            # 2/3 of the recording feature) -- see _recording_info_dict.
            # None for every other step type.
            "recordingInfo": (
                self._recording_info_dict(task, task.events, real_event_index, evt)
                if isinstance(evt, SpecialActionEvent)
                and evt.action_id in ("screen_recording_start", "screen_recording_stop")
                else None),
            # A Stop Screen Recording step's own timing is fully
            # controlled by its pairing with Start (either the fixed
            # duration, or "whenever the actions in between finish") --
            # showing an independently-editable "Wait before" field on
            # it too would be a second, conflicting way to control the
            # same thing. Hidden for Start too has no effect either way
            # (Start's own "Wait before" is meaningful and stays).
            "hideWaitBefore": (isinstance(evt, SpecialActionEvent)
                                and evt.action_id == "screen_recording_stop"),
            # Recent real-playback match scores for this exact step --
            # see match_history.py's own module docstring for the full
            # "playback only, capped, per-task-folder" scoping. []
            # (not None) for every non-Screen-IR step, or if this task
            # has no folder on disk yet to read history from, so a
            # caller never needs a separate null-check.
            "matchScoreHistory": (
                match_history.get_recent_scores(
                    self._edit_loaded_task_path.parent, real_event_index)
                if isinstance(evt, (ImageRecognitionEvent, OcrTextEvent))
                and self._edit_loaded_task_path is not None else []),
            # Drives the "this step type can't be edited directly"
            # informational note in Edit Task -- see app.js's own
            # rendering. The delay-before/delay-after feature this
            # note points people at instead is represented as
            # adjacent, independently-editable WaitEvent steps now
            # (see events.py's own WaitEvent docstring), not a field
            # on this step itself.
            "isScreenIrStep": isinstance(evt, (ImageRecognitionEvent, OcrTextEvent)),
            # Separate from isScreenIrStep above -- CaptureTextEvent
            # also can't be edited directly, but its own note (see
            # app.js's own rendering) is worded differently: no delay-
            # before/after fields exist on this event type at all (see
            # events.py's own CaptureTextEvent docstring), so
            # isScreenIrStep's own note text ("its own delay before/
            # after shows as a separate Wait step") would be actively
            # wrong if shown for this step type instead.
            "isCaptureTextStep": isinstance(evt, CaptureTextEvent),
            # None for every other step type -- see
            # edit_update_wait_duration's own docstring for the one
            # thing this value is actually editable for.
            "waitDurationMs": evt.duration_ms if isinstance(evt, WaitEvent) else None,
            # Nesting depth for indentation -- see
            # _edit_conditional_depths' own docstring for the exact
            # convention (markers sit at their CONTAINING level; only
            # body content between them is one level deeper). 0 (not
            # indented) for a task with no conditional blocks at all,
            # or for `depths` not being passed in (only the single
            # real call site in _edit_state_dict does, always with a
            # freshly-computed list matching this exact task's own
            # events -- any OTHER caller not passing one just gets
            # flat/no indentation rather than an index error).
            "conditionalDepth": (depths[real_event_index]
                                  if depths is not None and real_event_index < len(depths) else 0),
            # Which conditional-block marker type (if any) this step
            # is -- drives both indentation-adjacent styling (a
            # slightly different look for a block's own IF/ELSE IF/
            # ELSE/END IF line versus ordinary body content at the
            # same depth) and the same "can't be edited directly,
            # delete and re-insert instead" note pattern already used
            # for Screen IR/OCR/Capture Text steps (see app.js's own
            # isScreenIrStep/isCaptureTextStep rendering) -- these four
            # event types have no editable fields of their own once
            # inserted either, for the same "keep the highest-risk
            # editing surface simple" reasoning.
            "isIfEvent": isinstance(evt, IfEvent),
            "isElseIfEvent": isinstance(evt, ElseIfEvent),
            "isElseEvent": isinstance(evt, ElseEvent),
            "isEndIfEvent": isinstance(evt, EndIfEvent),
            # Same reasoning as the four flags just above, for a
            # loop's own two markers.
            "isLoopStartEvent": isinstance(evt, LoopStartEvent),
            "isLoopEndEvent": isinstance(evt, LoopEndEvent),
            # None for every step that isn't a click or a key press --
            # see edit_update_repeat_count's own docstring, and events.py's
            # own ClickEvent.repeat_count/KeyEvent.repeat_count docstrings,
            # for the full feature. `evt` here is always the PRESS half
            # of a click/key step (see this method's own "coords"
            # handling just below, which reads evt.x/evt.y the same
            # way for a click) -- the release half's own repeat_count
            # is never surfaced here, matching that field's own "only
            # the press half's value is ever consulted" documented
            # behavior.
            "repeatCount": (evt.repeat_count if isinstance(evt, (ClickEvent, KeyEvent)) else None),
        }
        if isinstance(evt, ClickEvent):
            d["coords"] = {"kind": "point", "x": evt.x, "y": evt.y}
        elif isinstance(evt, DragEvent):
            d["coords"] = {"kind": "drag", "startX": evt.start_x, "startY": evt.start_y,
                           "endX": evt.end_x, "endY": evt.end_y}
        return d

    def _edit_state_dict(self) -> dict:
        base = {
            "selectError": self._edit_select_error,
            "selectToast": self._edit_select_toast,
            "unloadToast": self._edit_unload_toast,
            "loaded": self._edit_loaded_task is not None,
            "saveError": self._edit_save_error,
            "saveToast": self._edit_save_toast,
            "insertToast": self._edit_insert_toast,
            "taskList": self._recorded_tasks_cache,
            "specialActionRecordingState": self._special_action_recording_state,
            "specialActionRecordingKind": self._special_action_recording_kind,
            "specialActionRecordingError": self._special_action_recording_error,
            "specialActionRecordingToast": self._special_action_recording_toast,
            "screenIREditState": self._screen_ir_edit_state,
            "screenIREditActive": self._screen_ir_active,
            "screenIREditError": self._screen_ir_edit_error,
            "screenIREditToast": self._screen_ir_edit_toast,
            # Static/global, not tied to whatever task (if any) is
            # currently loaded -- shown on the Start Screen Recording
            # special-action form so the person inserting one knows
            # where the resulting video will actually end up (see
            # player.py's _start_play_recording / paths.py's own
            # PLAY_RECORDINGS_DIR docstring for why this is a
            # dedicated folder, separate from a task's own debug
            # recording).
            "playRecordingsDir": str(PLAY_RECORDINGS_DIR),
        }
        if self._edit_loaded_task is None:
            return base
        task = self._edit_loaded_task
        if task._steps is None:
            task.generate_description()
        # A debug screen recording, if one was made for this task, always
        # lives at recording.mp4 right next to task.json (see
        # begin_record/stop_record) -- true for both the new
        # folder-per-task layout and, harmlessly, for an old flat .json
        # predating this feature (no sibling video ever exists there, so
        # this just naturally finds nothing, no special-casing needed).
        video_url = ""
        if self._edit_loaded_task_path is not None:
            video_path = self._edit_loaded_task_path.parent / "recording.mp4"
            if video_path.is_file():
                video_url = self._media_url("edit-video", cache_key=str(video_path.stat().st_mtime))
        depths = self._edit_conditional_depths(task.events)
        steps = [self._edit_step_dict(i, depths) for i in range(len(task._steps))]
        base.update({
            "loadedFileName": self._edit_loaded_task_path.name if self._edit_loaded_task_path else "",
            "loadedPath": str(self._edit_loaded_task_path) if self._edit_loaded_task_path else "",
            "taskName": task.name,
            "priority": task.priority,
            "allowInterrupt": task.allow_interrupt,
            "steps": steps,
            # A full, faithful serialization of the currently-loaded
            # task's raw events (not the display-level "steps" groups
            # above) -- lets app.js keep its own in-memory undo/redo
            # stack of edit-session snapshots (see edit_restore_
            # events_snapshot below, the method that plays one back)
            # without a second round-trip just to fetch one.
            "eventsSnapshot": json.dumps([e.to_dict() for e in task.events], default=str),
            "videoUrl": video_url,
            "specialActionCatalog": special_actions.catalog_for_frontend(),
            "microphones": self._microphones_cache,
            "framerateMin": _screen_recorder.MIN_FRAMERATE,
            "framerateMax": _screen_recorder.MAX_FRAMERATE,
            "framerateDefault": _screen_recorder.DEFAULT_FRAMERATE,
            "qualityLabels": [p.label for p in _screen_recorder.QUALITY_PRESETS],
            "qualityDefaultIndex": _screen_recorder.DEFAULT_QUALITY_INDEX,
            # Warn, don't block, per this feature's own design decision:
            # a session-ending action (Restart/Power Off/Sleep) anywhere
            # except literally the last step means everything after it
            # will never run -- the OS ending/suspending the session
            # *is* this app's process ending too, mid-task, with no
            # error to report (there's nothing left running to report
            # one).
            "sessionEndingWarning": any(s["isSessionEnding"] for s in steps[:-1]),
        })
        return base

    def _push_edit_state(self):
        self._push("renderEditState", self._edit_state_dict())

    def _media_url(self, name: str, cache_key: str = "") -> str:
        """Builds the actual URL a <video>/<audio> tag should use for
        an opaque media name (see get_media_file just below for what
        names are valid) -- local desktop calls get LocalMediaServer's
        own http://127.0.0.1:<port>/media/<name> (see that class's
        docstring for why that's used instead of a file:// URI), and a
        remote/network call gets a path relative to the same HTTP
        connection it's already using (see expose_api.py's do_GET/
        _serve_media). Returns "" if neither is currently reachable
        (e.g. LocalMediaServer's socket bind failed at startup) rather
        than a broken URL a <video> tag would just silently fail to
        load anyway.

        cache_key, when given, is appended as a "?v=..." query string
        -- name alone is *not* enough to tell one file apart from
        another (there's a small, fixed set of names, e.g.
        "screen-recording-video", reused across every different
        recording someone selects), and app.js's own renderDebugVideo
        only ever reassigns a <video>'s src when the URL string itself
        changes (skipping that otherwise, since reassigning restarts
        playback on every unrelated re-render). Without a cache_key
        that actually changes per selection, switching from one
        recording to a different one produced the exact same URL
        string as before, so the <video> element kept silently
        showing whatever it first loaded -- confirmed as the cause of
        this section's own "won't load a newly selected recording"
        bug. A file's own last-modified time is used for this
        (str(path) would also change per file, but a rename that
        keeps the same *content* would then look like a different
        video and restart playback for no reason -- mtime only
        changes when the actual bytes do).
        """
        query = f"?v={cache_key}" if cache_key else ""
        if self._expose_server.is_remote_call():
            return f"/media/{name}{query}"
        port = self._local_media_server.port
        if port is None:
            return ""
        return f"http://127.0.0.1:{port}/media/{name}{query}"

    def get_media_file(self, name: str) -> Optional[Path]:
        """Resolves an opaque /media/<name> request (see expose_api.py's
        do_GET/_serve_media, and LocalMediaServer for the desktop's own
        equivalent) to an actual file on disk. Deliberately keyed by a
        small fixed set of names rather than accepting any path a
        client sends -- a caller can only ever ask for one of the
        handful of things this method explicitly knows how to return,
        never an arbitrary filesystem path."""
        if name == "edit-video":
            if self._edit_loaded_task_path is None:
                return None
            video_path = self._edit_loaded_task_path.parent / "recording.mp4"
            return video_path if video_path.is_file() else None
        if name == "describe-video":
            if self._describe_loaded_task_path is None:
                return None
            video_path = self._describe_loaded_task_path.parent / "recording.mp4"
            return video_path if video_path.is_file() else None
        if name == "screen-recording-video":
            if self._screen_recording_loaded_path is None:
                return None
            return (self._screen_recording_loaded_path
                    if self._screen_recording_loaded_path.is_file() else None)
        if name.startswith("edit-screen-ir-template/"):
            return self._resolve_screen_ir_template_media(
                name, prefix="edit-screen-ir-template/", task_path=self._edit_loaded_task_path)
        if name.startswith("describe-screen-ir-template/"):
            return self._resolve_screen_ir_template_media(
                name, prefix="describe-screen-ir-template/", task_path=self._describe_loaded_task_path)
        if name.startswith("edit-screenshot-preview/"):
            # Same "resolve relative to the loaded task's own folder,
            # refuse anything that escapes it" logic as the Screen IR
            # template resolver just above -- reused as-is since a
            # screenshot preview (see _save_screenshot_preview) lives
            # under the same task folder, just in "previews/" instead
            # of "image_recognition/".
            return self._resolve_screen_ir_template_media(
                name, prefix="edit-screenshot-preview/", task_path=self._edit_loaded_task_path)
        return None

    def _resolve_screen_ir_template_media(self, name: str, prefix: str,
                                           task_path: Optional[Path]) -> Optional[Path]:
        """Shared by both the Edit Task and Describe screens' own
        "edit-screen-ir-template/"/"describe-screen-ir-template/"
        media names -- unlike the small, fixed, session-singleton
        tokens above (edit-video, describe-video, ...), a Screen IR
        template is one of potentially many files per task, so the
        rest of the path after the prefix IS the event's own
        `template` field (e.g. "image_recognition/step_0007.png" --
        see ImageRecognitionEvent's own docstring in events.py),
        resolved relative to whichever task is currently loaded in
        that screen. That value ultimately comes from client-supplied
        URL text, so it's resolved and then explicitly checked to
        still be *inside* the task folder before being handed back --
        refusing anything that escapes it (e.g. a "../../../etc/
        passwd"-style relative path) rather than trusting the request
        at face value."""
        if task_path is None:
            return None
        rel = name[len(prefix):]
        base = task_path.parent.resolve()
        try:
            candidate = (base / rel).resolve()
            candidate.relative_to(base)
        except (ValueError, OSError):
            return None
        return candidate if candidate.is_file() else None

    def list_special_actions(self):
        return special_actions.catalog_for_frontend()

    def select_screenshot_region(self):
        """Opens the drag-to-select overlay (see overlay.py) and
        returns the chosen region, or None if cancelled/timed out/
        failed for any reason -- the frontend falls back to offering
        manual coordinate entry when this comes back empty, so a
        failure here degrades gracefully rather than blocking the
        Screenshot action entirely."""
        region = _overlay.select_screen_region()
        return region if region is not None else {"cancelled": True}

    def capture_full_screenshot_preview(self):
        """Full-screen counterpart of select_screenshot_region's own
        region preview -- called when the Screenshot form's "Full
        screen" mode is chosen, so Edit Task can show a real preview
        thumbnail for that mode too (item 1 of the screenshot-preview
        feature), not just a placeholder. Returns
        {"previewPngBase64": str} on success, or {} if the capture
        failed for any reason (frontend falls back to a plain "Full
        screen" placeholder graphic)."""
        preview = _overlay.capture_full_screenshot_preview_base64()
        return {"previewPngBase64": preview} if preview else {}

    # -- Screen IR (image-recognition steps) --------------------------------
    #
    # Two different contexts share the exact same toggle hotkey and the
    # exact same underlying capture window (overlay.py's
    # open_screen_ir_window), on their own background thread so the
    # GUI/hotkey-reader threads are never blocked:
    #
    # - Live Recording: the hotkey works immediately, any time
    #   self._recording is True -- no separate "arm it" step, since the
    #   whole recording session is already the "I'm ready" signal (see
    #   _hotkey_screen_ir_toggle below). The resulting step is inserted
    #   live into self._recorder's own event stream (_save_screen_ir_step).
    # - Edit Task: mirrors Insert Mouse/Keyboard Events' own arm-then-
    #   wait shape (see begin_special_action_recording above) --
    #   picking "Insert Screen IR" only arms the hotkey
    #   (begin_screen_ir_edit_recording), giving the person time to
    #   switch to their target application first, exactly like F5/F6
    #   does for a real mouse/keyboard recording. The resulting step is
    #   spliced into the loaded task's own events list at the chosen
    #   position (_insert_screen_ir_edit_step).
    #
    # self._screen_ir_active/_screen_ir_api are shared across both --
    # only one freeze session can ever be open at a time regardless of
    # which context started it -- but a second press of the SAME
    # toggle hotkey always means "cancel whatever's currently open",
    # covering both contexts identically.

    _SCREEN_IR_EDIT_TIMEOUT_S = 60.0  # same value/reasoning as _SPECIAL_ACTION_RECORDING_TIMEOUT_S above

    def _hotkey_screen_ir_toggle(self, count=1):
        if self._screen_ir_active:
            if self._screen_ir_api is not None:
                self._screen_ir_api.cancel()
            return
        if self._recording:
            if self._recorder is None:
                return
            if self._recorder.is_paused:
                # Screen IR requires an ACTIVELY recording session to
                # start -- deliberately blocked while already manually
                # paused (confirmed as the intended design, not just
                # an oversight): Pause/Resume is already blocked while
                # Screen IR is active (see pause_resume_record's own
                # server-side guard), so blocking the reverse too keeps
                # this a genuinely "one exclusive control at a time"
                # rule in both directions -- pressing this hotkey while
                # everything visibly already says "Paused" doing
                # something at all would read as a bug even though the
                # underlying behavior (staying safely paused either
                # way) was technically fine. Same silent no-op as every
                # other "this hotkey doesn't apply right now" case
                # elsewhere in this class (e.g. Stop while not
                # recording) -- not worth a dedicated toast just for
                # this one.
                return
            # Captured right now, at the actual moment of the physical
            # key-combo press this handler is responding to -- used by
            # _run_screen_ir_worker (win or lose) to strip this same
            # combo's own keystrokes back out of the live recording's
            # raw KeyEvents, the same "the hotkey's own keystrokes
            # don't belong in the output" principle
            # recorder.py's _strip_stop_hotkey_tail already applies
            # elsewhere, generalized to an arbitrary caller-supplied
            # moment -- see Recorder.strip_keys_near.
            trigger_t = self._recorder.now()
            # Pauses the underlying recording for the whole duration of
            # the Screen IR window (see this module's own pause()/
            # resume() docstrings) -- always True from here now (the
            # is_paused check above already returned early if it
            # wasn't this call's own pause to make), kept as an
            # explicit flag anyway since _run_screen_ir_worker's own
            # finally block still reads it.
            self._screen_ir_initiated_pause = True
            self._recorder.pause()
            self._play_sound_async(_sound.play_pause_sound)
            self._screen_ir_active = True
            self._push_record_state()
            threading.Thread(target=self._run_screen_ir_worker, args=(trigger_t,), daemon=True).start()
        elif self._screen_ir_edit_state == "waiting_for_start":
            if self._screen_ir_edit_timeout_stop is not None:
                self._screen_ir_edit_timeout_stop.set()  # the "never started" timeout no longer applies
            self._screen_ir_active = True
            self._push_edit_state()
            threading.Thread(target=self._run_screen_ir_edit_worker, daemon=True).start()
        # else: idle in both contexts -- nothing armed right now, same
        # no-op-outside-the-moment-this-applies guard every other
        # hotkey handler in this class already has.

    def _cancel_active_screen_ir(self):
        """Best-effort cleanup for Stop/Cancel arriving while a Screen
        IR freeze window happens to still be open -- see stop_record/
        cancel_record's own call sites. Doesn't wait for the background
        worker to actually finish tearing the window down (that
        happens on its own thread regardless -- see
        _run_screen_ir_worker's own finally block); this just asks it
        to stop rather than leaving an orphaned freeze window on screen
        after the recording it belonged to is already gone."""
        if self._screen_ir_active and self._screen_ir_api is not None:
            try:
                self._screen_ir_api.cancel()
            except Exception:
                pass

    def _run_screen_ir_worker(self, trigger_t: float):
        def _on_started(api):
            self._screen_ir_api = api

        # Only gates whether pause()/its own sound effect fire at all
        # below (avoids re-pausing, and re-playing the pause sound, if
        # a manual pause was already active when Screen IR started) --
        # NOT used for any resume decision anymore. See the finally
        # block's own comment: Screen IR never calls resume() itself,
        # under any outcome, full stop.
        saved = {"attempted": False}

        def _on_finished(result):
            saved["attempted"] = True
            # result["mode"] is the ACTUAL, final mode chosen on Phase
            # MATCH_TYPE (see overlay.py's own open_screen_ir_window
            # post-processing and _ScreenIRApi.finish's own actual_mode
            # docstring) -- Option A means the wizard always opens the
            # same way now (this SAME worker, regardless of what the
            # person ends up choosing), so routing to the right save
            # function has to happen HERE, at save time, rather than
            # being decided by which worker/hotkey was used to open the
            # window the way it used to be split (see
            # _run_ocr_text_worker below, no longer reachable at all
            # for exactly this reason -- kept only for the OcrTextEvent
            # schema/save function it still shares with this path, not
            # as its own live entry point).
            if result.get("mode") == "ocr":
                return self._save_ocr_text_step(result)
            if result.get("mode") == "capture":
                return self._save_capture_text_step(result)
            return self._save_screen_ir_step(result)

        try:
            result = _overlay.open_screen_ir_window(
                on_started=_on_started, on_finished=_on_finished, show_resume_reminder=True,
                resume_hotkey_display=_hotkeys.format_hotkey_for_display(
                    _hotkeys.get_hotkey("record_pause_resume")),
                default_timeout_ms=self._pending_screen_ir_timeout_ms,
                default_confidence=self._pending_screen_ir_confidence,
                default_poll_interval_ms=self._pending_screen_ir_poll_ms)
        except Exception:
            result = None
        finally:
            # A None result means either "the person cancelled" or "the
            # screen could not be captured at all". Only the second is
            # an error worth showing, and before this it was shown as
            # nothing whatsoever -- see overlay.last_capture_error.
            capture_error = None
            try:
                capture_error = _overlay.last_capture_error()
            except Exception:
                capture_error = None
            if result is None and capture_error:
                # Both surfaces: the Record section's own error box
                # (which is where the person is already looking, since
                # the recording just paused) and a floating toast with
                # the longer error timeout, because they may well have
                # switched to the app they were trying to capture.
                self._record_error = capture_error
                try:
                    self._show_floating_toast(capture_error, kind="error")
                except Exception:
                    pass
                try:
                    self._log.log_instant("", "Screen IR",
                                          f"Capture failed: {capture_error}",
                                          "record")
                    self._push_log_state()
                except Exception:
                    pass
            self._screen_ir_active = False
            self._screen_ir_api = None
            # Deliberately NEVER calls Recorder.resume() here, under
            # ANY outcome -- cancelled, saved, or failed. Resuming is
            # always a manual, deliberate action from here on (the
            # Pause/Resume hotkey, whose own display string the
            # confirmation screen's reminder above already shows) --
            # never something this method decides on the person's
            # behalf, even for the "nothing happened, just Esc" case
            # that used to auto-resume. The Record section's own
            # status text (see _record_state_dict's own "Paused."
            # statusText) is what keeps this visible in the meantime.
            self._screen_ir_initiated_pause = False
            self._push_record_state()

        if self._recorder is not None:
            # Strip the toggle hotkey's own keystrokes regardless of
            # whether a step actually got recorded -- pressing it at
            # all is what needs hiding from the output, not just a
            # successful capture. The modifier names here are every
            # variant recorder.py's own _MODIFIER_CANONICAL recognizes
            # (ctrl_l/ctrl_r/ctrl, not just a bare "ctrl") -- confirmed
            # as a real, not just theoretical, gap: pynput records a
            # HELD modifier's own KeyEvent under whichever specific
            # variant it actually reports (typically the left-side one
            # on Windows, e.g. "ctrl_l"), never the bare canonical name
            # this call used to check for alone -- meaning the
            # modifiers were silently never actually being stripped at
            # all, only the trigger letter was.
            try:
                # margin_after is NOT the fixed, short default here --
                # deliberately computed from the ACTUAL elapsed time
                # this Screen IR session just took (trigger_t to now),
                # plus a small buffer for the release lagging slightly
                # behind the window visually closing. Confirmed as a
                # real, reported bug otherwise, not just a theoretical
                # edge case: the fixed 2-second default this call used
                # to rely on has no relationship at all to how long a
                # person actually spends configuring a step -- region
                # selection, registering clicks, confirming outcome
                # conditions can easily take much longer than that,
                # meaning the hotkey's own RELEASE (which only happens
                # once they finally let go of the keys, after closing
                # this window) would land well outside a 2-second
                # window and never get stripped at all -- while the
                # PRESS, right at trigger_t, still would. The result:
                # an orphaned "Released Alt+Ctrl+<key>" with no
                # matching press ever appearing in the saved recording,
                # confirmed directly from a real Describe output. Worse
                # than a cosmetic leftover: during PLAYBACK, that
                # un-stripped release still runs, and more importantly
                # so does every ordinary modifier press that also
                # escaped stripping for the same reason -- holding
                # Ctrl/Alt/Shift down, unreleased, for the entire
                # span this step took to configure, is exactly the
                # kind of window in which some OTHER key pressed by a
                # later step (or the person's own hands, if they touch
                # the keyboard mid-playback) can combine with those
                # still-held modifiers into a completely unintended
                # shortcut -- a concrete, mechanical way synthetic
                # keyboard replay alone, not any single feature, can
                # trigger something neither this app nor the recorded
                # task ever asked for.
                self._recorder.strip_keys_near(
                    trigger_t, set(_MODIFIER_CANONICAL.keys()) | {_hotkeys.final_key_char(
                        _hotkeys.get_hotkey("screen_ir_toggle"))},
                    margin_after=max(2.0, self._recorder.now() - trigger_t + 2.0))
            except Exception:
                pass
        # The actual save already happened inside _on_finished above,
        # while the window was still open -- nothing left to do here.

    def _next_screen_ir_filename(self, ir_dir: Path) -> str:
        """Picks a step_NNNN.png filename that doesn't collide with
        anything already in ir_dir -- unlike the live-Recording path
        (_screen_ir_step_counter, reset fresh at the start of every
        recording session, safe because that folder is brand new too),
        an Edit-Task insertion targets an ALREADY-SAVED task whose
        image_recognition/ folder may already hold template PNGs from
        the original recording (or earlier edits), so the next
        filename has to be discovered by actually looking, not
        assumed from a counter that has no relationship to this task's
        real history."""
        existing = 0
        if ir_dir.is_dir():
            for p in ir_dir.glob("step_*.png"):
                try:
                    existing = max(existing, int(p.stem.split("_")[-1]))
                except ValueError:
                    continue
        return f"step_{existing + 1:04d}.png"

    def _wrap_screen_ir_event_with_paired_waits(self, event) -> list:
        """Returns the list of events (1-3) to actually insert/save for
        one freshly-built Screen IR/OCR step -- the event itself,
        optionally preceded/followed by a standalone WaitEvent for
        whatever delay_before_ms/delay_after_ms it was built with (see
        events.py's own WaitEvent docstring for the full feature: a
        real, visible, ms-precision step in the task file, instead of
        an invisible number tucked inside this event's own data).

        `event`'s own delay_before_ms/delay_after_ms are ZEROED here,
        on the SAME event object, once extracted into their own
        WaitEvent(s) -- critical, not cosmetic: player.py's own
        _run_image_recognition_event/_run_ocr_text_event still honor
        those two fields directly (see each method's own delay_before_
        ms/delay_after_ms handling) purely for backward compatibility
        with an OLDER task that has them populated the old way (before
        this feature existed) -- leaving them non-zero here as well
        would apply the same delay TWICE on every future playback of
        THIS freshly-saved step (once via the new adjacent WaitEvent,
        once via the still-present field). A step with delay_before_ms
        == 0 and no adjacent WaitEvent-before is indistinguishable
        from -- and behaves identically to -- one that never had a
        delay at all, which is exactly the point.

        A 0-ms delay is never wrapped in a WaitEvent (see WaitEvent's
        own docstring: this app never generates a 0-duration one)."""
        events = []
        if event.delay_before_ms > 0:
            events.append(WaitEvent(duration_ms=event.delay_before_ms))
        event.delay_before_ms = 0
        after_ms = event.delay_after_ms
        event.delay_after_ms = 0
        events.append(event)
        if after_ms > 0:
            events.append(WaitEvent(duration_ms=after_ms))
        return events

    def _build_screen_ir_event(self, filename: str, result: dict, extra_template_filenames=None) -> "ImageRecognitionEvent":
        region = list(result["region"])
        desktop_size = list(result["recorded_desktop_size"])
        # "Use relative (%) coordinates" (see screen_ir_window.html's
        # own checkbox next to the region display, and events.py's own
        # region_mode/region_to_relative docstrings) -- converts the
        # recorded absolute-pixel region into percentages of THIS
        # recording's own desktop size once, up front, rather than
        # storing raw pixels and converting on every future playback;
        # region_to_relative is a no-op passthrough (returns region
        # unchanged) if this wasn't requested.
        region_mode = result.get("region_mode") or "pixels"
        if region_mode == "relative":
            region = region_to_relative(region, desktop_size)
        return ImageRecognitionEvent(
            template=f"image_recognition/{filename}",
            template_source=result.get("template_source") or "screenshot",
            region=region,
            region_mode=region_mode,
            recorded_desktop_size=desktop_size,
            primary_actions=[ImageRecognitionAction(**a) for a in result["primary_actions"]],
            fallback_actions=[ImageRecognitionAction(**a) for a in result["fallback_actions"]],
            confidence=result.get("confidence") or self._pending_screen_ir_confidence,
            timeout_ms=result.get("outcome_timeout_ms") or self._pending_screen_ir_timeout_ms,
            poll_interval_ms=result.get("poll_interval_ms") or self._pending_screen_ir_poll_ms,
            on_found=result.get("on_found") or "continue",
            on_not_found=result.get("on_not_found") or "continue",
            # "Scroll x/y until found" -- see events.py's own
            # ImageRecognitionEvent.scroll_point docstring. None
            # unless Step 3 actually registered a point -- the sole
            # flag for whether this whole feature applies to this
            # step at all.
            scroll_point=list(result["scroll_point"]) if result.get("scroll_point") else None,
            scroll_directions=[ScrollDirectionConfig(**sd) for sd in result.get("scroll_directions") or []],
            # Step 7 (the final step, both modes) -- see events.py's
            # own delay_before_ms/delay_after_ms docstring. 0 (the
            # default here and there) is a complete no-op at playback
            # time, so a step that never touches this field behaves
            # exactly as it always did.
            delay_before_ms=result.get("delay_before_ms") or 0,
            delay_after_ms=result.get("delay_after_ms") or 0,
            # "Which occurrence" and "one more, gentler try" -- see
            # events.py's own match_mode/match_index/
            # relaxed_confidence_delta docstring.
            match_mode=result.get("match_mode") or "best",
            match_index=result.get("match_index") or 1,
            relaxed_confidence_delta=result.get("relaxed_confidence_delta") or 0.0,
            # "Try image A, then B, then C" -- see events.py's own
            # extra_templates docstring. Already-saved, task-relative
            # filenames by this point (see _save_screen_ir_step, which
            # actually copies each picked file into the task's own
            # image_recognition/ folder before this constructor runs) --
            # empty list (the default) for every step that never used
            # this, same as every already-recorded task.
            extra_templates=extra_template_filenames or [],
            # See events.py's own ImageRecognitionEvent.grayscale
            # docstring.
            grayscale=bool(result.get("grayscale")),
            # See events.py's own
            # ImageRecognitionEvent.try_wide_dpi_range docstring.
            # bool(result.get(...)) here is safe for this field
            # specifically (unlike optimize_for_ui_text over on
            # OcrTextEvent, which needs the explicit
            # dict.get(key, True) treatment instead) because this
            # field's own default is False -- a missing key and an
            # explicit False both correctly collapse to the same
            # bool(None) == bool(False) == False result either way.
            try_wide_dpi_range=bool(result.get("try_wide_dpi_range")),
            # Same bool(result.get(...)) reasoning as try_wide_dpi_range
            # immediately above -- see events.py's own
            # ImageRecognitionEvent.try_rotation_tolerance docstring.
            try_rotation_tolerance=bool(result.get("try_rotation_tolerance")),
            # Same bool(result.get(...)) reasoning as try_wide_dpi_range
            # above -- see events.py's own
            # ImageRecognitionEvent.try_feature_matching_fallback
            # docstring.
            try_feature_matching_fallback=bool(result.get("try_feature_matching_fallback")),
            # Same reasoning again -- see events.py's own
            # ImageRecognitionEvent.try_edge_matching_fallback
            # docstring.
            try_edge_matching_fallback=bool(result.get("try_edge_matching_fallback")),
            # Same bool(result.get(...)) reasoning as try_wide_dpi_range
            # above -- see events.py's own
            # ImageRecognitionEvent.remember_location/
            # auto_learn_location docstrings. known_location is
            # deliberately NOT set here at all -- it always starts
            # empty for a freshly-recorded step (meaning "use region
            # above"), only ever populated later, in memory, by a real
            # playback run.
            remember_location=bool(result.get("remember_location")),
            auto_learn_location=bool(result.get("auto_learn_location")),
            # Same bool(result.get(...)) reasoning again -- see
            # events.py's own ImageRecognitionEvent.persist_location
            # docstring.
            persist_location=bool(result.get("persist_location")),
        )

    def _save_screen_ir_step(self, result: dict) -> bool:
        """Turns one overlay.open_screen_ir_window() result into a
        saved template PNG (under the in-progress task's own folder --
        see begin_record's own task-folder docstring for why every
        recording gets one up front) plus one ImageRecognitionEvent
        appended live to the recording in progress. Returns whether it
        actually succeeded -- see _run_screen_ir_worker's own
        on_finished callback, which is what this return value now
        drives the save-result confirmation screen from (see
        overlay.py's open_screen_ir_window docstring for why that
        screen exists at all)."""
        if self._pending_task_dir is None or self._recorder is None:
            return False
        if _outcome_choices_need_static_location(result):
            # Rejected before any file I/O -- a bad save shouldn't
            # still leave a template PNG behind on disk.
            return False
        ir_dir = self._pending_task_dir / "image_recognition"
        try:
            ir_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False

        n = self._screen_ir_step_counter
        self._screen_ir_step_counter += 1
        filename = f"step_{n:04d}.png"
        try:
            result["template_image"].save(ir_dir / filename)
        except Exception:
            return False

        # "Try image A, then B, then C" -- each extra file the person
        # picked (see overlay.py's own pick_extra_template_images) is a
        # raw filesystem path at this point, somewhere else on disk
        # entirely, not yet part of this task -- copy each one into
        # THIS task's own image_recognition/ folder (same as the
        # primary template just above), so the task stays a single,
        # self-contained, movable folder, same as every other
        # recorded asset already works. One bad file among several
        # (deleted/moved since it was picked, say) is skipped rather
        # than failing the whole step's own save over it -- the
        # primary template and any other extras that DID copy
        # successfully are still worth keeping.
        extra_template_filenames = []
        for i, raw_path in enumerate(result.get("extra_template_paths") or []):
            try:
                from PIL import Image
                extra_filename = f"step_{n:04d}_extra_{i}.png"
                with Image.open(raw_path) as extra_img:
                    extra_img.save(ir_dir / extra_filename)
                extra_template_filenames.append(f"image_recognition/{extra_filename}")
            except Exception:
                continue

        event = self._build_screen_ir_event(filename, result, extra_template_filenames)
        for e in self._wrap_screen_ir_event_with_paired_waits(event):
            self._recorder.insert_event(e)
        return True

    def _build_capture_text_event(self, result: dict) -> "CaptureTextEvent":
        """Turns one overlay.open_screen_ir_window() "capture" result
        into a CaptureTextEvent -- see that class' own docstring
        (events.py) for the full feature. Deliberately much simpler
        than _build_screen_ir_event/_build_ocr_text_event: no template
        image, no primary/fallback actions, no outcome conditions, no
        match_mode/confidence/timeout, no delay_before_ms/
        delay_after_ms (see events.py's own CaptureTextEvent docstring
        -- this is a v1 scope choice, not a permanent omission; the
        same paired-WaitEvent pattern _wrap_screen_ir_event_with_
        paired_waits already gives ImageRecognitionEvent/OcrTextEvent
        could extend to this step type too, in a later pass, if a
        real need for it shows up)."""
        return CaptureTextEvent(
            region=result["region"],
            variable_name=(result.get("variable_name") or "").strip(),
            recorded_desktop_size=result.get("recorded_desktop_size") or [],
        )

    def _save_capture_text_step(self, result: dict) -> bool:
        """Turns one "capture" result into a CaptureTextEvent appended
        live to the recording in progress -- the capture-mode sibling
        of _save_screen_ir_step/_save_ocr_text_step just above. No
        file I/O at all (unlike those two): nothing to save to disk,
        just an event to append."""
        if self._pending_task_dir is None or self._recorder is None:
            return False
        event = self._build_capture_text_event(result)
        if not event.variable_name:
            # Client-side (screen_ir_window.html's own
            # validateCaptureVariableName) already refuses to reach
            # here with an empty name -- this is defense in depth for
            # a direct/malformed call, same reasoning as every other
            # "shouldn't normally happen" guard in this file.
            return False
        self._recorder.insert_event(event)
        return True

    # -- OCR Text (live Recording only, no Edit Task insertion yet) ----------

    def _hotkey_ocr_text_toggle(self, count=1):
        """Mirrors _hotkey_screen_ir_toggle's own live-Recording branch
        exactly (see that method's own comments for the fuller
        reasoning behind each check, which all apply identically
        here) -- deliberately reuses the SAME self._screen_ir_active/
        self._screen_ir_api/self._screen_ir_initiated_pause state
        rather than separate OCR-specific flags, since both hotkeys
        share the exact same underlying freeze-and-select window (see
        overlay.py's own open_screen_ir_window, its mode parameter) --
        there is only ever one such session possible at a time
        regardless of which hotkey started it, so a single set of
        flags is the correct model, not two that could drift out of
        sync with each other. This also means EITHER hotkey cancels
        whatever's currently running, Screen IR or OCR Text alike --
        a deliberate, not accidental, consequence of sharing state
        this way.

        No Edit Task insertion branch (unlike screen_ir_toggle's own
        elif) -- OCR Text is Recording-only for now."""
        # OCR Text is disabled entirely for now (removed from the
        # Record screen's own UI too -- see index.html's own
        # record-opt-ocr, no longer offered as a choice there) --
        # guarded HERE, not just by hiding that UI checkbox, since
        # this hotkey itself has no per-session "was OCR opted into"
        # flag of its own to check otherwise: someone pressing the
        # raw hotkey combo directly, with no UI checkbox involved at
        # all, would otherwise still be able to start a session this
        # method's own docstring already says is meant to require
        # opting in for. A silent no-op, not an error toast -- the
        # hotkey itself is still bound/customizable (see
        # hotkeys.py's own ACTIONS), it just does nothing right now.
        return
        if self._screen_ir_active:
            if self._screen_ir_api is not None:
                self._screen_ir_api.cancel()
            return
        if not self._recording:
            return
        if self._recorder is None:
            return
        if self._recorder.is_paused:
            return
        trigger_t = self._recorder.now()
        self._screen_ir_initiated_pause = True
        self._recorder.pause()
        self._play_sound_async(_sound.play_pause_sound)
        self._screen_ir_active = True
        self._push_record_state()
        threading.Thread(target=self._run_ocr_text_worker, args=(trigger_t,), daemon=True).start()

    def _run_ocr_text_worker(self, trigger_t: float):
        """Mirrors _run_screen_ir_worker exactly (see that method's own
        comments) -- the only real difference is which overlay.py mode
        gets requested and which save function on_finished calls."""
        saved = {"attempted": False}

        def _on_started(api):
            self._screen_ir_api = api

        def _on_finished(result):
            saved["attempted"] = True
            return self._save_ocr_text_step(result)

        try:
            result = _overlay.open_screen_ir_window(
                on_started=_on_started, on_finished=_on_finished, show_resume_reminder=True,
                resume_hotkey_display=_hotkeys.format_hotkey_for_display(
                    _hotkeys.get_hotkey("record_pause_resume")),
                mode="ocr", default_timeout_ms=self._pending_ocr_timeout_ms,
                default_confidence=self._pending_ocr_confidence,
                default_poll_interval_ms=self._pending_ocr_poll_ms)
        except Exception:
            result = None
        finally:
            self._screen_ir_active = False
            self._screen_ir_api = None
            self._screen_ir_initiated_pause = False
            self._push_record_state()

        if self._recorder is not None:
            try:
                # No longer strips a key for ocr_text_toggle specifically
                # -- that hotkey no longer exists at all (see hotkeys.py's
                # own ACTIONS list, and this whole worker's own docstring:
                # unreachable now regardless). Still strips the bare
                # modifiers themselves, same as before, in case this ever
                # runs some other way.
                self._recorder.strip_keys_near(
                    trigger_t, set(_MODIFIER_CANONICAL.keys()),
                    margin_after=max(2.0, self._recorder.now() - trigger_t + 2.0))
            except Exception:
                pass
        # The actual save already happened inside _on_finished above,
        # while the window was still open -- nothing left to do here.

    def _build_ocr_text_event(self, result: dict) -> "OcrTextEvent":
        return OcrTextEvent(
            target_text=result.get("target_text", ""),
            region=list(result["region"]),
            recorded_desktop_size=list(result["recorded_desktop_size"]),
            primary_actions=[ImageRecognitionAction(**a) for a in result["primary_actions"]],
            fallback_actions=[ImageRecognitionAction(**a) for a in result["fallback_actions"]],
            confidence=result.get("confidence") or self._pending_ocr_confidence,
            timeout_ms=result.get("outcome_timeout_ms") or self._pending_ocr_timeout_ms,
            poll_interval_ms=result.get("poll_interval_ms") or self._pending_ocr_poll_ms,
            on_found=result.get("on_found") or "continue",
            on_not_found=result.get("on_not_found") or "continue",
            # Same "scroll x/y until found" feature as
            # _build_screen_ir_event's own identical fields -- see that
            # method's own comment.
            scroll_point=list(result["scroll_point"]) if result.get("scroll_point") else None,
            scroll_directions=[ScrollDirectionConfig(**sd) for sd in result.get("scroll_directions") or []],
            # Step 7 (the final step, both modes) -- see events.py's
            # own delay_before_ms/delay_after_ms docstring. 0 (the
            # default here and there) is a complete no-op at playback
            # time, so a step that never touches this field behaves
            # exactly as it always did.
            delay_before_ms=result.get("delay_before_ms") or 0,
            delay_after_ms=result.get("delay_after_ms") or 0,
            match_mode=result.get("match_mode") or "best",
            match_index=result.get("match_index") or 1,
            relaxed_confidence_delta=result.get("relaxed_confidence_delta") or 0.0,
            # dict.get(..., True) here, deliberately NOT the same
            # `result.get(...) or <default>` pattern several fields
            # above use -- this is a bool, and False is a real,
            # meaningful, intentionally-chosen value (see this field's
            # own docstring on OcrTextEvent) that `or True` would
            # silently clobber back to True. Only a genuinely MISSING
            # key (a JS build old enough to predate this field) should
            # fall back to the default.
            optimize_for_ui_text=result.get("optimize_ocr_for_ui_text", True),
        )

    def _save_ocr_text_step(self, result: dict) -> bool:
        """Simpler than _save_screen_ir_step -- no template PNG to
        write to disk (the target is a plain text string, already
        resolved client-side -- see screen_ir_window.html's own
        finalizeAndSave), just one OcrTextEvent appended live to the
        recording in progress. Still returns whether it succeeded, for
        the same save-result confirmation screen reasoning as the
        Screen IR version."""
        if self._recorder is None:
            return False
        if not (result.get("target_text") or "").strip():
            # A blank target would search for nothing and always
            # "match" the first word tesseract happens to see --
            # genuinely not a usable step, not just an edge case to
            # shrug off. screen_ir_window.html's own Phase TEXT already
            # blocks Enter with an empty field for the same reason;
            # this is the server-side half of that same guarantee, for
            # anything that reaches here some other way.
            return False
        if _outcome_choices_need_static_location(result):
            return False
        event = self._build_ocr_text_event(result)
        for e in self._wrap_screen_ir_event_with_paired_waits(event):
            self._recorder.insert_event(e)
        return True

    # -- Screen IR insertion from Edit Task ----------------------------------

    def begin_screen_ir_edit_recording(self, position: int):
        """Arms the Screen IR toggle hotkey to capture a new step and
        splice it into the currently-loaded Edit Task task at
        `position` once it's done -- called from Edit Task's own
        "Insert Screen IR" button. Doesn't freeze anything itself: this
        only moves the state machine from "idle" to "waiting_for_start"
        and arms a timeout in case the hotkey never actually gets
        pressed, exactly mirroring begin_special_action_recording
        above (see that method's own docstring for the fuller
        reasoning -- the same "give the person time to switch to their
        target application first" need applies here too)."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._edit_loaded_task is None:
            return {"ok": False, "error": "No task loaded in Edit Task."}
        if self._edit_loaded_task_path is None:
            # A Screen IR step needs somewhere real on disk to save its
            # template PNG relative to -- see _insert_screen_ir_edit_step.
            # Every task reachable from Edit Task's own picker already
            # has a path; this is only a safety net, not an expected
            # path in normal use.
            return {"ok": False, "error": "This task has no saved location on disk yet."}
        if self._screen_ir_edit_state != "idle" or self._screen_ir_active:
            return {"ok": False, "error": "Already waiting on a Screen IR capture."}

        steps = self._edit_loaded_task._steps or []
        self._screen_ir_edit_position = max(0, min(len(steps), int(position)))
        self._screen_ir_edit_state = "waiting_for_start"
        self._screen_ir_edit_error = ""
        self._screen_ir_edit_toast = ""

        self._screen_ir_edit_timeout_stop = threading.Event()
        threading.Thread(
            target=self._screen_ir_edit_timeout_watcher,
            args=(self._screen_ir_edit_timeout_stop,),
            daemon=True,
        ).start()

        self._push_edit_state()
        return {"ok": True}

    def _screen_ir_edit_timeout_watcher(self, stop_event: threading.Event):
        if stop_event.wait(self._SCREEN_IR_EDIT_TIMEOUT_S):
            return  # stopped early -- the toggle hotkey already resolved this one
        if self._screen_ir_edit_state != "waiting_for_start":
            return  # resolved in the brief window between the wait() and this check
        self._screen_ir_edit_state = "idle"
        self._screen_ir_edit_position = None
        self._screen_ir_edit_error = (
            "Timed out waiting for the Screen IR hotkey -- nothing was inserted.")
        self._push_edit_state()
        self._clear_toast_soon("_screen_ir_edit_error")

    def cancel_screen_ir_edit_recording(self):
        """Edit Task's own Cancel button/action for this flow -- valid
        (and a no-op-safe call) whether still waiting for the hotkey,
        or already mid-capture with the freeze window open."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._screen_ir_edit_timeout_stop is not None:
            self._screen_ir_edit_timeout_stop.set()
        if self._screen_ir_active and self._screen_ir_api is not None:
            try:
                self._screen_ir_api.cancel()
            except Exception:
                pass
        self._screen_ir_edit_state = "idle"
        self._screen_ir_edit_position = None
        self._screen_ir_edit_error = ""
        self._screen_ir_edit_toast = "Cancelled."
        self._push_edit_state()
        self._clear_toast_soon("_screen_ir_edit_toast")
        return {"ok": True}

    def _run_screen_ir_edit_worker(self):
        # Captured up front, before the freeze window (and however
        # long the person spends walking through it) even opens --
        # this worker's own finally block below always resets
        # self._screen_ir_edit_position back to None, so the value
        # this step actually gets inserted at has to be read here,
        # not after the capture returns.
        position = self._screen_ir_edit_position

        def _on_started(api):
            self._screen_ir_api = api

        def _on_finished(result):
            if position is None:
                return False
            return self._insert_screen_ir_edit_step(position, result)

        try:
            result = _overlay.open_screen_ir_window(
                on_started=_on_started, on_finished=_on_finished, show_resume_reminder=False,
                default_confidence=self._pending_screen_ir_confidence,
                default_poll_interval_ms=self._pending_screen_ir_poll_ms)
        except Exception:
            result = None
        finally:
            self._screen_ir_active = False
            self._screen_ir_api = None
            self._screen_ir_edit_state = "idle"
            self._screen_ir_edit_position = None

        if result is None:
            self._screen_ir_edit_error = "Cancelled -- nothing was inserted."
            self._push_edit_state()
            self._clear_toast_soon("_screen_ir_edit_error")
        else:
            self._push_edit_state()
        # The actual insertion (success or failure, with its own error/
        # toast messaging) already happened inside _on_finished above,
        # while the window was still open -- see _insert_screen_ir_edit_step.

    def _insert_screen_ir_edit_step(self, position: int, result: dict) -> bool:
        """Saves the template PNG under this task's own (already-on-
        disk -- see begin_screen_ir_edit_recording's own path check)
        folder, then splices the new event into task.events at
        `position` -- an instantaneous marker event, not a real-time-
        spanning run, so this follows insert_special_action's own
        single-timestamp insertion shape (see that method) rather than
        _insert_recorded_events' elapsed-run rebasing, which doesn't
        apply here. Returns whether it actually succeeded -- see
        _run_screen_ir_edit_worker's own on_finished callback, which is
        what this return value now drives the save-result confirmation
        screen from (see overlay.py's open_screen_ir_window docstring
        for why that screen exists at all).

        Branches on result["mode"] (the ACTUAL, final choice made on
        Phase MATCH_TYPE -- see _run_screen_ir_worker's own on_finished
        for the fuller "why not assume image mode" reasoning, identical
        here): an OCR-mode result has no "template_image" key at all
        (there's no template to save -- see overlay.py's own
        open_screen_ir_window post-processing), so unconditionally
        saving one the way an earlier version of this always did would
        have raised outright the first time someone actually chose
        "Match by text" from Edit Task's own "Insert Screen IR" button."""
        task = self._edit_loaded_task
        if task is None or self._edit_loaded_task_path is None:
            return False

        if result.get("mode") == "ocr":
            if not (result.get("target_text") or "").strip():
                return False
            event = self._build_ocr_text_event(result)
        elif result.get("mode") == "capture":
            # No template/target_text to resolve, no delay_before_ms/
            # delay_after_ms fields at all on CaptureTextEvent (see
            # events.py's own docstring -- a deliberate v1 scope
            # choice, not a permanent omission) -- the SHARED
            # placement/insertion logic below still applies, but the
            # paired-WaitEvent wrapping just past it does NOT (see
            # this branch's own use of events_to_insert below): that
            # wrapper unconditionally reads event.delay_before_ms/
            # delay_after_ms, which this event type simply doesn't
            # have.
            if not (result.get("variable_name") or "").strip():
                return False
            event = self._build_capture_text_event(result)
        else:
            ir_dir = self._edit_loaded_task_path.parent / "image_recognition"
            try:
                ir_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                self._screen_ir_edit_error = f"Could not create the image_recognition folder: {e}"
                self._push_edit_state()
                self._clear_toast_soon("_screen_ir_edit_error")
                return False

            filename = self._next_screen_ir_filename(ir_dir)
            try:
                result["template_image"].save(ir_dir / filename)
            except Exception as e:
                self._screen_ir_edit_error = f"Could not save the template image: {e}"
                self._push_edit_state()
                self._clear_toast_soon("_screen_ir_edit_error")
                return False

            # "Try image A, then B, then C" -- same copy-into-this-task's-
            # own-folder logic as _save_screen_ir_step's own identical
            # block (see that method's own comment for the fuller "why").
            extra_template_filenames = []
            for i, raw_path in enumerate(result.get("extra_template_paths") or []):
                try:
                    from PIL import Image
                    extra_filename = f"{filename.rsplit('.', 1)[0]}_extra_{i}.png"
                    with Image.open(raw_path) as extra_img:
                        extra_img.save(ir_dir / extra_filename)
                    extra_template_filenames.append(f"image_recognition/{extra_filename}")
                except Exception:
                    continue

            event = self._build_screen_ir_event(filename, result, extra_template_filenames)

        steps = task._steps or []
        position = max(0, min(len(steps), position))
        # Same placement convention as insert_special_action -- see
        # that method's own comment on new_t: matches the event it's
        # inserted immediately before (or half a second past the last
        # event if appended at the very end).
        if position < len(steps):
            insert_idx = self._edit_event_index_for_step(position)
            event.t = task.events[insert_idx].t
        else:
            insert_idx = len(task.events)
            event.t = (task.events[-1].t + 0.5) if task.events else 0.0

        # Same "insert several events together as one atomic group"
        # shape as insert_screen_recording_with_duration's own
        # start+stop pair (see that method's own docstring) -- up to
        # three events land together here, not just one: an optional
        # WaitEvent (delay_before_ms), the Screen IR/OCR event itself,
        # and an optional WaitEvent (delay_after_ms) -- see
        # _wrap_screen_ir_event_with_paired_waits's own docstring for
        # the full feature. All three share this exact same timestamp
        # -- they're not independently-timed real actions, they're one
        # deliberately-inserted step's own pieces, landing together at
        # one position; task.generate_description()'s own gap display
        # reads consecutive events' OWN .t difference for spacing, not
        # absolute position, so equal timestamps here just means "no
        # gap shown between these", which is correct for a group that
        # was never apart to begin with.
        events_to_insert = [event] if result.get("mode") == "capture" else (
            self._wrap_screen_ir_event_with_paired_waits(event))
        for e in events_to_insert:
            e.t = event.t
        task.events[insert_idx:insert_idx] = events_to_insert
        task.generate_description()
        self._edit_save_error = ""
        position_phrase = "at the very beginning" if position == 0 else f"after step {position}"
        step_kind = {"ocr": "an OCR text", "capture": "a Capture Text"}.get(
            result.get("mode"), "a Screen IR")
        self._screen_ir_edit_toast = f"Successfully inserted {step_kind} step {position_phrase}."
        self._push_edit_state()
        self._clear_toast_soon("_screen_ir_edit_toast")
        return True

    # -- Insert Mouse/Keyboard Events (F5/F6-driven real recording) --------

    # Only the "never even pressed the start hotkey" case times out
    # (see this class's own answer on this exact question) -- an
    # actual in-progress recording, once started, waits for F5/F6 for
    # as long as it takes; someone doing a genuinely long sequence of
    # clicks/keystrokes shouldn't get cut off mid-action just because
    # it ran past an arbitrary clock.
    _SPECIAL_ACTION_RECORDING_TIMEOUT_S = 60.0

    _MOUSE_EVENT_TYPES = (ClickEvent, DragEvent, ScrollEvent, MoveEvent)
    _KEYBOARD_EVENT_TYPES = (KeyEvent, TypedTextEvent)

    def begin_special_action_recording(self, kind: str, position: int):
        """Arms the F5/F6 hotkeys (or whatever they've been customized
        to -- see hotkeys.ACTIONS) to record a real mouse or keyboard
        action and splice it into the currently-loaded Edit Task task
        at `position` once it's done -- called right after the
        confirmation dialog in Edit Task's "Insert a special action"
        catalog (Mouse Events / Keyboard Events; a mouse-events
        recording captures clicks, drags, AND scrolling -- there's no
        separate scroll-only kind anymore, see events.py's own
        ScrollEvent docstring). Doesn't record anything itself: this
        only moves the state machine from "idle" to "waiting_for_start"
        and arms a timeout in case the start hotkey never actually
        gets pressed -- see _special_action_recording_timeout_watcher,
        and _hotkey_special_action_toggle for what actually starts
        recording once F5 (or its customized equivalent) arrives.
        """
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._edit_loaded_task is None:
            return {"ok": False, "error": "No task loaded in Edit Task."}
        if kind not in ("mouse", "keyboard"):
            return {"ok": False, "error": f"Unknown recording kind: {kind!r}."}
        if self._special_action_recording_state != "idle":
            return {"ok": False, "error": "Already waiting on a Mouse/Keyboard Events recording."}

        steps = self._edit_loaded_task._steps or []
        self._special_action_recording_kind = kind
        self._special_action_recording_position = max(0, min(len(steps), int(position)))
        self._special_action_recording_state = "waiting_for_start"
        self._special_action_recording_error = ""
        self._special_action_recording_toast = ""

        self._special_action_recording_timeout_stop = threading.Event()
        threading.Thread(
            target=self._special_action_recording_timeout_watcher,
            args=(self._special_action_recording_timeout_stop,),
            daemon=True,
        ).start()

        self._push_edit_state()
        return {"ok": True}

    def _special_action_recording_timeout_watcher(self, stop_event: threading.Event):
        if stop_event.wait(self._SPECIAL_ACTION_RECORDING_TIMEOUT_S):
            return  # stopped early -- F5 or F6 already resolved this one
        if self._special_action_recording_state != "waiting_for_start":
            return  # resolved in the brief window between the wait() and this check
        self._special_action_recording_state = "idle"
        self._special_action_recording_kind = None
        self._special_action_recording_position = None
        self._special_action_recording_error = (
            "Timed out waiting for the start hotkey -- nothing was recorded.")
        self._push_edit_state()
        self._clear_toast_soon("_special_action_recording_error")

    def _hotkey_special_action_toggle(self, count=1):
        if self._special_action_recording_state == "waiting_for_start":
            self._actually_start_special_action_recording()
        elif self._special_action_recording_state == "recording":
            self._actually_stop_special_action_recording()
        # else: idle -- nothing armed right now, same "no-op outside
        # the moment this hotkey actually applies" guard every other
        # hotkey handler in this class already has.

    def _hotkey_special_action_cancel(self, count=1):
        if self._special_action_recording_state in ("waiting_for_start", "recording"):
            self._cancel_special_action_recording()

    def cancel_special_action_recording(self):
        """Public wrapper around _cancel_special_action_recording, for
        Edit Task's own on-screen Cancel button -- the F6 hotkey (or
        whatever it's been customized to) reaches the same underlying
        method through _hotkey_special_action_cancel instead, since
        that path also needs the "idle -> no-op" guard a stray hotkey
        press outside this flow should get, which a deliberate button
        click already implies doesn't apply.
        """
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._special_action_recording_state == "idle":
            return {"ok": False}
        self._cancel_special_action_recording()
        return {"ok": True}

    def _actually_start_special_action_recording(self):
        if self._special_action_recording_timeout_stop is not None:
            self._special_action_recording_timeout_stop.set()  # the "never started" timeout no longer applies
        # capture_context=False: this recording only ever needs the
        # raw events themselves (coordinates/keys/timing) to splice
        # into the task -- element-context matching is Play's own
        # concern when it later replays them, not something this
        # short, standalone capture needs to spend time computing.
        self._special_action_recorder = Recorder(capture_context=False)
        self._special_action_recorder.start()
        self._special_action_recording_state = "recording"
        self._push_edit_state()
        self._play_sound_async(_sound.play_start_sound)

    def _actually_stop_special_action_recording(self):
        recorder = self._special_action_recorder
        self._special_action_recorder = None
        events = recorder.stop() if recorder is not None else []
        self._play_sound_async(_sound.play_stop_sound)

        kind = self._special_action_recording_kind
        position = self._special_action_recording_position
        if kind == "mouse":
            keep_types = self._MOUSE_EVENT_TYPES
        else:
            keep_types = self._KEYBOARD_EVENT_TYPES
        # Filters rather than restricting capture itself to just one
        # event family in the first place -- Recorder has no "mouse
        # only"/"keyboard only" mode of its own, and adding one would
        # only save discarding a handful of stray, easily-filtered
        # events (an incidental mouse nudge during a "keyboard events"
        # recording, say) at the cost of a second, narrower capture
        # path to maintain. Whatever's not relevant to `kind` is simply
        # left out of what gets inserted.
        filtered = [e for e in events if isinstance(e, keep_types)]

        self._special_action_recording_state = "idle"
        self._special_action_recording_kind = None
        self._special_action_recording_position = None

        if not filtered:
            no_events_label = f"{kind} events" if kind else "events"
            self._special_action_recording_error = (
                f"No {no_events_label} were captured -- nothing was inserted.")
            self._push_edit_state()
            self._clear_toast_soon("_special_action_recording_error")
            return

        self._insert_recorded_events(position, filtered)
        count = len(filtered)
        event_label = f"{kind} event"
        self._special_action_recording_toast = (
            f"Inserted {count} recorded {event_label}{'s' if count != 1 else ''}.")
        self._push_edit_state()
        self._clear_toast_soon("_special_action_recording_toast")

    def _cancel_special_action_recording(self):
        if self._special_action_recording_timeout_stop is not None:
            self._special_action_recording_timeout_stop.set()
        if self._special_action_recorder is not None:
            try:
                self._special_action_recorder.stop()
            except Exception:
                pass  # discarding either way -- a failed stop() here isn't worth surfacing
            self._special_action_recorder = None
        self._special_action_recording_state = "idle"
        self._special_action_recording_kind = None
        self._special_action_recording_position = None
        self._special_action_recording_error = ""
        self._special_action_recording_toast = "Recording cancelled."
        self._push_edit_state()
        self._clear_toast_soon("_special_action_recording_toast")

    def _insert_recorded_events(self, position: int, recorded_events: list):
        """Splices a run of real recorded events into the currently-
        edited task at `position`, exactly like insert_special_action
        does for a single SpecialActionEvent -- except a real recorded
        action spans actual elapsed time, not one instantaneous event,
        so the events *after* the insertion point need to be pushed
        later by that same span too, or they'd end up with timestamps
        earlier than (or colliding with) what was just inserted right
        before them.
        """
        task = self._edit_loaded_task
        if task is None or not recorded_events:
            return
        steps = task._steps or []
        position = max(0, min(len(steps), position))
        if position < len(steps):
            insert_idx = self._edit_event_index_for_step(position)
            base_t = task.events[insert_idx].t
        else:
            insert_idx = len(task.events)
            base_t = (task.events[-1].t + 0.5) if task.events else 0.0

        # Re-base the recorded run onto the task's own timeline,
        # starting exactly at base_t -- recorded_events' own .t values
        # start from 0 (Recorder.start()'s own clock), which has no
        # relationship to this task's timeline at all.
        offset = base_t - recorded_events[0].t
        for evt in recorded_events:
            evt.t += offset

        # Everything already at/after the insertion point shifts later
        # by the inserted run's own duration, plus a small fixed gap
        # so the very next original step doesn't end up sharing the
        # exact same instant as the last recorded one.
        trailing_gap = 0.3
        push_amount = (recorded_events[-1].t + trailing_gap) - base_t
        for evt in task.events[insert_idx:]:
            evt.t += push_amount

        task.events[insert_idx:insert_idx] = recorded_events
        task.generate_description()

    def _screen_recording_open_depth_before(self, task, position: int) -> int:
        """How many screen_recording_start events land before `position`
        (by step index, same insertion-boundary convention as
        insert_special_action itself) that don't yet have a matching
        screen_recording_stop before that same boundary -- 0 means no
        recording is "open" (running/pending a stop) at this insertion
        point, >0 means there's still at least one unmatched Start
        there. Shared by both directions of the nesting/overlap check:
        a Stop needs this to be >0 to have anything to stop, and a new
        Start needs this to be 0 or it would begin a second, nested/
        overlapping recording on top of one that's already open."""
        steps = task._steps or []
        clamped_position = max(0, min(len(steps), int(position)))
        boundary_idx = (self._edit_event_index_for_step(clamped_position)
                         if clamped_position < len(steps) else len(task.events))
        depth = 0
        for evt in task.events[:boundary_idx]:
            if isinstance(evt, SpecialActionEvent):
                if evt.action_id == "screen_recording_start":
                    depth += 1
                elif evt.action_id == "screen_recording_stop":
                    depth = max(0, depth - 1)
        return depth

    def insert_special_action(self, position: int, action_id: str, value=None, params=None):
        """Inserts a new SpecialActionEvent into the currently-loaded
        task at the given position (0 = before the first step, len(steps)
        = append as the new last step) -- called from the special-
        actions picker in Edit Task. Like every other Edit Task mutation
        here, this only touches the in-memory task; nothing is written
        to disk until Save.

        params: the richer, action-specific config dict for actions
        that need more than a single int value -- screen_recording_
        start's framerate/qualityIndex/audioMode/micDeviceIndex, or
        screenshot's mode/x/y/width/height region. Passed straight
        through to the event and not otherwise validated here (each
        consumer -- player.py's _start_play_recording,
        special_actions._screenshot -- validates/defaults its own
        params defensively when actually used)."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        action = special_actions.CATALOG_BY_ID.get(action_id)
        if action is None:
            self._edit_save_error = f"Unknown special action '{action_id}'."
            self._push_edit_state()
            return {"ok": False}

        if action_id == "screen_recording_stop":
            # Blocked at INSERT time (not just save time -- see
            # validate_special_action_sequence's own save-time check,
            # which stays as the final backstop for anything that
            # slips past this, e.g. a Start deleted after its Stop was
            # already inserted) -- a Stop with no still-open Start
            # before it can never do anything useful when this task
            # plays (player.py raises on it -- see its own
            # screen_recording_stop handling), so there's no reason to
            # let it into the step list at all first.
            if self._screen_recording_open_depth_before(task, position) <= 0:
                self._edit_save_error = (
                    "Stop Screen Recording can only be inserted after a Start Screen "
                    "Recording step -- add a Start Screen Recording step first, or "
                    "choose a later insert position.")
                self._push_edit_state()
                return {"ok": False}

        if action_id == "screen_recording_start":
            # Mirrors the screen_recording_stop check just above, for
            # the opposite problem: a Start inserted while an earlier
            # Start's recording is still open (no matching Stop before
            # this point) would try to begin a second, nested/
            # overlapping recording -- player.py's own
            # screen_recording_start handling only tracks one active
            # recording at a time, so this can never actually work
            # when the task plays. Blocked here at insert time, same
            # as Stop-with-no-Start, rather than only caught later at
            # save/play time.
            if self._screen_recording_open_depth_before(task, position) > 0:
                self._edit_save_error = (
                    "Can't insert a Start Screen Recording step here -- a previous "
                    "Start Screen Recording is still running at this point in the "
                    "task, with no Stop Screen Recording step in between. Screen "
                    "recordings can't be nested/overlapped -- insert a Stop Screen "
                    "Recording step for the current recording first, or choose a "
                    "position after it.")
                self._push_edit_state()
                return {"ok": False}

        clamped_value = None
        if action.needs_value:
            try:
                clamped_value = max(action.value_min, min(action.value_max, int(value)))
            except (TypeError, ValueError):
                self._edit_save_error = f"{action.value_label or 'Value'} must be a number."
                self._push_edit_state()
                return {"ok": False}

        steps = task._steps or []
        position = max(0, min(len(steps), int(position)))
        # New event's timestamp: matches the event it's being inserted
        # immediately before (so it doesn't disturb the *existing*
        # gap-before math for anything after it -- see edit_update_gap,
        # which is how a user would then adjust its own timing if they
        # want a deliberate pause around it), or half a second past the
        # last event if appended at the very end (an arbitrary but
        # harmless default -- same role record_delay/post_play_delay's
        # own arbitrary defaults play elsewhere in this app).
        if position < len(steps):
            insert_idx = self._edit_event_index_for_step(position)
            new_t = task.events[insert_idx].t
        else:
            insert_idx = len(task.events)
            new_t = (task.events[-1].t + 0.5) if task.events else 0.0

        # A Screenshot step's optional preview image (item 1 of the
        # screenshot-preview feature) arrives as inline base64 PNG
        # bytes in params -- captured client-side at select time (see
        # overlay.py's select_screen_region/
        # capture_full_screenshot_preview_base64) since that's the
        # only moment a real preview of the chosen region/full screen
        # can be taken. Persisted here to a real file under the task's
        # own folder (mirroring image_recognition/'s own convention)
        # rather than kept inline in task.json -- a base64 image
        # bloating every future load/save of this task's JSON for no
        # benefit once it's safely on disk. The raw bytes never touch
        # the saved event itself; only the relative path does.
        if action_id == "screenshot" and params and params.get("previewPngBase64"):
            params = dict(params)
            preview_b64 = params.pop("previewPngBase64")
            rel_path = self._save_screenshot_preview(preview_b64, position)
            if rel_path is not None:
                params["previewImage"] = rel_path

        task.events.insert(insert_idx, SpecialActionEvent(
            t=new_t, action_id=action_id, value=clamped_value, params=params))
        task.generate_description()
        self._edit_save_error = ""
        # "At the very beginning" / "after step N" -- same phrasing the
        # position dropdown itself uses, so the toast reads as a direct
        # confirmation of what was just chosen, not a re-description in
        # different words.
        position_phrase = "at the very beginning" if position == 0 else f"after step {position}"
        self._edit_insert_toast = f"Successfully added {action.label} {position_phrase}."
        self._push_edit_state()
        self._clear_toast_soon("_edit_insert_toast")  # one-shot
        return {"ok": True}

    _VARIABLE_NAME_RE = re.compile(r"^\w+$")

    def _parse_condition_dict(self, condition_dict: dict):
        """Validates and builds a Condition (see events.py's own
        Condition docstring for every field's exact meaning) from the
        plain dict the frontend sends -- returns (condition, None) on
        success, or (None, error_message) on a validation failure, so
        callers can surface a specific, useful error instead of a
        generic one. Never raises -- a missing/malformed key in
        condition_dict is treated as invalid input, not a crash."""
        condition_dict = condition_dict or {}
        kind = condition_dict.get("kind") or "last_search_found"
        if kind not in ("last_search_found", "last_search_not_found", "variable_compare"):
            return None, f"Unknown condition kind '{kind}'."
        if kind in ("last_search_found", "last_search_not_found"):
            # left_variable/operator/right_type/right_value are all
            # unused for these two kinds -- see Condition's own
            # docstring -- so there's nothing further to validate.
            return Condition(kind=kind), None

        left_variable = (condition_dict.get("left_variable") or "").strip()
        if not left_variable:
            return None, "Choose a variable to compare."
        if not self._VARIABLE_NAME_RE.match(left_variable):
            return None, "Variable name must be letters, digits, and underscores only."

        operator = condition_dict.get("operator") or "equals"
        if operator not in _CONDITION_OPERATORS:
            return None, f"Unknown operator '{operator}'."

        right_type = condition_dict.get("right_type") or "literal"
        if right_type not in ("literal", "variable"):
            return None, f"Unknown comparison type '{right_type}'."

        right_value = condition_dict.get("right_value") or ""
        if right_type == "variable":
            right_value = right_value.strip()
            if not right_value:
                return None, "Choose a variable to compare against."
            if not self._VARIABLE_NAME_RE.match(right_value):
                return None, "Variable name must be letters, digits, and underscores only."
        # A literal right_value is accepted as-is, including an empty
        # string -- comparing a captured variable against "" (e.g.
        # confirming a field was left blank) is a perfectly valid,
        # real use of "equals"/"not_equals".

        return Condition(kind="variable_compare", left_variable=left_variable, operator=operator,
                          right_type=right_type, right_value=right_value), None

    def insert_if_block(self, position: int, condition_dict: dict):
        """Inserts a new, empty if-block (an IfEvent and its own
        matching EndIfEvent, immediately adjacent) into the currently-
        loaded task at `position` -- same single-timestamp insertion
        shape as insert_special_action, and the same "insert an atomic
        pair together" pattern as insert_screen_recording_with_
        duration's own start+stop pair just below, just with nothing
        in between yet (see events.py's own IfEvent docstring for the
        full feature).

        Steps for the block's own body go in AFTER this, inserted
        NORMALLY at a position between the two markers -- there's no
        separate "insert into a block" mechanism; every existing
        insertion method here already just takes a plain position, and
        a position between this IfEvent and its own EndIfEvent simply
        IS "inside the block", with no other bookkeeping required."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        condition, error = self._parse_condition_dict(condition_dict)
        if condition is None:
            self._edit_save_error = error
            self._push_edit_state()
            return {"ok": False}

        steps = task._steps or []
        position = max(0, min(len(steps), int(position)))
        if position < len(steps):
            insert_idx = self._edit_event_index_for_step(position)
            new_t = task.events[insert_idx].t
        else:
            insert_idx = len(task.events)
            new_t = (task.events[-1].t + 0.5) if task.events else 0.0

        task.events[insert_idx:insert_idx] = [IfEvent(t=new_t, condition=condition), EndIfEvent(t=new_t)]
        task.generate_description()
        self._edit_save_error = ""
        position_phrase = "at the very beginning" if position == 0 else f"after step {position}"
        self._edit_insert_toast = f"Successfully added an IF block {position_phrase}."
        self._push_edit_state()
        self._clear_toast_soon("_edit_insert_toast")
        return {"ok": True}

    def insert_loop(self, position: int, kind: str, count, condition_dict: dict = None,
                     max_iterations=1000, index_variable_name: str = "",
                     for_each_list_variable_name: str = "", item_variable_name: str = ""):
        """Inserts a new, empty loop (a LoopStartEvent and its own
        matching LoopEndEvent, immediately adjacent) into the
        currently-loaded task at `position` -- same shape as
        insert_if_block just above (see events.py's own LoopStartEvent
        docstring for the full feature: "count" repeats a fixed number
        of times, "while" repeats for as long as a Condition -- the
        SAME kind IfEvent uses -- stays true, re-checked every pass,
        "for_each" repeats once per element of a seeded list variable).
        Steps for the loop's own body go in AFTER this, inserted
        NORMALLY at a position between the two markers, exactly like
        an if-block's own body.

        index_variable_name: optional, valid for ALL THREE kinds --
        see LoopStartEvent's own docstring for what it does. Left
        blank ("", the default) means "don't track one".

        for_each_list_variable_name/item_variable_name: required only
        when kind == "for_each" -- ignored entirely otherwise."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        if kind not in ("count", "while", "for_each"):
            self._edit_save_error = f"Unknown loop kind '{kind}'."
            self._push_edit_state()
            return {"ok": False}

        try:
            max_iter = int(max_iterations)
        except (TypeError, ValueError):
            max_iter = 1000
        max_iter = max(1, max_iter)

        index_variable_name = (index_variable_name or "").strip()
        if index_variable_name and not self._VARIABLE_NAME_RE.match(index_variable_name):
            self._edit_save_error = (
                "The iteration-count variable name must be letters, digits, and "
                "underscores only.")
            self._push_edit_state()
            return {"ok": False}

        if kind == "count":
            try:
                count_value = max(0, int(count))
            except (TypeError, ValueError):
                self._edit_save_error = "Repeat count must be a number."
                self._push_edit_state()
                return {"ok": False}
            # Unused for "count" (see LoopStartEvent's own docstring)
            # but still a real Condition object -- same "always a real
            # value, just possibly an unused/default one" convention
            # every other dataclass field in this app already follows.
            condition = Condition()
            for_each_list_variable_name = ""
            item_variable_name = ""
        elif kind == "for_each":
            count_value = 1
            condition = Condition()
            for_each_list_variable_name = (for_each_list_variable_name or "").strip()
            item_variable_name = (item_variable_name or "").strip()
            if not for_each_list_variable_name or not item_variable_name:
                self._edit_save_error = "Choose both a list to iterate and a name for each item."
                self._push_edit_state()
                return {"ok": False}
            if not self._VARIABLE_NAME_RE.match(for_each_list_variable_name):
                self._edit_save_error = (
                    "The list variable name must be letters, digits, and underscores only.")
                self._push_edit_state()
                return {"ok": False}
            if not self._VARIABLE_NAME_RE.match(item_variable_name):
                self._edit_save_error = (
                    "The item variable name must be letters, digits, and underscores only.")
                self._push_edit_state()
                return {"ok": False}
        else:  # "while"
            count_value = 1
            condition, error = self._parse_condition_dict(condition_dict or {})
            if condition is None:
                self._edit_save_error = error
                self._push_edit_state()
                return {"ok": False}
            for_each_list_variable_name = ""
            item_variable_name = ""

        steps = task._steps or []
        position = max(0, min(len(steps), int(position)))
        if position < len(steps):
            insert_idx = self._edit_event_index_for_step(position)
            new_t = task.events[insert_idx].t
        else:
            insert_idx = len(task.events)
            new_t = (task.events[-1].t + 0.5) if task.events else 0.0

        task.events[insert_idx:insert_idx] = [
            LoopStartEvent(t=new_t, kind=kind, count=count_value, condition=condition,
                            max_iterations=max_iter, index_variable_name=index_variable_name,
                            for_each_list_variable_name=for_each_list_variable_name,
                            item_variable_name=item_variable_name),
            LoopEndEvent(t=new_t),
        ]
        task.generate_description()
        self._edit_save_error = ""
        position_phrase = "at the very beginning" if position == 0 else f"after step {position}"
        self._edit_insert_toast = f"Successfully added a loop {position_phrase}."
        self._push_edit_state()
        self._clear_toast_soon("_edit_insert_toast")
        return {"ok": True}

    def insert_else_branch(self, if_step_index: int, is_else_if: bool, condition_dict: dict = None):
        """Adds one more branch to the if-block whose own opening
        IfEvent is at `if_step_index` (a STEP index, same as every
        other Edit Task position argument) -- an ElseIfEvent (its own
        condition, from condition_dict) if is_else_if, or the block's
        own final ElseEvent (unconditional, condition_dict ignored)
        otherwise.

        Always lands as the LAST branch in the chain, immediately
        before the block's own matching EndIfEvent -- there's no way
        to insert a new branch anywhere else in the chain's own order;
        adding several ElseIfEvent branches one at a time via repeated
        calls naturally stacks them in the order they were added,
        which is the only order that makes sense for someone building
        this up step by step in the UI.

        Refuses if the block already has an ElseEvent (its own always-
        final branch -- nothing can come after it) or if
        if_step_index doesn't actually point at a real IfEvent's own
        step at all."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        steps = task._steps or []
        if not (0 <= if_step_index < len(steps)):
            return {"ok": False}
        if_event_index = self._edit_event_index_for_step(if_step_index)
        if_evt = task.events[if_event_index]
        if not isinstance(if_evt, IfEvent):
            self._edit_save_error = "That step isn't the start of an IF block."
            self._push_edit_state()
            return {"ok": False}

        end_if_index = _find_matching_end_if(task.events, if_event_index)
        if end_if_index >= len(task.events):
            self._edit_save_error = "This IF block has no matching END IF -- can't add a branch."
            self._push_edit_state()
            return {"ok": False}

        # Refuse adding anything after an existing ElseEvent -- scans
        # the chain at THIS block's own depth only, same depth-
        # tracking approach as player.py's own _find_matching_end_if/
        # _resolve_if_chain_jump, so a nested block's own ElseEvent
        # (a completely different chain) is correctly ignored.
        depth = 0
        j = if_event_index + 1
        while j < end_if_index:
            e = task.events[j]
            if isinstance(e, IfEvent):
                depth += 1
            elif isinstance(e, EndIfEvent):
                depth -= 1
            elif depth == 0 and isinstance(e, ElseEvent):
                self._edit_save_error = (
                    "This IF block already has an ELSE branch -- nothing can come after it.")
                self._push_edit_state()
                return {"ok": False}
            j += 1

        if is_else_if:
            condition, error = self._parse_condition_dict(condition_dict or {})
            if condition is None:
                self._edit_save_error = error
                self._push_edit_state()
                return {"ok": False}
            new_event = ElseIfEvent(t=task.events[end_if_index].t, condition=condition)
        else:
            new_event = ElseEvent(t=task.events[end_if_index].t)

        task.events.insert(end_if_index, new_event)
        task.generate_description()
        self._edit_save_error = ""
        kind_label = "ELSE IF" if is_else_if else "ELSE"
        self._edit_insert_toast = f"Successfully added an {kind_label} branch."
        self._push_edit_state()
        self._clear_toast_soon("_edit_insert_toast")
        return {"ok": True}

    def insert_screen_recording_with_duration(self, position: int, params: dict, duration_seconds):
        """Bundles inserting screen_recording_start and a matching
        screen_recording_stop, `duration_seconds` apart, into one
        atomic call -- what the Start Screen Recording form's optional
        Duration (HH:MM:SS) field does, instead of requiring someone
        to insert Stop separately and hand-compute/set its gap to
        match via edit_update_gap. Both land immediately adjacent to
        each other at `position`, exactly like a single
        insert_special_action call would place one action -- nothing
        already in the task ends up between them.

        Skipped entirely (falls back to a plain single insert) when
        duration_seconds is falsy/None -- see app.js's
        confirmScreenRecordingInsert, which only calls this method at
        all once a duration was actually entered; a blank duration
        field still goes through the ordinary insert_special_action,
        leaving Stop for the person to place themselves wherever they
        want it, exactly like before this field existed.
        """
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}

        try:
            duration_seconds = float(duration_seconds)
        except (TypeError, ValueError):
            self._edit_save_error = "Duration must be a number of seconds."
            self._push_edit_state()
            return {"ok": False}
        if duration_seconds <= 0:
            self._edit_save_error = "Duration must be greater than 0."
            self._push_edit_state()
            return {"ok": False}

        # Same nesting/overlap guard as insert_special_action's own
        # screen_recording_start check -- this call inserts a Start
        # too (with its own auto-inserted Stop right after), so it's
        # just as capable of landing between an existing unmatched
        # Start and Stop as a plain single-Start insert is.
        if self._screen_recording_open_depth_before(task, position) > 0:
            self._edit_save_error = (
                "Can't insert a Start Screen Recording step here -- a previous "
                "Start Screen Recording is still running at this point in the "
                "task, with no Stop Screen Recording step in between. Screen "
                "recordings can't be nested/overlapped -- insert a Stop Screen "
                "Recording step for the current recording first, or choose a "
                "position after it.")
            self._push_edit_state()
            return {"ok": False}

        start_action = special_actions.CATALOG_BY_ID.get("screen_recording_start")
        stop_action = special_actions.CATALOG_BY_ID.get("screen_recording_stop")
        if start_action is None or stop_action is None:
            return {"ok": False}

        steps = task._steps or []
        position = max(0, min(len(steps), int(position)))
        # Same timestamp math as insert_special_action's own -- see
        # its comment for the full reasoning. The stop event then
        # lands duration_seconds after the start event specifically
        # (not after whatever followed it originally), which is what
        # actually makes the recording "run for this long": replay's
        # own gap-before-event timing (see player.py) is what decides
        # how long the player waits between the start and stop
        # actions, and that gap is exactly this duration since these
        # two events are freshly adjacent to each other.
        if position < len(steps):
            insert_idx = self._edit_event_index_for_step(position)
            start_t = task.events[insert_idx].t
        else:
            insert_idx = len(task.events)
            start_t = (task.events[-1].t + 0.5) if task.events else 0.0

        task.events.insert(insert_idx, SpecialActionEvent(
            t=start_t, action_id="screen_recording_start", value=None, params=params))
        task.events.insert(insert_idx + 1, SpecialActionEvent(
            t=start_t + duration_seconds, action_id="screen_recording_stop", value=None, params=None))
        task.generate_description()
        self._edit_save_error = ""
        position_phrase = "at the very beginning" if position == 0 else f"after step {position}"
        self._edit_insert_toast = (
            f"Successfully added Start Screen Recording {position_phrase}, "
            f"stopping automatically after {_format_hhmmss(duration_seconds)}.")
        self._push_edit_state()
        self._clear_toast_soon("_edit_insert_toast")  # one-shot
        return {"ok": True}

    def edit_delete_step(self, step_index: int):
        task = self._edit_loaded_task
        if task is None or not (0 <= step_index < len(task._steps)):
            return {"ok": False}
        start, end = self._edit_group_span_for_delete(step_index)
        del task.events[start:end + 1]
        task.generate_description()
        self._push_edit_state()
        return {"ok": True}

    def edit_update_gap(self, step_index: int, new_gap_str: str):
        task = self._edit_loaded_task
        if task is None or not (0 <= step_index < len(task._steps)):
            return {"ok": False}
        try:
            new_gap = float(new_gap_str)
        except ValueError:
            self._edit_save_error = "Wait/delay must be a number."
            self._push_edit_state()
            return {"ok": False}
        if new_gap < 0:
            self._edit_save_error = "Wait/delay can't be negative."
            self._push_edit_state()
            return {"ok": False}

        self._edit_save_error = ""
        idx = self._edit_event_index_for_step(step_index)
        old_gap = _gap_before_event(task.events, idx)
        _shift_event_times(task.events, idx, new_gap - old_gap)
        task.generate_description()
        self._push_edit_state()
        return {"ok": True}

    def edit_update_coords(self, step_index: int, field_name: str, value_str: str):
        task = self._edit_loaded_task
        if task is None or not (0 <= step_index < len(task._steps)):
            return {"ok": False}
        try:
            value = int(round(float(value_str)))
        except ValueError:
            self._edit_save_error = "Coordinates must be numbers."
            self._push_edit_state()
            return {"ok": False}

        step = task._steps[step_index]
        evt = step.event
        idx = self._edit_event_index_for_step(step_index)
        if isinstance(evt, ClickEvent) and field_name in ("x", "y"):
            setattr(evt, field_name, value)
            # Keep the paired release in sync so the click doesn't end
            # up pressing at one point and releasing at another.
            if evt.pressed and idx + 1 < len(task.events):
                nxt = task.events[idx + 1]
                if isinstance(nxt, ClickEvent) and not nxt.pressed:
                    setattr(nxt, field_name, value)
        elif isinstance(evt, DragEvent) and field_name in ("start_x", "start_y", "end_x", "end_y"):
            setattr(evt, field_name, value)
            # The recorded path (the actual curved shape of the original
            # drag) no longer corresponds to the edited endpoints --
            # clearing it isn't a loss of functionality, since Player
            # already falls back to a straight-line interpolation
            # between start/end when no path is present.
            evt.path = []
        else:
            return {"ok": False}

        self._edit_save_error = ""
        task.generate_description()
        self._push_edit_state()
        return {"ok": True}

    def edit_update_wait_duration(self, step_index: int, value_str: str):
        """Sets a WaitEvent step's own duration_ms -- the ONE thing
        about a Screen IR/OCR step's own delay-before/delay-after
        that's meant to still be editable after the fact (see
        events.py's own WaitEvent docstring, and _edit_step_dict's own
        isScreenIrStep/waitDurationMs for how app.js tells these two
        cases apart). Editing the VALUE here never moves or detaches
        this step from its own owning group -- see
        _edit_screen_ir_group_span's own docstring for that separate
        "always travels paired" guarantee, which move/delete still
        enforce regardless of what this step's own duration is set
        to."""
        task = self._edit_loaded_task
        if task is None or not (0 <= step_index < len(task._steps)):
            return {"ok": False}
        evt = task._steps[step_index].event
        if not isinstance(evt, WaitEvent):
            return {"ok": False}
        try:
            value = int(round(float(value_str)))
        except ValueError:
            self._edit_save_error = "Duration must be a number of milliseconds."
            self._push_edit_state()
            return {"ok": False}
        if value < 0:
            self._edit_save_error = "Duration can't be negative."
            self._push_edit_state()
            return {"ok": False}

        evt.duration_ms = value
        self._edit_save_error = ""
        task.generate_description()
        self._push_edit_state()
        return {"ok": True}

    def edit_update_repeat_count(self, step_index: int, value_str: str):
        """Sets a click or key-press step's own repeat_count -- see
        events.py's own ClickEvent.repeat_count/KeyEvent.repeat_count
        docstrings for the full feature (repeats the whole
        press-then-release pair this many ADDITIONAL times; 0, the
        default, is today's ordinary single-click/single-keypress
        behavior). Only meaningful on one of those two step types --
        returns {"ok": False} for anything else, same "silently
        refuse, don't guess" shape as edit_update_wait_duration's own
        identical WaitEvent check just above."""
        task = self._edit_loaded_task
        if task is None or not (0 <= step_index < len(task._steps)):
            return {"ok": False}
        evt = task._steps[step_index].event
        if not isinstance(evt, (ClickEvent, KeyEvent)):
            return {"ok": False}
        try:
            value = int(round(float(value_str)))
        except ValueError:
            self._edit_save_error = "Repeat count must be a whole number."
            self._push_edit_state()
            return {"ok": False}
        if value < 0:
            self._edit_save_error = "Repeat count can't be negative."
            self._push_edit_state()
            return {"ok": False}

        evt.repeat_count = value
        self._edit_save_error = ""
        task.generate_description()
        self._push_edit_state()
        return {"ok": True}

    def edit_insert_wait_event(self, position: int, duration_ms_str: str):
        """Inserts a brand-new, STANDALONE WaitEvent (not paired with
        anything) at `position` -- same general placement shape as
        insert_special_action, for the one kind of step that isn't
        itself a special action. This is the general-purpose "add a
        pause anywhere in the task" affordance special_actions.py's
        own wait_delay used to be (see that module's own CATALOG
        comment for why it was removed) -- ms-precision now, not
        whole-seconds-only."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        try:
            duration_ms = int(round(float(duration_ms_str)))
        except ValueError:
            self._edit_save_error = "Duration must be a number of milliseconds."
            self._push_edit_state()
            return {"ok": False}
        if duration_ms < 0:
            self._edit_save_error = "Duration can't be negative."
            self._push_edit_state()
            return {"ok": False}

        steps = task._steps or []
        position = max(0, min(len(steps), position))
        event = WaitEvent(duration_ms=duration_ms)
        # Same placement convention as insert_special_action -- see
        # that method's own comment on new_t.
        if position < len(steps):
            insert_idx = self._edit_event_index_for_step(position)
            event.t = task.events[insert_idx].t
        else:
            insert_idx = len(task.events)
            event.t = (task.events[-1].t + 0.5) if task.events else 0.0

        task.events.insert(insert_idx, event)
        task.generate_description()
        self._edit_save_error = ""
        position_phrase = "at the very beginning" if position == 0 else f"after step {position}"
        self._edit_insert_toast = f"Inserted a {duration_ms}ms wait {position_phrase}."
        self._clear_toast_soon("_edit_insert_toast")  # one-shot
        self._push_edit_state()
        return {"ok": True}

    def edit_move_step(self, step_index: int, direction: str):
        task = self._edit_loaded_task
        if task is None or not (0 <= step_index < len(task._steps)):
            return {"ok": False}

        # Group-aware, not plain step_index +/- 1 -- a Screen IR/OCR
        # step's own group can span 1-3 events, and a conditional
        # block can span arbitrarily many (see
        # _edit_group_span_for_move's own docstring), so the
        # NEIGHBORING group's own step_index isn't reliably
        # step_index +/- 1 the way it is when every group is exactly
        # one event. Found by looking at whichever real event sits
        # immediately outside THIS group's own span, then asking which
        # step THAT event belongs to -- which then gets its own group
        # span computed too (symmetric: two ordinary single-event
        # steps swap exactly as before; a Screen IR/OCR step or a
        # whole conditional block swaps as its own full group
        # regardless of which side initiated the move).
        my_start, my_end = self._edit_group_span_for_move(step_index)
        if direction == "up":
            if my_start - 1 < 0:
                return {"ok": False}
            other_step_index = self._edit_step_index_for_event_index(my_start - 1)
        else:
            if my_end + 1 >= len(task.events):
                return {"ok": False}
            other_step_index = self._edit_step_index_for_event_index(my_end + 1)
        if other_step_index is None:
            return {"ok": False}
        other_start, other_end = self._edit_group_span_for_move(other_step_index)

        span_lo, span_hi = sorted([(my_start, my_end), (other_start, other_end)])
        _swap_event_spans(task.events, span_lo, span_hi)
        task.generate_description()
        self._push_edit_state()
        return {"ok": True}

    def edit_restore_events_snapshot(self, events_json: str):
        """Overwrites the currently-loaded edit task's whole events
        list from a snapshot previously handed out via this same
        screen's own "eventsSnapshot" state field (see
        _edit_state_dict) -- the one operation app.js's own in-memory
        undo/redo stack needs, letting the whole edit session step
        backward/forward through every prior edit_* mutation without
        this module needing a parallel, per-action "undo the last
        edit_move_step/edit_delete_step/..." implementation for each
        one individually. Like every other edit_* mutation, this only
        changes the in-memory task -- nothing is written to disk until
        save_edit_task runs, so undoing/redoing freely before Save
        never touches whatever's still on disk."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        try:
            events_data = json.loads(events_json)
            events = [event_from_dict(e) for e in events_data]
        except (ValueError, TypeError, KeyError) as e:
            return {"ok": False, "error": str(e)}
        task.events = events
        task.generate_description()
        self._push_edit_state()
        return {"ok": True}

    def set_edit_task_priority(self, priority: str):
        """Changes the currently-loaded task's own priority in memory
        -- like every other Edit Task field, not written to disk until
        save_edit_task is actually clicked, so a person can change
        this (or back out of it) freely without it taking effect
        prematurely. Reported real request: priority is task metadata
        set once at record time (see begin_record's own required
        field), but tasks -- unlike names, which already have their
        own rename flow -- previously had no way to change it
        afterward at all without re-recording from scratch."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        if priority not in _PRIORITY_LEVELS:
            self._edit_save_error = "Select a valid task priority."
            self._push_edit_state()
            return {"ok": False}
        task.priority = priority
        self._edit_save_error = ""
        self._push_edit_state()
        return {"ok": True}

    def set_edit_task_allow_interrupt(self, allow_interrupt: bool):
        """The allow_interrupt equivalent of set_edit_task_priority
        just above -- in-memory only until Save. No risk-warning
        confirm dialog on the backend side of this call: that
        happens client-side, BEFORE this is ever called, at the
        moment the checkbox itself is checked (see app.js's own
        handling) -- by the time this runs, the person has already
        seen and accepted the risk explanation."""
        task = self._edit_loaded_task
        if task is None:
            return {"ok": False}
        task.allow_interrupt = bool(allow_interrupt)
        self._push_edit_state()
        return {"ok": True}

    def save_edit_task(self):
        task = self._edit_loaded_task
        if task is None or self._edit_loaded_task_path is None:
            return {"ok": False}

        sequence_error = special_actions.validate_special_action_sequence(task.events)
        if sequence_error is not None:
            self._edit_save_error = sequence_error
            self._push_edit_state()
            return {"ok": False}

        _snapshot_task_version_before_overwrite(self._edit_loaded_task_path)
        try:
            task.save(self._edit_loaded_task_path)  # overwrites the original in place, as requested
        except OSError as e:
            self._edit_save_error = f"Could not save: {e}"
            self._push_edit_state()
            return {"ok": False}

        self._edit_save_error = ""
        self._edit_save_toast = "Task saved successfully."
        self._log.log_instant(task.name, "Edit Task",
                               f"Saved (overwrote original: {self._edit_loaded_task_path.name}).",
                               "edit")
        # Confirmed real gap, same shape as the Play/Describe
        # staleness problem right below: without this, a priority
        # change (or any other saved field) doesn't show up in the
        # Play/Queue/Schedule/Manage pickers -- which all read from
        # this same cache -- until the person leaves this screen and
        # comes back, or switches to one of those and back again.
        self._recorded_tasks_cache = _discover_recorded_tasks()
        # Same staleness problem stop_record's own re-record handling
        # already solves (see _reload_play_task_if_path_matches's own
        # docstring), just triggered by a save here instead of a new
        # recording: if this exact task is ALSO loaded in Play or
        # Describe, without this they'd keep showing the pre-edit
        # version -- worse than just visually stale for Play
        # specifically, since hitting its Play button would silently
        # run the OLD actions, not what was just saved here. Edit
        # Task's own loaded copy doesn't need reloading (it's what was
        # just saved, already current); only Play/Describe can drift.
        reloaded_sections = []
        if self._reload_play_task_if_path_matches(self._edit_loaded_task_path, reason="just edited"):
            reloaded_sections.append("Play")
        if self._reload_describe_task_if_path_matches(self._edit_loaded_task_path, reason="just edited"):
            reloaded_sections.append("Describe")
        if reloaded_sections:
            self._show_floating_toast(
                f"Reloaded in {', '.join(reloaded_sections)} (just edited).", kind="info")
        self._push_play_state()
        self._push_describe_state()
        self._push_edit_state()
        self._push_log_state()
        self._clear_toast_soon("_edit_save_toast")  # one-shot
        return {"ok": True}

    # -- Screen Recording section --------------------------------------------
    #
    # Browses every .mp4 captured via a Start/Stop Screen Recording
    # special action during playback (see player.py's
    # _start_play_recording), lets one be selected into a preview video
    # player (mirrors Describe's own debug-video preview), and adds
    # rename/delete on top -- everything Manage's recorded-tasks list
    # offers, just for these recordings instead, and with a picker that
    # loads a selection for preview rather than only checking it off.

    def choose_screen_recording_save_dir(self):
        """Opens a native folder picker (same webview.FileDialog
        pattern export_task/import_task use for files) letting the
        user override where future screen recordings get saved -- see
        paths.py's effective_play_recordings_dir/
        set_play_recordings_dir_override. Takes effect immediately for
        the NEXT recording; anything already saved under the old
        location stays there (this never moves existing files)."""
        if self._window is None:
            return {"ok": False}
        result = self._window.create_file_dialog(
            webview.FileDialog.FOLDER, directory=str(_effective_play_recordings_dir()))
        if not result:
            return {"ok": False}
        chosen = result[0] if isinstance(result, (list, tuple)) else result
        _set_play_recordings_dir_override(chosen)
        self._screen_recordings_cache = _discover_screen_recordings()
        self._screen_recording_action_toast = f"Screen recordings will now save to: {chosen}"
        self._push_screen_recording_state()
        self._clear_toast_soon("_screen_recording_action_toast")
        return {"ok": True}

    def reset_screen_recording_save_dir(self):
        """Reverts to the app's own default location (PLAY_RECORDINGS_
        DIR) -- clears the override rather than setting it back to that
        path explicitly, so a future change to the app's own default
        is picked up automatically rather than staying pinned to
        whatever the default happened to be when Reset was clicked."""
        _set_play_recordings_dir_override(None)
        self._screen_recordings_cache = _discover_screen_recordings()
        self._screen_recording_action_toast = "Reset to the default save location."
        self._push_screen_recording_state()
        self._clear_toast_soon("_screen_recording_action_toast")
        return {"ok": True}

    def export_screen_recording(self, path_str: str):
        """Single-recording counterpart of export_task -- zips exactly
        one recording (plus its own metadata sidecar, if it has one)
        and hands it back via a native SAVE dialog, mirroring Manage's
        own export UX/backend pattern for tasks."""
        return self.export_screen_recordings([path_str])

    def export_screen_recordings(self, path_strs: List[str]):
        """Bulk export -- zips one or more recordings (each recording's
        own .mp4 plus its .json metadata sidecar, if present) into a
        single outer .zip, same "one zip either way" shape as
        export_task/export_tasks use for recorded tasks."""
        self._screen_recording_action_error = ""
        paths = [Path(p) for p in (path_strs or [])]
        existing = [p for p in paths if p.is_file()]
        if not existing:
            self._screen_recording_action_error = "Select at least one recording to export."
            self._push_screen_recording_state()
            return {"ok": False}

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in existing:
                zf.write(p, p.name)
                sidecar = p.with_suffix(".json")
                if sidecar.is_file():
                    zf.write(sidecar, sidecar.name)
        zip_bytes = buf.getvalue()

        filename = (f"{_sanitize_task_folder_name(existing[0].stem)}.zip" if len(existing) == 1
                     else "screen_recordings.zip")

        if self._expose_server.is_remote_call():
            self._screen_recording_action_toast = f"{len(existing)} recording(s) exported."
            self._log.log_instant(
                existing[0].stem if len(existing) == 1 else f"{len(existing)} recording(s)",
                "Export Screen Recording(s)", f"Exported {len(existing)} recording(s).",
                "screen_recording")
            self._push_screen_recording_state()
            self._push_log_state()
            self._clear_toast_soon("_screen_recording_action_toast")
            return {"ok": True, "remoteDownload": True, "filename": filename,
                    "contentBase64": base64.b64encode(zip_bytes).decode("ascii")}

        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=str(Path.home()),
            save_filename=filename,
            file_types=("Zip archive (*.zip)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False}
        save_path = Path(result[0] if isinstance(result, (list, tuple)) else result)
        try:
            save_path.write_bytes(zip_bytes)
        except OSError as e:
            self._screen_recording_action_error = f"Could not export recording(s): {e}"
            self._push_screen_recording_state()
            return {"ok": False}

        self._screen_recording_action_toast = f"{len(existing)} recording(s) exported to {save_path.name}."
        self._log.log_instant(
            existing[0].stem if len(existing) == 1 else f"{len(existing)} recording(s)",
            "Export Screen Recording(s)", f"Exported {len(existing)} recording(s) to {save_path.name}.",
            "screen_recording")
        self._push_screen_recording_state()
        self._push_log_state()
        self._clear_toast_soon("_screen_recording_action_toast")
        return {"ok": True}

    def refresh_screen_recording_list(self):
        """Called from the frontend when this section is shown --
        re-scans PLAY_RECORDINGS_DIR and pushes the refreshed list, the
        same on-demand refresh pattern refresh_recorded_task_list uses
        for Play/Describe/Edit Task's own picker, since a task played
        (and captured a new recording) or a file renamed/deleted here
        moments ago should be reflected the next time this picker is
        opened, not frozen at app-launch time."""
        self._screen_recordings_cache = _discover_screen_recordings()
        self._push_screen_recording_state()
        return {"ok": True}

    def select_screen_recording_by_path(self, path_str: str):
        """Loads one recording into the preview video player -- doesn't
        touch the file itself, just which one is currently shown."""
        path = Path(path_str)
        if not path.is_file():
            self._screen_recording_select_error = "That recording no longer exists."
            self._screen_recording_loaded_path = None
            self._screen_recordings_cache = _discover_screen_recordings()
            self._push_screen_recording_state()
            return {"ok": False}
        self._screen_recording_select_error = ""
        self._screen_recording_loaded_path = path
        self._screen_recording_select_toast = f"Loaded: {path.stem}"
        self._push_screen_recording_state()
        self._clear_toast_soon("_screen_recording_select_toast")  # one-shot
        return {"ok": True}

    def unload_screen_recording(self):
        """Explicit 'stop previewing this recording' action, mirroring
        every other section's own unload_* -- clears the video player
        without touching the file on disk."""
        if self._screen_recording_loaded_path is None:
            return {"ok": True}
        self._screen_recording_loaded_path = None
        self._screen_recording_unload_toast = "Unloaded."
        self._push_screen_recording_state()
        self._clear_toast_soon("_screen_recording_unload_toast")  # one-shot
        return {"ok": True}

    def rename_screen_recording(self, old_path_str: str, new_name: str):
        """Renames a single recording .mp4 in place. Unlike
        rename_recorded_task there's no JSON metadata to update --
        the display name *is* the filename here (see
        _discover_screen_recordings) -- so this is just a filesystem
        rename, refused if a different recording already has that
        name (same "refuse, don't silently overwrite" reasoning as
        rename_recorded_task's own docstring)."""
        self._screen_recording_action_error = ""
        new_name = (new_name or "").strip()
        if not new_name:
            self._screen_recording_action_error = "Enter a name for the recording."
            self._push_screen_recording_state()
            return {"ok": False}

        old_path = Path(old_path_str)
        if not old_path.is_file():
            self._screen_recording_action_error = "That recording no longer exists."
            self._screen_recordings_cache = _discover_screen_recordings()
            self._push_screen_recording_state()
            return {"ok": False}

        safe_name = _sanitize_folder_name(new_name) or "recording"
        new_path = old_path.with_name(f"{safe_name}{old_path.suffix}")
        if new_path != old_path and new_path.exists():
            self._screen_recording_action_error = (
                f"A recording named '{safe_name}' already exists. Choose a "
                f"different name, or delete/rename that one first.")
            self._push_screen_recording_state()
            return {"ok": False}

        old_display_name = old_path.stem
        try:
            if new_path != old_path:
                old_path.rename(new_path)
        except OSError as e:
            self._screen_recording_action_error = f"Could not rename recording: {e}"
            self._push_screen_recording_state()
            return {"ok": False}

        if self._screen_recording_loaded_path == old_path:
            self._screen_recording_loaded_path = new_path
        self._screen_recordings_cache = _discover_screen_recordings()
        self._screen_recording_action_toast = f"Renamed '{old_display_name}' to '{safe_name}'."
        self._log.log_instant(safe_name, "Rename Screen Recording",
                               f"Renamed from '{old_display_name}'.", "screen_recording")
        self._push_screen_recording_state()
        self._push_log_state()
        self._clear_toast_soon("_screen_recording_action_toast")  # one-shot
        return {"ok": True}

    def delete_screen_recordings(self, paths: list):
        """paths: list of the same 'path' strings _discover_screen_
        recordings hands to the frontend (i.e. exactly what's checked
        in this section's own list) -- deletes each .mp4 outright, no
        folder or sibling files to worry about (unlike
        delete_recorded_tasks). Whichever of them (if any) is
        currently loaded into the preview player is unloaded too, the
        same "don't leave a stale selection pointing at a file that's
        gone" reasoning delete_recorded_tasks' own unload_*_if_path_
        matches calls use for Play/Describe/Edit Task."""
        self._screen_recording_action_error = ""
        if not paths:
            self._screen_recording_action_error = "Select at least one recording to delete."
            self._push_screen_recording_state()
            return {"ok": False}

        deleted_names = []
        for path_str in paths:
            p = Path(path_str)
            try:
                if p.is_file():
                    p.unlink()
                else:
                    continue
            except OSError:
                continue
            deleted_names.append(p.stem)
            if self._screen_recording_loaded_path == p:
                self._screen_recording_loaded_path = None
                self._screen_recording_unload_toast = f"Unloaded: '{p.stem}' was deleted."

        self._screen_recordings_cache = _discover_screen_recordings()
        count = len(deleted_names)
        if count:
            self._screen_recording_action_toast = (
                f"{count} recording{'s' if count != 1 else ''} deleted.")
            self._log.log_instant(
                ", ".join(deleted_names), "Delete Screen Recording(s)", "", "screen_recording")
        else:
            self._screen_recording_action_error = "Could not delete the selected recording(s)."
        self._push_screen_recording_state()
        self._push_log_state()
        self._clear_toast_soon("_screen_recording_action_toast")  # one-shot
        return {"ok": bool(count)}

    def _screen_recording_state_dict(self) -> dict:
        video_url = ""
        if (self._screen_recording_loaded_path is not None
                and self._screen_recording_loaded_path.is_file()):
            mtime = self._screen_recording_loaded_path.stat().st_mtime
            video_url = self._media_url("screen-recording-video", cache_key=str(mtime))
        return {
            "recordingList": self._screen_recordings_cache,
            "selectError": self._screen_recording_select_error,
            "selectToast": self._screen_recording_select_toast,
            "unloadToast": self._screen_recording_unload_toast,
            "actionError": self._screen_recording_action_error,
            "actionToast": self._screen_recording_action_toast,
            "loaded": self._screen_recording_loaded_path is not None,
            "loadedPath": str(self._screen_recording_loaded_path)
                          if self._screen_recording_loaded_path else "",
            "loadedName": self._screen_recording_loaded_path.stem
                          if self._screen_recording_loaded_path else "",
            "videoUrl": video_url,
            "saveDir": str(_effective_play_recordings_dir()),
            "isDefaultSaveDir": _effective_play_recordings_dir() == PLAY_RECORDINGS_DIR,
            "defaultSaveDir": str(PLAY_RECORDINGS_DIR),
        }

    def _push_screen_recording_state(self):
        self._push("renderScreenRecordingState", self._screen_recording_state_dict())

    # -- Logs section -------------------------------------------------------------

    def _log_state_dict(self) -> dict:
        return {
            "entries": [e.to_dict() for e in self._log.entries_desc()],
            "exportError": self._log_export_error,
            "exportToast": self._log_export_toast,
            "clearToast": self._log_clear_toast,
            "clearToastKind": self._log_clear_toast_kind,
        }

    def _push_log_state(self):
        self._push("renderLogState", self._log_state_dict())

    def clear_log(self):
        # Honest outcome instead of a blanket "Log cleared." regardless
        # of whether there was ever anything to clear -- confirmed as a
        # real reported bug: clicking Clear Log on an already-empty log
        # used to claim success anyway, telling the person something
        # happened when nothing did. entries_desc() (not a private
        # attribute) is the same read every other Logs method already
        # goes through.
        if not self._log.entries_desc():
            self._log_clear_toast = "There's nothing to clear -- the log is already empty."
            self._log_clear_toast_kind = "info"
            self._push_log_state()
            self._clear_toast_soon("_log_clear_toast")  # one-shot
            return {"ok": True}

        self._log.clear()
        self._log_clear_toast = "Log cleared."
        self._log_clear_toast_kind = "success"
        self._push_log_state()
        self._clear_toast_soon("_log_clear_toast")  # one-shot
        return {"ok": True}

    def export_log(self):
        text = self._log.export_text()
        if not text:
            self._log_export_error = "The log is empty -- nothing to export."
            self._push_log_state()
            # One-shot exactly like every toast field above -- without
            # this, this error would sit in _log_export_error forever
            # and get re-shown (app.js's renderLogState uses showToast
            # for it, same as the other Logs fields, so it fades on its
            # own client-side timer) on the next totally unrelated
            # _push_log_state() call (e.g. any other action anywhere
            # that logs an activity entry), resurrecting a stale "log is
            # empty" message that has nothing to do with whatever just
            # happened.
            self._clear_toast_soon("_log_export_error")
            return {"ok": False}

        if self._expose_server.is_remote_call():
            # A native save dialog would pop up on THIS computer, not
            # whatever device (a phone, another PC) actually made the
            # request -- meaningless, and confusing, over there. Hand
            # the text back directly instead and let the browser's own
            # download flow handle it client-side (see app.js's
            # exportLog).
            self._log_export_error = ""
            self._log_export_toast = "Log exported."
            self._push_log_state()
            self._clear_toast_soon("_log_export_toast")  # one-shot
            return {"ok": True, "remoteDownload": True, "filename": "memory_asst_log.txt", "content": text}

        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=str(Path.home()),
            save_filename="memory_asst_log.txt",
            file_types=("Text files (*.txt)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False}
        path = Path(result[0] if isinstance(result, (list, tuple)) else result)
        try:
            path.write_text(text)
        except OSError as e:
            self._log_export_error = f"Could not export log: {e}"
            self._push_log_state()
            self._clear_toast_soon("_log_export_error")  # one-shot, see the empty-log case above
            return {"ok": False}

        self._log_export_error = ""
        self._log_export_toast = f"Log exported to '{path.name}'."
        self._push_log_state()
        self._clear_toast_soon("_log_export_toast")  # one-shot
        return {"ok": True}

    # -- Queue section --------------------------------------------------------
    #
    # Tasks arrive here only via "Save to Queue" in the Play section (see
    # save_current_to_queue above), each carrying a snapshot of the task
    # plus whatever repeat-count/start-time/stop-time was configured at
    # the moment it was saved. Positions are purely positional (1-based
    # list index) rather than a persistent id -- reordering/deleting just
    # rearranges the underlying list, and the displayed numbers fall out
    # of that automatically.

    def refresh_saved_queue_list(self):
        """Called from the frontend when the Queue screen is shown --
        mirrors refresh_recorded_task_list's reasoning exactly, just for
        SAVED_QUEUES_DIR instead of RECORDINGS_DIR."""
        self._saved_queues_cache = _discover_saved_queues()
        self._push_queue_state()
        self._push_schedule_state()
        return {"ok": True}

    def _queue_entry_dict(self, index: int, entry: dict) -> dict:
        task = entry["task"]
        start_fields = entry["start_fields"]
        stop_fields = entry["stop_fields"]
        if task._steps is None:
            task.generate_description()
        return {
            "position": index + 1,
            "taskName": task.name,
            "priority": task.priority,
            "sourceFile": entry["path"].name if entry["path"] else "",
            "delayBefore": f"{task.record_delay:g}",
            "delayAfter": f"{task.post_play_delay:g}",
            "includeDelayBefore": task.include_delay_before,
            "includeDelayAfter": task.include_delay_after,
            "repeatCount": entry["repeat_count"],
            "startDisplay": _format_12h(*start_fields) if start_fields else "",
            "stopDisplay": _format_12h(*stop_fields) if stop_fields else "",
            "totalActions": len(task._steps),
            "completed": entry["completed"],
            "skipped": entry.get("skipped", False),
        }

    def _queue_state_dict(self) -> dict:
        any_active = self._any_play_active()
        return {
            "entries": [self._queue_entry_dict(i, e) for i, e in enumerate(self._task_queue)],
            "playing": self._queue_playing,
            "activePosition": self._queue_active_position,
            "status": self._queue_status,
            "startWaitDisplay": self._queue_start_wait_display,
            "stopDeadlineDisplay": self._queue_stop_deadline_display,
            "playTasksBtnEnabled": (not any_active) and len(self._task_queue) > 0,
            "stopTasksBtnEnabled": self._queue_playing,
            "pauseResumeBtnEnabled": self._queue_playing,
            "paused": self._queue_paused,
            "pauseToast": self._queue_pause_toast,
            "skipPrevBtnEnabled": self._queue_playing,
            "skipPrevToast": self._queue_skip_prev_toast,
            "saveQueueBtnEnabled": (not any_active) and len(self._task_queue) > 0,
            "loadQueueBtnEnabled": not any_active,
            "currentQueueLength": len(self._task_queue),
            "queueList": self._saved_queues_cache,
            # Only shown once there's actually a queue to name -- an
            # empty queue showing a leftover name from whatever was
            # last loaded/saved would be misleading.
            "queueName": self._current_queue_name if self._task_queue else None,
            "loadedPath": str(self._current_queue_path)
                          if (self._task_queue and self._current_queue_path) else "",
            # Reordering/deleting a queue that's mid-run out from under
            # itself would be a real correctness hazard (the running
            # entry's own index could shift while it's being read) --
            # locked for the same reason the Play section's fields lock
            # during a session.
            "editEnabled": not any_active,
            "reorderError": self._queue_reorder_error,
            "reorderToast": self._queue_reorder_toast,
            "deleteError": self._queue_delete_error,
            "deleteToast": self._queue_delete_toast,
            "saveError": self._queue_save_error,
            "saveToast": self._queue_save_toast,
            "loadError": self._queue_load_error,
            "loadToast": self._queue_load_toast,
            "unloadToast": self._queue_unload_toast,
        }

    def _push_queue_state(self):
        self._push("renderQueueState", self._queue_state_dict())

    def swap_queue_tasks(self, pos1_str: str, pos2_str: str):
        self._queue_reorder_error = ""
        if self._any_play_active():
            self._queue_reorder_error = "Can't reorder the queue while a task is playing."
            self._push_queue_state()
            return {"ok": False}

        try:
            pos1, pos2 = _validate_swap_positions(pos1_str, pos2_str, len(self._task_queue))
        except ValueError as e:
            self._queue_reorder_error = str(e)
            self._push_queue_state()
            return {"ok": False}

        _swap_list_positions(self._task_queue, pos1, pos2)
        self._queue_reorder_toast = "Task order updated."
        self._log.log_instant(self._current_queue_name or "Unsaved queue", "Reorder Queue",
                               f"Swapped positions {pos1} and {pos2}.", "queue")
        self._push_queue_state()
        self._push_log_state()
        self._clear_toast_soon("_queue_reorder_toast")  # one-shot
        return {"ok": True}

    def delete_queue_tasks(self, positions):
        self._queue_delete_error = ""
        if self._any_play_active():
            self._queue_delete_error = "Can't delete queued tasks while a task is playing."
            self._push_queue_state()
            return {"ok": False}

        try:
            unique_positions = sorted({int(p) for p in positions}, reverse=True)
        except (ValueError, TypeError):
            self._queue_delete_error = "Invalid selection."
            self._push_queue_state()
            return {"ok": False}

        n = len(self._task_queue)
        if not unique_positions:
            self._queue_delete_error = "Select at least one task to delete."
            self._push_queue_state()
            return {"ok": False}
        if any(p < 1 or p > n for p in unique_positions):
            self._queue_delete_error = "Invalid selection."
            self._push_queue_state()
            return {"ok": False}

        # Deleting from highest position to lowest so earlier removals
        # don't shift the indices of positions still queued for deletion.
        queue_name_for_log = self._current_queue_name or "Unsaved queue"
        for p in unique_positions:
            del self._task_queue[p - 1]
        if not self._task_queue:
            # Otherwise a later "Save to Queue" rebuilding the list from
            # scratch would make the old name reappear on what's really
            # an unrelated, unsaved queue.
            self._current_queue_name = None
            self._current_queue_path = None

        count = len(unique_positions)
        self._queue_delete_toast = f"Task{'s' if count != 1 else ''} deleted."
        self._log.log_instant(queue_name_for_log, "Delete Queue Task(s)",
                               f"Deleted {count} task(s) at position(s) {sorted(unique_positions)}.",
                               "queue")
        self._push_queue_state()
        self._push_log_state()
        self._clear_toast_soon("_queue_delete_toast")  # one-shot
        return {"ok": True}

    def play_queue(self):
        if self._any_play_active() or not self._task_queue:
            return {"ok": False}
        if self._recording or self._counting_down:
            # See begin_record's own comment on the reverse direction
            # of this same conflict. No dedicated Queue error field
            # exists for this (unlike Play/Record's own _select_error
            # fields) -- a floating toast is the natural fit for a
            # one-off "can't start, here's why" that doesn't need to
            # persist as inline UI state.
            self._show_floating_toast(
                "Can't start Queue while a recording is in progress.", kind="error")
            return {"ok": False}
        self._queue_playing = True
        self._queue_paused = False
        self._queue_status = ""
        self._queue_start_wait_display = ""
        self._queue_stop_deadline_display = ""
        self._queue_stop_event = threading.Event()
        self._queue_pause_event = threading.Event()
        self._queue_log_id = self._log.start(
            self._current_queue_name or "Unsaved queue", "Play Tasks",
            f"{len(self._task_queue)} task(s) in queue.", "queue")
        self._push_play_state()   # cross-disable the single Play button
        self._push_queue_state()
        self._push_log_state()

        self._queue_thread = threading.Thread(
            target=self._queue_worker, args=(self._queue_stop_event,), daemon=True,
        )
        self._queue_thread.start()
        return {"ok": True}

    def pause_resume_queue(self):
        if not self._queue_playing or self._queue_pause_event is None:
            return {"ok": False}
        if self._queue_paused:
            self._queue_pause_event.clear()
            self._queue_paused = False
            self._queue_pause_toast = "Queue resumed successfully."
            self._play_sound_async(_sound.play_resume_sound)
        else:
            self._queue_pause_event.set()
            self._queue_paused = True
            self._queue_pause_toast = "Queue paused successfully."
            self._play_sound_async(_sound.play_pause_sound)
        self._push_queue_state()
        self._clear_toast_soon("_queue_pause_toast")  # one-shot
        return {"ok": True}

    def _queue_entry_watcher(self, queue_stop_event: threading.Event,
                              entry_stop_event: threading.Event, start_at: Optional[datetime],
                              deadline_at: Optional[datetime], done_event: threading.Event):
        """One watcher per currently-running queue entry. Sets
        entry_stop_event -- which drives that entry's own playback/wait
        calls -- the moment EITHER the global "Stop Tasks" fires (relayed
        down from queue_stop_event) OR this specific entry's own stop-at
        deadline passes, whichever happens first. The queue worker
        distinguishes the two afterwards by checking queue_stop_event
        itself: if that's what caused it, the whole queue run aborts; if
        it was only this entry's own deadline, that entry is still
        marked completed and the queue moves on to the next one.

        Also drives the "Time remaining before task ends:" display in
        the Queue screen itself (_queue_stop_deadline_display) for as
        long as this entry has a deadline -- but deliberately only once
        start_at has actually passed (or there was no scheduled start
        at all), so it doesn't show a stop countdown before the entry
        has even started.

        Deliberately does NOT treat a pause as a deadline concern --
        pausing freezes the deadline countdown display below rather
        than letting the entry's own stop-at silently arrive while
        playback is held."""
        last_shown = None
        while not entry_stop_event.is_set() and not done_event.is_set():
            if queue_stop_event.is_set():
                entry_stop_event.set()
                return
            if self._queue_pause_event is not None and self._queue_pause_event.is_set():
                time.sleep(_PLAY_CANCEL_POLL_S)
                continue
            started = start_at is None or datetime.now() >= start_at
            if deadline_at is not None and started:
                remaining = (deadline_at - datetime.now()).total_seconds()
                if remaining <= 0:
                    entry_stop_event.set()
                    return
                whole = int(math.ceil(remaining))
                if whole != last_shown:
                    self._queue_stop_deadline_display = _format_hms(remaining)
                    self._push_queue_state()
                    last_shown = whole
            time.sleep(_PLAY_CANCEL_POLL_S)
        self._queue_stop_deadline_display = ""
        self._push_queue_state()

    def _run_single_queue_entry(self, entry: dict, queue_stop_event: threading.Event):
        task = entry["task"]
        repeat_count = entry["repeat_count"]
        pause_event = self._queue_pause_event
        try:
            start_at, stop_at = _compute_schedule_window(
                entry["start_fields"], entry["stop_fields"],
                start_date=entry.get("start_date"), stop_date=entry.get("stop_date"))
        except ValueError as e:
            # A specific calendar date/time saved on this entry has
            # since passed by the time the queue actually reached it
            # (e.g. it sat behind several other entries, or the queue
            # itself started late) -- there's no reasonable way to
            # "run it anyway" for an explicitly dated entry the way an
            # ordinary daily clock-time entry would just roll to its
            # next occurrence, so this one entry is skipped (not the
            # whole queue) with the reason logged, exactly like a
            # manual Skip would be.
            self._log.log_instant(task.name, "Play (from queue)",
                                   f"Skipped: {e}", "queue")
            self._push_log_state()
            return

        entry_log_id = self._log.start(task.name, "Play (from queue)",
                                        f"{repeat_count} loop(s).", "queue")
        self._push_log_state()

        entry_stop_event = threading.Event()
        # Exposed so Skip/Prev (from the UI buttons or the tap-counted
        # hotkeys) can abort just *this* entry's turn from outside --
        # the same mechanism the entry's own stop-at deadline already
        # uses internally, just triggered externally instead. Cleared
        # again once this entry's turn actually concludes, so a skip
        # request that arrives after that point has nothing stale to
        # act on.
        self._queue_current_entry_stop_event = entry_stop_event
        self._queue_skip_requested = False
        done_event = threading.Event()
        watcher = threading.Thread(
            target=self._queue_entry_watcher,
            args=(queue_stop_event, entry_stop_event, start_at, stop_at, done_event),
            daemon=True,
        )
        watcher.start()

        def wait_out_pause():
            while pause_event is not None and pause_event.is_set():
                if entry_stop_event.is_set():
                    return
                time.sleep(0.05)

        def wait_until(target_dt):
            last_shown = None
            while True:
                if entry_stop_event.is_set():
                    self._queue_start_wait_display = ""
                    self._push_queue_state()
                    return
                wait_out_pause()
                if entry_stop_event.is_set():
                    self._queue_start_wait_display = ""
                    self._push_queue_state()
                    return
                remaining = (target_dt - datetime.now()).total_seconds()
                if remaining <= 0:
                    self._queue_start_wait_display = ""
                    self._push_queue_state()
                    return
                whole = int(math.ceil(remaining))
                if whole != last_shown:
                    self._queue_start_wait_display = _format_hms(remaining)
                    self._push_queue_state()
                    last_shown = whole
                time.sleep(min(_PLAY_CANCEL_POLL_S, max(0.0, remaining)))

        def wait_seconds(seconds, label):
            # Short, task-defined pre/post-roll waits -- ticks every
            # second and shows the live countdown in the status line,
            # same as the single-Play section's countdown does. Tracks
            # *remaining* time (not a fixed end-timestamp) so pausing
            # genuinely freezes the countdown instead of it silently
            # continuing to elapse while blocked.
            self._countdown_overlay.show()
            remaining_total = seconds
            last_shown = None
            while remaining_total > 0:
                if entry_stop_event.is_set():
                    self._countdown_overlay.hide()
                    return
                wait_out_pause()
                if entry_stop_event.is_set():
                    self._countdown_overlay.hide()
                    return
                whole = int(math.ceil(remaining_total))
                if whole != last_shown:
                    self._queue_status = f"{label} for '{task.name}': {whole}s..."
                    self._countdown_overlay.update(
                        f"{label}:",
                        f"{whole} second{'s' if whole != 1 else ''}",
                        section="queue")
                    self._push_queue_state()
                    self._play_sound_async(_sound.play_tick_sound)
                    last_shown = whole
                step = min(_PLAY_CANCEL_POLL_S, remaining_total)
                time.sleep(step)
                remaining_total -= step
            self._countdown_overlay.hide()

        if start_at is not None and not entry_stop_event.is_set():
            self._queue_status = f"Waiting for the scheduled start time for '{task.name}'..."
            self._push_queue_state()
            wait_until(start_at)

        if not entry_stop_event.is_set() and task.record_delay > 0 and task.include_delay_before:
            wait_seconds(task.record_delay, "Delay before recording")

        if not entry_stop_event.is_set():
            player = Player(speed=self._playback_speed,
                             move_settle_seconds=self._playback_settle_ms / 1000.0,
                             verify_focus=self._playback_verify_focus,
                             on_step=lambda i, evt, v=None: self._log_screen_recording_step(
                                 task.events, i, evt, entry_log_id),
                             restore_window_state=self._playback_restore_window_state,
                             on_window_drift=lambda event_index, ctx, expected, actual:
                                 self._report_window_drift(ctx, expected, actual, entry_log_id))
            # Snapshot/compare around this entry's own repeat loop --
            # same "remember location" disk-persistence feature, same
            # reasoning, as the Play screen's own identical wiring
            # (see that worker's own comment for the fuller
            # explanation) -- this Queue entry calls Player.play()
            # directly too, in its own repeat loop, rather than
            # through Task.play() itself.
            entry_task_path = entry.get("path")
            location_snapshot = snapshot_known_locations(task.events) if entry_task_path else {}
            for i in range(1, repeat_count + 1):
                if entry_stop_event.is_set():
                    break
                self._queue_status = (f"Playing '{task.name}' (loop {i} of {repeat_count})..."
                                       if repeat_count > 1 else f"Playing '{task.name}'...")
                self._push_queue_state()
                self._play_sound_async(_sound.play_start_sound)
                player.play(task.events, stop_event=entry_stop_event, pause_event=pause_event,
                            task_name=task.name,
                            task_dir=(entry["path"].parent if entry.get("path") else None))
                if entry_stop_event.is_set():
                    break
                if task.post_play_delay > 0 and task.include_delay_after:
                    wait_seconds(task.post_play_delay, "Delay after recording")

            if entry_task_path and known_locations_changed(task.events, location_snapshot):
                task.save(entry_task_path)

        self._play_sound_async(_sound.play_stop_sound)
        done_event.set()
        watcher.join(timeout=1)
        self._queue_current_entry_stop_event = None
        # Aborted by the global "Stop Tasks", or by a Skip/Previous jump
        # cutting this entry's turn short -> cancelled; anything else
        # (finished all loops, or this entry's own stop-at deadline
        # arrived) counts as this entry's turn having concluded
        # naturally, same distinction the queue worker itself makes for
        # red/green.
        status = "cancelled" if (queue_stop_event.is_set() or self._queue_skip_requested) else "completed"
        self._log.finish(entry_log_id, status)
        self._push_log_state()

    def _queue_worker(self, stop_event: threading.Event):
        total = len(self._task_queue)
        index = 0
        while index < total:
            if stop_event.is_set():
                break
            entry = self._task_queue[index]
            self._queue_active_position = index + 1
            self._queue_jump_to_index = None  # discard any stale jump before this entry starts
            self._run_single_queue_entry(entry, stop_event)
            if stop_event.is_set():
                break
            entry["completed"] = True
            self._push_queue_state()

            if self._queue_jump_to_index is not None:
                # Skip/Previous fired during this entry's turn -- jump
                # straight to the requested position instead of just
                # advancing by one. Anything strictly between here and
                # there was never actually played; mark it distinctly
                # (not completed, not just "not yet reached" either) so
                # the queue view can show that at a glance. Jumping
                # *backward* (Previous) doesn't mark anything skipped --
                # rewinding isn't the same as skipping past something.
                new_index = self._queue_jump_to_index
                if new_index > index + 1:
                    for skipped_entry in self._task_queue[index + 1:new_index]:
                        skipped_entry["skipped"] = True
                    self._push_queue_state()
                index = new_index
                self._queue_jump_to_index = None
            else:
                index += 1

        self._queue_active_position = 0
        self._queue_playing = False
        self._queue_paused = False
        self._queue_status = ("Stopped." if stop_event.is_set()
                               else ("All queued tasks finished." if total else ""))
        if self._queue_log_id is not None:
            status = "cancelled" if stop_event.is_set() else "completed"
            self._log.finish(self._queue_log_id, status, self._queue_status)
            self._push_log_state()
        # Green (and "skipped") are *live progress* indicators for this
        # run only, not a permanent history -- once the run concludes
        # (however it ended), every card resets back to its baseline
        # red so the next "Play Tasks" click starts from a clean,
        # unambiguous state rather than showing stale results from a
        # previous run.
        for entry in self._task_queue:
            entry["completed"] = False
            entry["skipped"] = False
        self._push_queue_state()
        self._push_play_state()  # release the cross-disable on the single Play button

    def stop_queue(self):
        if self._queue_playing and self._queue_stop_event is not None:
            self._queue_stop_event.set()
            self._queue_status = "Stopping..."
            self._push_queue_state()
        return {"ok": True}

    def skip_queue_tasks(self, count: int = 1):
        """Advances count position(s) forward from whichever task is
        currently playing, aborting its turn immediately rather than
        letting it finish naturally. Anything strictly between the old
        and new position is marked skipped (not completed, not just
        "not yet reached") rather than actually played."""
        if not self._queue_playing:
            return {"ok": False}
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            return {"ok": False}

        current_index = self._queue_active_position - 1
        total = len(self._task_queue)
        target_index = current_index + count
        self._queue_jump_to_index = target_index
        self._queue_skip_requested = True
        if self._queue_current_entry_stop_event is not None:
            self._queue_current_entry_stop_event.set()

        if target_index >= total:
            msg = f"Skipped past the last task ({count} task(s) skipped)."
        else:
            msg = f"Task {target_index + 1} skipped."
        self._queue_skip_prev_toast = msg
        self._log.log_instant(self._current_queue_name or "Unsaved queue", "Skip Queue Task(s)",
                               msg, "queue")
        self._push_queue_state()
        self._push_log_state()
        self._clear_toast_soon("_queue_skip_prev_toast")  # one-shot
        return {"ok": True}

    def prev_queue_tasks(self, count: int = 1):
        """Mirror of skip_queue_tasks, going backward -- jumps to an
        earlier position and re-plays from there rather than skipping
        past anything, so nothing in between gets marked skipped (that
        marker specifically means "passed over without playing", which
        isn't what rewinding does)."""
        if not self._queue_playing:
            return {"ok": False}
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            return {"ok": False}

        current_index = self._queue_active_position - 1
        target_index = max(0, current_index - count)
        self._queue_jump_to_index = target_index
        self._queue_skip_requested = True
        if self._queue_current_entry_stop_event is not None:
            self._queue_current_entry_stop_event.set()

        msg = f"Back to task {target_index + 1}."
        self._queue_skip_prev_toast = msg
        self._log.log_instant(self._current_queue_name or "Unsaved queue", "Previous Queue Task(s)",
                               msg, "queue")
        self._push_queue_state()
        self._push_log_state()
        self._clear_toast_soon("_queue_skip_prev_toast")  # one-shot
        return {"ok": True}

    # -- Saved queues (persisted to disk) ----------------------------------------
    #
    # ~/.memory_asst/Saved Queues/<queue name>/
    #     manifest.json    -- {"entries": [{"task_file", "repeat_count",
    #                          "start_fields", "stop_fields"}, ...]}, in
    #                          queue order (authoritative -- filenames are
    #                          just numbered for human browsability, not
    #                          relied on for ordering)
    #     01_<task name>.json, 02_<task name>.json, ...  -- plain copies
    #     of each queued task, in the same format Recorded Tasks uses

    def save_queue(self, queue_name_str: str, priority: str = _DEFAULT_PRIORITY):
        self._queue_save_error = ""
        if self._any_play_active():
            self._queue_save_error = "Can't save the queue while a task is playing."
            self._push_queue_state()
            return {"ok": False}

        queue_name = (queue_name_str or "").strip()
        if not queue_name:
            self._queue_save_error = "Enter a name for this queue."
            self._push_queue_state()
            return {"ok": False}
        if not self._task_queue:
            self._queue_save_error = "The queue is empty -- nothing to save."
            self._push_queue_state()
            return {"ok": False}
        if priority not in _PRIORITY_LEVELS:
            # Required, same reasoning as begin_record's own identical
            # check -- a queue's priority is independently set from
            # any of its own tasks' individual priorities (a
            # deliberate choice, confirmed directly), not inherited or
            # defaulted silently.
            self._queue_save_error = "Select a queue priority."
            self._push_queue_state()
            return {"ok": False}

        folder_name = _sanitize_folder_name(queue_name)
        target_dir = ensure_saved_queues_dir() / folder_name
        try:
            if target_dir.exists():
                shutil.rmtree(target_dir)  # silently overwrite, as requested
            target_dir.mkdir(parents=True)

            manifest_entries = []
            for index, entry in enumerate(self._task_queue):
                task = entry["task"]
                task_filename = f"{index + 1:02d}_{_sanitize_folder_name(task.name)}.json"
                task.save(target_dir / task_filename)
                manifest_entries.append({
                    "task_file": task_filename,
                    "repeat_count": entry["repeat_count"],
                    "start_fields": list(entry["start_fields"]) if entry["start_fields"] else None,
                    "stop_fields": list(entry["stop_fields"]) if entry["stop_fields"] else None,
                    # ISO format ("2026-08-18"), not a [y, m, d] list
                    # like the fields above -- a date round-trips
                    # through date.fromisoformat() on load with no
                    # extra parsing, and reads sensibly if anyone ever
                    # opens this manifest by hand.
                    "start_date": entry.get("start_date").isoformat()
                                  if entry.get("start_date") else None,
                    "stop_date": entry.get("stop_date").isoformat()
                                 if entry.get("stop_date") else None,
                })
            (target_dir / "manifest.json").write_text(json.dumps({
                # The queue's display name (unsanitized, unlike the
                # folder itself) and a creation timestamp -- both new
                # fields added for the Saved Queues picker's name/date
                # sort (see _discover_saved_queues); a folder saved
                # before this field existed just falls back to its
                # folder name and file mtime, so this is purely
                # additive, no migration needed for existing queues.
                "name": queue_name,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "priority": priority,
                "entries": manifest_entries,
            }, indent=2))
        except OSError as e:
            self._queue_save_error = f"Could not save queue: {e}"
            self._push_queue_state()
            return {"ok": False}

        self._current_queue_name = folder_name
        self._current_queue_path = target_dir
        self._queue_save_toast = f"Queue saved as '{folder_name}'."
        self._log.log_instant(folder_name, "Save Queue",
                               f"{len(self._task_queue)} task(s).", "queue")
        # Re-scan now, not just next time the Queue screen happens to
        # be (re-)entered -- otherwise saving several queues back to
        # back while staying on this screen the whole time never shows
        # the newer ones in the picker until a section switch forces a
        # refresh (see refresh_saved_queue_list's own docstring for why
        # this isn't done on every single state push instead).
        self._saved_queues_cache = _discover_saved_queues()
        self._push_queue_state()
        self._push_log_state()
        self._push_schedule_state()
        self._clear_toast_soon("_queue_save_toast")  # one-shot
        return {"ok": True}

    def get_current_queue_length(self) -> int:
        """Lets the frontend decide whether to ask for confirmation
        before loading a saved queue over whatever's currently listed,
        without needing to keep its own separate copy of that count."""
        return len(self._task_queue)

    def select_saved_queue_by_path(self, folder_str: str):
        """Clicking the already-loaded queue again toggles it back off
        (clearing the in-memory queue back to empty -- see
        unload_saved_queue) instead of reloading it; see
        select_play_task_by_path's own docstring for the identical
        pattern in Play."""
        folder = Path(folder_str)
        if self._current_queue_path is not None and self._current_queue_path == folder:
            return self.unload_saved_queue()
        return self._load_saved_queue(folder)

    def unload_saved_queue(self):
        """Toggling an already-loaded queue off again -- unlike
        _unload_queue_identity_if_path_matches (delete-elsewhere
        propagation, which deliberately leaves the in-memory entries
        alone -- see that method's own docstring), this is an explicit
        "start over" the person asked for directly, so it clears the
        working queue itself too, not just its saved-file identity."""
        if not self._task_queue and self._current_queue_path is None:
            return {"ok": False}
        if self._any_play_active():
            self._queue_load_error = "Can't unload the queue while a task is playing."
            self._push_queue_state()
            return {"ok": False}
        name = self._current_queue_name or "Unsaved queue"
        self._task_queue = []
        self._current_queue_name = None
        self._current_queue_path = None
        self._queue_load_error = ""
        self._queue_load_toast = ""
        self._queue_reorder_error = ""
        self._queue_save_error = ""
        self._queue_save_toast = ""
        self._queue_status = ""
        self._queue_start_wait_display = ""
        self._queue_stop_deadline_display = ""
        self._queue_unload_toast = f"Unloaded: {name}"
        self._push_queue_state()
        self._clear_toast_soon("_queue_unload_toast")  # one-shot
        return {"ok": True}

    def _load_saved_queue(self, folder: Path):
        """Loads the saved queue the user clicked in the picker list
        (see _discover_saved_queues). Always replaces the current queue
        outright -- the frontend is responsible for confirming with the
        user first if the current queue is non-empty (see
        get_current_queue_length), same as when this went through a
        native folder-picker dialog."""
        self._queue_load_error = ""
        if self._any_play_active():
            self._queue_load_error = "Can't load a queue while a task is playing."
            self._push_queue_state()
            return {"ok": False}

        manifest_path = folder / "manifest.json"
        if not manifest_path.exists():
            self._queue_load_error = "That folder isn't a saved queue (no manifest.json found)."
            self._push_queue_state()
            return {"ok": False}

        try:
            manifest = json.loads(manifest_path.read_text())
            loaded_entries = []
            for item in manifest["entries"]:
                task = Task.load(folder / item["task_file"])
                start_fields = item.get("start_fields")
                stop_fields = item.get("stop_fields")
                start_date_str = item.get("start_date")
                stop_date_str = item.get("stop_date")
                loaded_entries.append({
                    "task": task,
                    "path": folder / item["task_file"],
                    "repeat_count": item["repeat_count"],
                    "start_fields": tuple(start_fields) if start_fields else None,
                    "stop_fields": tuple(stop_fields) if stop_fields else None,
                    # A manifest saved before this field existed just
                    # has no "start_date"/"stop_date" key at all --
                    # .get() above already covers that as None, same
                    # as any other pre-existing older-manifest field.
                    "start_date": date.fromisoformat(start_date_str) if start_date_str else None,
                    "stop_date": date.fromisoformat(stop_date_str) if stop_date_str else None,
                    "completed": False,
                    "skipped": False,
                })
        except Exception as e:
            self._queue_load_error = f"Could not load saved queue: {e}"
            self._push_queue_state()
            return {"ok": False}

        self._task_queue = loaded_entries
        self._current_queue_name = manifest.get("name") or folder.name
        self._current_queue_path = folder
        self._queue_load_toast = f"Loaded: {self._current_queue_name}"
        # Loading a different saved queue replaces the in-memory queue
        # outright (see this method's own docstring above) -- so
        # anything left over from working with the *previous* queue
        # (a stale reorder/save error or status line, an in-progress
        # multi-select-to-delete that no longer refers to entries that
        # still exist) needs to go with it, not linger on screen
        # describing a queue that isn't loaded anymore.
        self._queue_reorder_error = ""
        self._queue_save_error = ""
        self._queue_save_toast = ""
        self._queue_status = ""
        self._queue_start_wait_display = ""
        self._queue_stop_deadline_display = ""
        self._log.log_instant(self._current_queue_name, "Load Queue",
                               f"{len(loaded_entries)} task(s).", "queue")
        self._push_queue_state()
        self._push_log_state()
        self._clear_toast_soon("_queue_load_toast")  # one-shot
        return {"ok": True}

    # -- Schedule section -----------------------------------------------------
    #
    # Schedules one or more recorded tasks/saved queues to start (and,
    # optionally, auto-stop) at a specific future day/time -- what the
    # Play section's own Day/Time-to-start/stop fields used to do for a
    # single task before being moved here (see begin_play's own
    # docstring) and extended to cover multiple tasks/queues at once.
    #
    # Conflict handling: this tool drives the real OS mouse/keyboard, so
    # two scheduled items can never actually run at the same instant --
    # there is no way to interleave two independent input streams onto
    # one cursor and have either one produce correct results. Rather
    # than reject overlapping schedules outright, a scheduled item whose
    # start time arrives while something else is already running (a
    # manual Play/Queue, a recording, or another scheduled item) simply
    # *waits* -- reusing the exact single-execution lock every other
    # part of this app already enforces (_any_automation_active) -- and
    # starts the instant that resource frees up, the same way a Queue
    # entry already waits its turn behind the one ahead of it. The
    # Schedule table's own "time remaining" column reflects this
    # honestly (see _schedule_state_dict): an item stuck waiting on the
    # resource reads "Waiting for X to finish" instead of a countdown
    # that's already reached zero.

    def toggle_schedule_task_selection(self, path_str: str):
        if path_str in self._schedule_selected_task_paths:
            self._schedule_selected_task_paths.discard(path_str)
        else:
            self._schedule_selected_task_paths.add(path_str)
        self._push_schedule_state()
        return {"ok": True}

    def toggle_schedule_queue_selection(self, path_str: str):
        if path_str in self._schedule_selected_queue_paths:
            self._schedule_selected_queue_paths.discard(path_str)
        else:
            self._schedule_selected_queue_paths.add(path_str)
        self._push_schedule_state()
        return {"ok": True}

    def set_schedule_task_selection(self, paths: list, selected: bool):
        """What "Select all"/"Deselect all" actually calls -- applies
        the same selected/deselected state to every given path in one
        atomic call and a single state push, instead of the frontend
        firing one toggle_schedule_task_selection call per item (which
        used to mean one full state push -- and, on the frontend, one
        full rebuild of the picker's own checkbox DOM -- per item, for
        however many items were in the list: visibly janky, slow for
        more than a couple of items, and prone to a checkbox looking
        like it "isn't registering clicks properly" simply because the
        element it's part of keeps getting torn down and rebuilt out
        from under the person's own click while the previous item's
        push is still landing)."""
        if paths:
            target = self._schedule_selected_task_paths
            if selected:
                target.update(paths)
            else:
                target.difference_update(paths)
        self._push_schedule_state()
        return {"ok": True}

    def set_schedule_queue_selection(self, paths: list, selected: bool):
        """Queue's own version of set_schedule_task_selection -- see
        that method's docstring."""
        if paths:
            target = self._schedule_selected_queue_paths
            if selected:
                target.update(paths)
            else:
                target.difference_update(paths)
        self._push_schedule_state()
        return {"ok": True}

    def schedule_selected_items(self, repeat_count_str: str,
                                 start_hh: str, start_mm: str, start_ss: str, start_ampm: str,
                                 stop_hh: str, stop_mm: str, stop_ss: str, stop_ampm: str,
                                 start_day: str, start_month: str, start_year: str,
                                 stop_day: str, stop_month: str, stop_year: str,
                                 recurrence_type: str = "none",
                                 recurrence_weekdays: Optional[list] = None,
                                 recurrence_days_of_month: str = "",
                                 recurrence_end_type: str = "never",
                                 recurrence_end_count: str = "",
                                 recurrence_end_day: str = "",
                                 recurrence_end_month: str = "",
                                 recurrence_end_year: str = "",
                                 recurrence_month: str = "",
                                 recurrence_interval_days: str = "1",
                                 recurrence_interval_weeks: str = "1",
                                 recurrence_nth_weekday: str = "",
                                 recurrence_nth_ordinal: str = "",
                                 recurrence_excluded_dates: str = "",
                                 recurrence_interval_value: str = "1",
                                 recurrence_interval_unit: str = "minutes"):
        self._schedule_error = ""
        self._schedule_repeat_error = ""
        self._schedule_start_time_error = ""
        self._schedule_stop_time_error = ""
        self._schedule_start_day_error = ""
        self._schedule_stop_day_error = ""
        self._schedule_recurrence_error = ""

        if not self._schedule_selected_task_paths and not self._schedule_selected_queue_paths:
            self._schedule_error = "Select at least one task or queue to schedule."
            self._push_schedule_state()
            return {"ok": False}

        ok, parsed = self._validate_play_settings(
            repeat_count_str, start_hh, start_mm, start_ss, start_ampm,
            stop_hh, stop_mm, stop_ss, stop_ampm,
            start_day, start_month, start_year, stop_day, stop_month, stop_year)
        if not ok:
            # _validate_play_settings sets Play's own *_error
            # attributes (it's shared with begin_play/
            # save_current_to_queue) -- mirrored onto Schedule's own
            # so the Schedule screen shows the message, not Play's.
            # Time and day errors are mirrored into *separate*
            # Schedule attributes (not both into one) so the Day
            # field group and the HH:MM:SS field group each only ever
            # show a message that's actually about that field group --
            # see _validate_play_settings's own docstring for why this
            # split exists.
            self._schedule_repeat_error = self._repeat_count_error
            self._schedule_start_time_error = self._start_time_error
            self._schedule_stop_time_error = self._stop_time_error
            self._schedule_start_day_error = self._start_day_error
            self._schedule_stop_day_error = self._stop_day_error
            self._push_schedule_state()
            return {"ok": False}

        recurrence, recurrence_error = self._parse_recurrence_settings(
            recurrence_type, recurrence_weekdays, recurrence_days_of_month,
            recurrence_end_type, recurrence_end_count,
            recurrence_end_day, recurrence_end_month, recurrence_end_year,
            recurrence_month, recurrence_interval_days,
            recurrence_interval_weeks, recurrence_nth_weekday, recurrence_nth_ordinal,
            recurrence_excluded_dates, recurrence_interval_value, recurrence_interval_unit)
        if recurrence_error:
            self._schedule_recurrence_error = recurrence_error
            self._push_schedule_state()
            return {"ok": False}

        try:
            start_at, stop_at = _compute_schedule_window(
                parsed["start_fields"], parsed["stop_fields"],
                start_date=parsed["start_date"], stop_date=parsed["stop_date"])
        except ValueError as e:
            # A window-level problem (e.g. "stop is before start"), not
            # tied to one specific field's own formatting -- shown
            # under the relevant side's Time field group, since that's
            # where the actual moment being computed is displayed.
            if "stop" in str(e).lower():
                self._schedule_stop_time_error = str(e)
            else:
                self._schedule_start_time_error = str(e)
            self._push_schedule_state()
            return {"ok": False}

        if start_at is None:
            # Unlike Play's old inline start/stop fields (where a blank
            # start time meant "right away, but auto-stop at this
            # deadline" was still a meaningful combination), Schedule
            # exists specifically to run something *later* -- a blank
            # start time here has no real use this section's own
            # picker-and-schedule flow is meant for, so require one
            # rather than silently accepting "now". This message is
            # legitimately about *both* field groups at once ("a day
            # AND time"), so -- unlike the bug this replaces -- it's
            # deliberately shown under both, not by accident.
            message = ("Enter a day and time to start at -- Schedule is for a future "
                       "run. For an immediate one, use Play or Queue instead.")
            self._schedule_start_time_error = message
            self._schedule_start_day_error = message
            self._push_schedule_state()
            return {"ok": False}

        if recurrence is not None and parsed["start_date"] is None:
            # A recurring item needs a real, specific FIRST calendar
            # date to recur relative to -- "next occurrence of this
            # time of day" (a blank Day field's own normal meaning)
            # doesn't pin down which weekday/month that first run
            # actually falls on, which the recurrence rule's own next-
            # occurrence math needs as its starting point.
            message = ("A specific start date is required for a repeating schedule "
                       "-- fill in the Day to start on fields above.")
            self._schedule_start_day_error = message
            self._push_schedule_state()
            return {"ok": False}

        if recurrence is not None and recurrence["type"] == "weekly":
            # The recurrence's own fixed reference point for "every N
            # weeks" counting -- see recurrence.py's own
            # next_weekly_occurrence docstring for why this has to be
            # set once, here, from the item's real first start_at, and
            # never recomputed afterward (recomputing it from whatever
            # the CURRENT occurrence happens to be, instead of the
            # ORIGINAL one, would silently reset which weeks count as
            # "on interval" every time this recurrence advances).
            recurrence["anchor_date"] = start_at.date()

        by_path = {t["path"]: t["name"] for t in self._recorded_tasks_cache}
        by_qpath = {q["path"]: q["name"] for q in self._saved_queues_cache}
        with self._schedule_lock:
            for path_str in sorted(self._schedule_selected_task_paths):
                self._scheduled_items.append({
                    "token": secrets.token_hex(4),
                    "kind": "task",
                    "name": by_path.get(path_str, Path(path_str).parent.name),
                    "path": path_str,
                    "repeat_count": parsed["repeat_count"],
                    "start_at": start_at,
                    "stop_at": stop_at,
                    "status": "waiting",
                    # Each item gets its OWN copy (not a shared
                    # reference) -- "occurrences" gets mutated
                    # independently per item as each one's own
                    # schedule actually runs; sharing the dict across
                    # every task/queue selected in this one Schedule
                    # click would cross-contaminate their counts.
                    "recurrence": dict(recurrence) if recurrence else None,
                })
            for path_str in sorted(self._schedule_selected_queue_paths):
                self._scheduled_items.append({
                    "token": secrets.token_hex(4),
                    "kind": "queue",
                    "name": by_qpath.get(path_str, Path(path_str).name),
                    "path": path_str,
                    "repeat_count": parsed["repeat_count"],
                    "start_at": start_at,
                    "stop_at": stop_at,
                    "status": "waiting",
                    "recurrence": dict(recurrence) if recurrence else None,
                })

        count = len(self._schedule_selected_task_paths) + len(self._schedule_selected_queue_paths)
        self._schedule_selected_task_paths = set()
        self._schedule_selected_queue_paths = set()
        self._schedule_toast = f"Scheduled {count} item(s) for {_format_12h(*parsed['start_fields'])}."
        _schedule_persistence.save_scheduled_items(self._scheduled_items)
        self._ensure_schedule_worker_running()
        self._push_schedule_state()
        self._clear_toast_soon("_schedule_toast")  # one-shot
        return {"ok": True}

    def _parse_recurrence_settings(
            self, recurrence_type: str, weekdays: Optional[list], days_of_month_str: str,
            end_type: str, end_count_str: str,
            end_day: str, end_month: str, end_year: str,
            recurrence_month_str: str = "",
            interval_days_str: str = "1",
            interval_weeks_str: str = "1",
            nth_weekday_str: str = "", nth_ordinal_str: str = "",
            excluded_dates_str: str = "",
            interval_value_str: str = "1", interval_unit: str = "minutes"):
        """Returns (recurrence_dict_or_None, error_message). "none" (or
        anything falsy) means no recurrence at all -- the ordinary,
        unchanged one-shot behavior -- and returns (None, ""). A
        non-empty error message means recurrence_type asked for a real
        rule but something about it didn't validate; the caller must
        not save anything in that case, the same "reject the whole
        thing, change nothing" contract every other *_error path in
        this method already follows.

        days_of_month_str: for monthly, a comma-separated list of days
        (e.g. "1, 15" for a twice-monthly rule -- see recurrence.py's
        own next_monthly_occurrence for why more than one day is a
        real, supported case, not just a single day repeated). For
        yearly, still exactly one day (a birthday/anniversary rule has
        no real equivalent use for multiple days within its one
        chosen month).

        excluded_dates_str: comma-separated DD-MM-YYYY dates (matching
        this app's own day-first convention for the Schedule start/
        stop Day fields) -- "blackout dates" a recurring rule skips
        over entirely, e.g. "25-12-2026, 31-12-2026" for a couple of
        holidays. Optional; blank means no exclusions at all, the
        ordinary case.

        anchor_date (the recurrence's own fixed reference point for
        "every N weeks" counting) is deliberately NOT set here -- it
        needs the item's own real start_at, which this method doesn't
        have yet (see schedule_selected_items's own call site, which
        fills it in once that's been computed).

        interval_value_str/interval_unit: for "interval" (the sub-day
        "every X minutes/hours" rule -- see recurrence.py's own
        next_interval_occurrence), a whole positive number plus its
        unit ("minutes" or "hours"). Unlike every other type here,
        interval recurrence has no separate day-of-week/day-of-month
        field of its own to also validate -- this pair is the entire
        rule."""
        if not recurrence_type or recurrence_type == "none":
            return None, ""
        if recurrence_type not in ("daily", "weekly", "monthly", "nth_weekday_of_month", "yearly", "interval"):
            return None, "Unknown recurrence type."

        recurrence: dict = {"type": recurrence_type, "occurrences": 0}

        if recurrence_type == "daily":
            try:
                interval = int((interval_days_str or "1").strip())
            except ValueError:
                return None, "Daily recurrence: enter a whole number of days."
            if interval < 1:
                return None, "Daily recurrence: the interval must be at least 1 day."
            recurrence["interval_days"] = interval
        elif recurrence_type == "weekly":
            try:
                days = sorted({int(d) for d in (weekdays or [])})
            except (TypeError, ValueError):
                return None, "Weekly recurrence: invalid day-of-week selection."
            if not days or any(d < 0 or d > 6 for d in days):
                return None, "Weekly recurrence: select at least one day of the week."
            recurrence["weekdays"] = days
            try:
                interval_weeks = int((interval_weeks_str or "1").strip())
            except ValueError:
                return None, "Weekly recurrence: enter a whole number of weeks."
            if interval_weeks < 1:
                return None, "Weekly recurrence: the week interval must be at least 1."
            recurrence["interval_weeks"] = interval_weeks
        elif recurrence_type == "monthly":
            raw_parts = [p.strip() for p in (days_of_month_str or "").split(",") if p.strip()]
            if not raw_parts:
                return None, "Monthly recurrence: enter at least one day of the month (1-31)."
            try:
                days = sorted({int(p) for p in raw_parts})
            except ValueError:
                return None, "Monthly recurrence: days of the month must be whole numbers, separated by commas."
            if any(d < 1 or d > 31 for d in days):
                return None, "Monthly recurrence: each day of the month must be between 1 and 31."
            recurrence["days_of_month"] = days
        elif recurrence_type == "nth_weekday_of_month":
            try:
                weekday = int((nth_weekday_str or "").strip())
            except ValueError:
                return None, "Monthly (by weekday) recurrence: select a day of the week."
            if not (0 <= weekday <= 6):
                return None, "Monthly (by weekday) recurrence: day of the week must be Monday-Sunday."
            try:
                nth = int((nth_ordinal_str or "").strip())
            except ValueError:
                return None, "Monthly (by weekday) recurrence: select 1st-5th or Last."
            if nth != -1 and not (1 <= nth <= 5):
                return None, "Monthly (by weekday) recurrence: select 1st-5th or Last."
            recurrence["weekday"] = weekday
            recurrence["nth"] = nth
        elif recurrence_type == "yearly":
            try:
                month = int((recurrence_month_str or "").strip())
            except ValueError:
                return None, "Yearly recurrence: select a month."
            if not (1 <= month <= 12):
                return None, "Yearly recurrence: month must be between 1 and 12."
            try:
                day = int((days_of_month_str or "").strip())
            except ValueError:
                return None, "Yearly recurrence: enter a day of the month (1-31)."
            if not (1 <= day <= 31):
                return None, "Yearly recurrence: day of the month must be between 1 and 31."
            recurrence["month"] = month
            recurrence["day_of_month"] = day
        else:  # interval
            if interval_unit not in ("minutes", "hours"):
                return None, "Interval recurrence: unit must be minutes or hours."
            try:
                interval_value = int((interval_value_str or "").strip())
            except ValueError:
                return None, "Interval recurrence: enter a whole number."
            # Checked in actual MINUTES (not the raw value as typed) --
            # a value of 0 (or negative) is invalid regardless of unit,
            # but phrasing the floor itself in minutes is what lets one
            # check cover both units correctly: an hours-based rule can
            # never actually be too small (1 hour is already 60
            # minutes), so this only ever really bites the minutes
            # unit -- see recurrence.py's own MIN_INTERVAL_MINUTES for
            # why 1 is the floor and why there's no separate, stricter
            # backend-only minimum stacked on top of it.
            if _recurrence.interval_to_minutes(interval_unit, interval_value) < _recurrence.MIN_INTERVAL_MINUTES:
                return None, (
                    f"Interval recurrence: the interval must be at least "
                    f"{_recurrence.MIN_INTERVAL_MINUTES} minute.")
            recurrence["interval_unit"] = interval_unit
            recurrence["interval_value"] = interval_value

        end_type = end_type or "never"
        if end_type not in ("never", "count", "date"):
            return None, "Unknown recurrence end type."
        recurrence["end_type"] = end_type

        if end_type == "count":
            try:
                count = int((end_count_str or "").strip())
            except ValueError:
                return None, "Enter how many times the schedule should run."
            if count < 1:
                return None, "Number of times to run must be at least 1."
            recurrence["end_count"] = count
        elif end_type == "date":
            try:
                end_date = _parse_date_fields(end_day, end_month, end_year, "Recurrence end date")
            except ValueError as e:
                return None, str(e)
            if end_date is None:
                return None, "Enter a day, month, and year for the recurrence to end on."
            recurrence["end_date"] = end_date

        raw_excluded = (excluded_dates_str or "").strip()
        if raw_excluded:
            excluded_dates = set()
            for part in raw_excluded.split(","):
                part = part.strip()
                if not part:
                    continue
                try:
                    excluded_dates.add(datetime.strptime(part, "%d-%m-%Y").date())
                except ValueError:
                    return None, (
                        f"Excluded dates: '{part}' isn't a valid DD-MM-YYYY date "
                        f"-- separate multiple dates with commas, e.g. "
                        f"25-12-2026, 31-12-2026.")
            recurrence["excluded_dates"] = excluded_dates

        return recurrence, ""

    def cancel_scheduled_items(self, tokens: list):
        """Cancels (removes from the table) every given token that
        isn't currently mid-run -- a scheduled entry that's already
        running is deliberately left alone: cancelling a *schedule*
        means "don't start this", not "kill whatever's already using
        the mouse/keyboard right now" (Stop, on Play/Queue, already
        exists for that, and ripping out from under an in-progress
        automated action mid-click/mid-keystroke is a far riskier
        thing to do silently from a checkbox than just declining to
        cancel it). Remaining items keep their own relative order;
        their displayed IDs (see _schedule_state_dict) simply
        renumber themselves from that new, shorter list."""
        token_set = set(tokens or [])
        self._schedule_cancel_error = ""
        with self._schedule_lock:
            before = len(self._scheduled_items)
            still_running = [t for t in token_set
                              if any(i["token"] == t and i["status"] == "running"
                                     for i in self._scheduled_items)]
            self._scheduled_items = [
                item for item in self._scheduled_items
                if not (item["token"] in token_set and item["status"] != "running")
            ]
            cancelled = before - len(self._scheduled_items)
        if still_running:
            self._schedule_cancel_error = (
                "One or more selected items are already running and can't be "
                "cancelled -- use the STOP RUNNING ITEM button below (or Stop "
                "on the Play/Queue section) to stop it instead.")
        if cancelled:
            self._schedule_toast = f"Cancelled {cancelled} scheduled item(s)."
            self._clear_toast_soon("_schedule_toast")
            if self._scheduled_items:
                _schedule_persistence.save_scheduled_items(self._scheduled_items)
            else:
                _schedule_persistence.clear_scheduled_items()
        self._push_schedule_state()
        return {"ok": True, "cancelled": cancelled}

    def pause_scheduled_items(self, tokens: list):
        """Skips selected items entirely in the worker loop -- their
        own start_at is left completely untouched while paused, so
        resuming later has a real, meaningful "how stale is this now"
        question to answer (see resume_scheduled_items below), rather
        than silently drifting. A running item can't be paused, same
        reasoning as cancel_scheduled_items' own refusal to touch one:
        it's already committed to finishing this run, and "paused"
        needs to mean "hasn't started", not "interrupt something
        already in progress" -- Stop already exists for that."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        token_set = set(tokens or [])
        paused = 0
        with self._schedule_lock:
            for item in self._scheduled_items:
                if item["token"] in token_set and item["status"] not in ("running", "paused"):
                    item["status"] = "paused"
                    paused += 1
            if paused:
                _schedule_persistence.save_scheduled_items(self._scheduled_items)
        if paused:
            self._schedule_toast = f"Paused {paused} scheduled item(s)."
            self._clear_toast_soon("_schedule_toast")
        self._push_schedule_state()
        return {"ok": True, "paused": paused}

    def resume_scheduled_items(self, tokens: list):
        """The inverse of pause_scheduled_items -- but deliberately
        NOT just "set status back to waiting and let the worker figure
        it out". Real time may have genuinely passed while paused,
        past a one-shot item's own window, or past one or more of a
        recurring item's own occurrences -- resuming must never
        silently fire something the instant it's noticed again, for
        the exact same safety reason schedule_persistence.py's own
        "missed" treatment (one-shot) and fast-forwarding (recurring)
        exist for a stale item found on app restart: the environment
        could be completely different from whenever this was actually
        due, and no one is necessarily watching for it to fire right
        this second. See recurrence.py's own fast_forward_recurrence
        for the shared step-forward logic reused here -- the identical
        underlying situation (real time passed with nothing checking
        on this item), just triggered by a deliberate pause instead of
        the app being closed."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        token_set = set(tokens or [])
        now = datetime.now()
        resumed = 0
        with self._schedule_lock:
            for item in self._scheduled_items:
                if item["token"] not in token_set or item["status"] != "paused":
                    continue
                resumed += 1
                window_end = item.get("stop_at") or item["start_at"]
                if window_end > now:
                    item["status"] = "waiting"
                    continue
                if item.get("recurrence"):
                    original_start = item["start_at"]
                    next_start = _recurrence.fast_forward_recurrence(
                        item["recurrence"], original_start, now)
                    if next_start is None:
                        # The recurrence itself ran out somewhere in
                        # the paused gap -- removed here rather than
                        # left behind stuck on "paused" forever with
                        # nothing left to wait for.
                        item["status"] = "cancelled_internal_marker"
                    else:
                        if item.get("stop_at") is not None:
                            item["stop_at"] = item["stop_at"] + (next_start - original_start)
                        item["start_at"] = next_start
                        item["status"] = "waiting"
                else:
                    # One-shot, and its own window already passed while
                    # paused -- same "missed" treatment (not silently
                    # fired, not silently dropped either) a stale
                    # one-shot item gets on app restart.
                    item["status"] = "missed"
            self._scheduled_items = [
                i for i in self._scheduled_items if i["status"] != "cancelled_internal_marker"
            ]
            if self._scheduled_items:
                _schedule_persistence.save_scheduled_items(self._scheduled_items)
            else:
                _schedule_persistence.clear_scheduled_items()
        if resumed:
            self._schedule_toast = f"Resumed {resumed} scheduled item(s)."
            self._clear_toast_soon("_schedule_toast")
            self._ensure_schedule_worker_running()
        self._push_schedule_state()
        return {"ok": True, "resumed": resumed}

    def stop_running_scheduled_item(self):
        """The Stop button's counterpart to cancel_scheduled_items'
        own deliberate refusal to touch a running item -- see that
        method's docstring for why cancelling and stopping are kept
        as two clearly separate actions rather than one that silently
        does either depending on status. This is the "stop it midway,
        the way Stop on Play/Queue already would" action, available
        directly from Schedule too, rather than needing to switch over
        to whichever of those two sections happens to be the one
        actually running right now.

        Both stop_play/stop_queue only *signal* a stop -- the
        currently-running item's own worker thread notices and exits
        on its own time, which is what lets _schedule_worker (already
        blocked in a join() on that same thread) naturally continue on
        to its own item-removal/next-item logic once that happens, the
        exact same path a normal completion already takes. Nothing
        else needs to happen here beyond sending that same signal.
        """
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        with self._schedule_lock:
            running = any(item["status"] == "running" for item in self._scheduled_items)
        if not running:
            return {"ok": False}
        if self._playing:
            self.stop_play()
        if self._queue_playing:
            self.stop_queue()
        self._schedule_toast = "Stopping the running scheduled item..."
        self._push_schedule_state()
        self._clear_toast_soon("_schedule_toast")
        return {"ok": True}

    def resume_persisted_schedule(self):
        """Starts the schedule worker back up if anything was restored
        from a previous session's persisted schedule (see
        schedule_persistence.py) and is still actually pending (a
        "waiting" item -- something already marked "missed" on load
        needs a person to look at it, not a worker thread trying to
        run it). Deliberately NOT called from inside __init__ itself:
        __init__ hasn't finished setting up every field the worker
        thread's own loop reads (self._playing, self._log, and so on)
        by the time it would still be running, and this starts a real
        background thread immediately -- a genuine race condition, not
        just a style preference. Called once, right after Api() is
        fully constructed, from both the normal GUI launch and the
        headless background launch (see tray.py) -- schedule resumption
        must work the same way regardless of whether a window ever
        actually opens this session."""
        if any(item.get("status") == "waiting" for item in self._scheduled_items):
            self._ensure_schedule_worker_running()

    def _ensure_schedule_worker_running(self):
        if self._schedule_worker_thread is not None and self._schedule_worker_thread.is_alive():
            return
        thread = threading.Thread(target=self._schedule_worker, daemon=True)
        self._schedule_worker_thread = thread
        thread.start()

    def _notify_schedule_item(self, message: str) -> None:
        """Tries a real OS-level notification via the tray icon first
        -- see tray.py's own module docstring on why that matters when
        no window is open at all, which is headless/background mode's
        whole point -- falling back to the existing in-app floating
        toast when no tray is currently running (background mode isn't
        enabled, or the tray itself failed to start; see launch()'s
        own comment on why a tray icon is never created at all unless
        that was explicitly turned on). The fallback is what keeps
        "always notify" genuinely true for someone who never opted
        into background mode, with the same honest limitation the
        floating-toast system already has everywhere else it's used:
        it only helps if the window happens to be open to see it.

        Also marks a pending-notification flag the tray's own Open
        action checks (see _tray_open) -- clicking the tray icon after
        a schedule notification jumps straight to the Schedule screen,
        the practical stand-in this project settled on for "click the
        notification" (see tray.py's own module docstring on why the
        notification bubble itself can't carry a click action at
        all)."""
        self._schedule_notification_pending = True
        if self._tray is not None and self._tray.notify(message, title="memory_asst"):
            return
        self._show_floating_toast(message, kind="info")

    def _schedule_item_label(self, item: dict) -> str:
        return item.get("name") or ("this task" if item.get("kind") == "task" else "this queue")

    _SCHEDULE_RUN_HISTORY_LIMIT = 5

    def _schedule_item_run_history(self, item: dict) -> list:
        """The last few real runs of this specific scheduled item,
        newest first -- not new data of its own, just a filtered view
        over what the Activity Log already records for every run (see
        _run_scheduled_item's own log.start calls). Matched by name +
        the specific action/section each kind logs under: a task-kind
        item logs as section="schedule", action="Play (scheduled)"
        (see _run_scheduled_item's own task branch); a queue-kind item
        goes through play_queue(), which logs as section="queue",
        action="Play Tasks" regardless of whether it was triggered by
        Schedule or a manual Queue-screen click -- matching on name is
        the closest available correlation for queues specifically
        (there's no per-scheduled-item ID threaded through play_queue
        today), so a queue's own history can, in principle, include a
        manual run alongside its scheduled ones -- treated as
        acceptable rather than a bug: "the last few times this queue
        actually ran" is still meaningful information either way, not
        wrong information.

        Never raises -- a malformed log entry or missing field must
        not break the Schedule screen's own state push over what's
        purely supplementary display information."""
        name = item.get("name")
        if not name:
            return []
        if item.get("kind") == "task":
            wanted_section, wanted_action = "schedule", "Play (scheduled)"
        else:
            wanted_section, wanted_action = "queue", "Play Tasks"

        history = []
        try:
            for entry in self._log.entries_desc():
                if entry.section != wanted_section or entry.action != wanted_action:
                    continue
                if entry.name != name:
                    continue
                history.append({
                    "status": entry.status,
                    "startedAt": entry.started_at.strftime("%d-%m-%Y %I:%M %p"),
                    "description": entry.description,
                })
                if len(history) >= self._SCHEDULE_RUN_HISTORY_LIMIT:
                    break
        except Exception:
            return []
        return history

    def _item_priority(self, item: dict) -> str:
        """The CURRENT priority of whatever this scheduled item points
        to -- looked up live from the recorded-tasks/saved-queues
        cache by path, not snapshotted at schedule-creation time, so
        changing a task's or queue's own priority later (Edit Task, or
        re-saving a queue) also affects any of its already-scheduled
        future runs, the same "always reflects the current file"
        reasoning _schedule_state_dict's own name lookup already
        uses. Falls back to the safe bottom tier if the referenced
        task/queue can't be found at all (deleted since being
        scheduled, say) -- same reasoning as an unset priority
        anywhere else in this feature."""
        cache = self._recorded_tasks_cache if item.get("kind") == "task" else self._saved_queues_cache
        for entry in cache:
            if entry["path"] == item.get("path"):
                return entry.get("priority", _DEFAULT_PRIORITY)
        return _DEFAULT_PRIORITY

    def _skip_scheduled_item_for_lock(self, item: dict, now: datetime) -> str:
        """Called (with _schedule_lock already held) from
        _schedule_worker's own due_candidates handling, once per item
        that's due to run RIGHT NOW but won't be, because the OS
        session is locked (see session_lock.py's own docstring for why
        that matters at all). Mutates `item` in place and returns its
        display label, for the caller's own log/notify messages fired
        once the lock is released.

        A recurring item is fast-forwarded to its next real occurrence
        -- the exact same step-forward logic (and same "don't wait and
        retry, just move on" reasoning) _schedule_worker's own expired-
        item handling and schedule_persistence.py's own reboot catch-up
        already use for the identical underlying situation (real time
        due, nothing usable happened). A one-shot item is marked
        "missed" -- the existing terminal state a stale one-shot item
        already gets on reboot or after a pause outlasted its own
        window -- rather than a brand new status, so every existing
        piece of plumbing that already knows how to handle "missed"
        (the skip-check just above in _schedule_worker, Cancel
        Schedule, schedule_persistence's own save/load round-trip)
        keeps working unchanged. `missed_reason` is set alongside it
        purely for _schedule_state_dict's own display text -- the
        person looking at the Schedule table should be able to tell
        THIS missed item apart from the ordinary "the app was closed"
        kind at a glance, not just from the Logs screen."""
        label = self._schedule_item_label(item)
        if item.get("recurrence"):
            original_start = item["start_at"]
            next_start = _recurrence.fast_forward_recurrence(
                item["recurrence"], original_start, now)
            if next_start is None:
                # The recurrence itself ran out exactly at this due
                # occurrence -- removed the same way every other
                # "recurrence ended" path in this file already is.
                item["status"] = "cancelled_internal_marker"
            else:
                if item.get("stop_at") is not None:
                    item["stop_at"] = item["stop_at"] + (next_start - original_start)
                item["start_at"] = next_start
                item["status"] = "waiting"
        else:
            item["status"] = "missed"
            item["missed_reason"] = "session_locked"
        return label

    def _schedule_worker(self):
        """Runs continuously (checking once a second) for as long as
        anything is left in _scheduled_items -- started the first time
        schedule_selected_items adds an item, and exits on its own once
        the list empties out again (a later call restarts it fresh).
        See this section's own module-level comment for the conflict-
        handling rules this enforces."""
        while True:
            item_to_run = None
            starting_soon_messages = []
            starting_now_messages = []
            expired_messages = []
            # Labels for items due to run right now but skipped instead
            # because the OS session was locked -- see
            # _skip_scheduled_item_for_lock's own docstring. Kept apart
            # from expired_messages (a different situation: THAT'S
            # "no automation slot was ever free"; this is "a slot WAS
            # free, but running against a locked session would have
            # been pointless/misleading").
            locked_skip_labels = []
            # Parallel label lists for the unified notifications.py
            # system (see that module's own docstring) -- kept
            # separate from the tray/toast message lists above since
            # notifications.notify needs a plain task/queue NAME per
            # event, not a pre-formatted sentence, and has its own
            # independent per-event-type enable/disable settings.
            notify_about_to_start_labels = []
            notify_started_labels = []
            with self._schedule_lock:
                if not self._scheduled_items:
                    self._schedule_worker_thread = None
                    return
                now = datetime.now()
                changed = False
                automation_busy = self._any_automation_active()
                # Collected rather than acted on immediately -- when
                # automation is free and MULTIPLE items are due at
                # once, which one actually gets to run is a genuine
                # decision (priority tier first, earliest-scheduled as
                # the tiebreaker within a tier -- see the sort right
                # after this loop), not just "whichever happened to
                # come first in this list's own insertion order",
                # which is all a single pass with an immediate break
                # could ever express.
                due_candidates = []
                live_tokens = {item["token"] for item in self._scheduled_items}
                # Tokens for items that no longer exist (finished,
                # cancelled) don't need to keep being tracked -- see
                # __init__'s own comment on why this set isn't
                # persisted across a restart either way.
                self._schedule_notified_tokens &= live_tokens
                for item in self._scheduled_items:
                    if item["status"] in ("running", "paused", "missed", "expired", "preempted"):
                        # "preempted" is a transient state the watcher
                        # thread owns exclusively -- it flips back to
                        # "running" itself once the interrupting item
                        # finishes (see _preemption_watcher). The main
                        # loop must never touch an item in this state.
                        # "missed"/"expired" are terminal, informational
                        # states -- something the person needs to see
                        # and explicitly clear (Cancel Schedule), not
                        # something the worker should ever revisit and
                        # silently promote back to "running" just
                        # because its own stale start_at still reads
                        # as "due". Reported real bug this closes:
                        # without this, an item resumed into "missed"
                        # (see resume_scheduled_items) got immediately
                        # re-examined by this same loop on its very
                        # next iteration and incorrectly fired anyway,
                        # since "missed" wasn't yet a recognized skip
                        # state.
                        continue
                    # Lead-time notification check -- independent of
                    # the status-transition logic below (an item can
                    # be "waiting" AND inside its own lead window at
                    # the same time); see _SCHEDULE_NOTIFICATION_LEAD_
                    # SECONDS and _notify_schedule_item's own
                    # docstring. A negative-or-zero remaining time
                    # here still counts (see that constant's own
                    # comment: notify late rather than not at all for
                    # something scheduled with less lead time than the
                    # default already remaining).
                    seconds_until_start = (item["start_at"] - now).total_seconds()
                    if (seconds_until_start <= _SCHEDULE_NOTIFICATION_LEAD_SECONDS
                            and item["token"] not in self._schedule_notified_tokens):
                        self._schedule_notified_tokens.add(item["token"])
                        minutes = max(1, round(seconds_until_start / 60))
                        starting_soon_messages.append(
                            f"'{self._schedule_item_label(item)}' starts in about "
                            f"{minutes} minute{'s' if minutes != 1 else ''}.")
                        notify_about_to_start_labels.append(self._schedule_item_label(item))
                    if item["start_at"] <= now:
                        if automation_busy:
                            # Reported real gap this closes: an item
                            # stuck here had no deadline check at all
                            # -- it would wait indefinitely for a turn,
                            # even long past its own optional stop_at
                            # deadline, with nothing ever telling the
                            # person it had effectively missed its own
                            # slot. Only affects items that HAVE an
                            # explicit stop_at -- an open-ended item
                            # with none correctly keeps waiting exactly
                            # as before, since there's no deadline to
                            # have missed at all.
                            if item.get("stop_at") is not None and item["stop_at"] <= now:
                                if item.get("recurrence"):
                                    original_start = item["start_at"]
                                    next_start = _recurrence.fast_forward_recurrence(
                                        item["recurrence"], original_start, now)
                                    if next_start is None:
                                        # The recurrence itself ran out
                                        # -- removed via the same
                                        # marker-then-filter approach
                                        # resume_scheduled_items uses,
                                        # since a list can't safely be
                                        # mutated by identity while
                                        # this same for loop is
                                        # iterating over it.
                                        item["status"] = "cancelled_internal_marker"
                                    else:
                                        item["stop_at"] = item["stop_at"] + (next_start - original_start)
                                        item["start_at"] = next_start
                                        item["status"] = "waiting"
                                    expired_messages.append(
                                        f"'{self._schedule_item_label(item)}' missed its own "
                                        "window waiting for another task/queue to finish -- "
                                        "moved on to its next scheduled time.")
                                else:
                                    item["status"] = "expired"
                                    expired_messages.append(
                                        f"'{self._schedule_item_label(item)}' expired -- it "
                                        "never got a turn before its own deadline.")
                                changed = True
                            elif item["status"] != "waiting_for_resource":
                                item["status"] = "waiting_for_resource"
                                changed = True
                        else:
                            due_candidates.append(item)
                    elif item["status"] != "waiting":
                        item["status"] = "waiting"
                        changed = True

                if due_candidates:
                    # Priority tier first (Extreme before High before
                    # Medium before Low -- see task.py's own
                    # PRIORITY_ORDER), earliest-scheduled as the
                    # tiebreaker within the same tier. Looked up live
                    # via _item_priority rather than snapshotted at
                    # schedule-creation time, so changing a task's or
                    # queue's own priority later also affects any of
                    # its already-scheduled future runs.
                    due_candidates.sort(
                        key=lambda i: (_PRIORITY_ORDER.get(self._item_priority(i), len(_PRIORITY_LEVELS)),
                                       i["start_at"]))
                    # A locked session gets exactly one check here, for
                    # every due candidate at once, rather than one
                    # check per candidate -- if the session is locked
                    # right now, it's locked for all of them; nothing
                    # is started this tick regardless of how many items
                    # were due. See session_lock.py's own docstring for
                    # the detection itself and its fail-open (None ==
                    # "assume not locked") contract, honored here by
                    # treating anything other than an explicit True as
                    # "go ahead and run normally".
                    if _session_lock.is_session_locked() is True:
                        for due_item in due_candidates:
                            locked_skip_labels.append(
                                self._skip_scheduled_item_for_lock(due_item, now))
                        changed = True
                    else:
                        chosen = due_candidates[0]
                        chosen["status"] = "running"
                        item_to_run = chosen
                        changed = True
                        starting_now_messages.append(
                            f"'{self._schedule_item_label(chosen)}' is starting now.")
                        notify_started_labels.append(self._schedule_item_label(chosen))

                self._scheduled_items = [
                    i for i in self._scheduled_items if i["status"] != "cancelled_internal_marker"
                ]
                if changed:
                    self._push_schedule_state()
                    if self._scheduled_items:
                        _schedule_persistence.save_scheduled_items(self._scheduled_items)
                    else:
                        _schedule_persistence.clear_scheduled_items()
            # Fired outside the lock -- notify() can involve real OS
            # calls (see tray.py's own TrayController.notify), which
            # shouldn't happen while holding _schedule_lock and
            # blocking every other thread that needs it (including,
            # notably, this same worker's next iteration).
            for message in starting_soon_messages:
                self._notify_schedule_item(message)
            for message in starting_now_messages:
                self._notify_schedule_item(message)
            for message in expired_messages:
                self._notify_schedule_item(message)
            for label in locked_skip_labels:
                self._notify_schedule_item(
                    f"'{label}' was skipped -- the PC session was locked when it was due to start.")
            # notifications.py's own unified desktop/webhook system --
            # additive alongside the existing tray/toast messages just
            # above, never replacing them (see this module's own
            # docstring: this app's existing in-app toast/sound calls
            # keep working exactly as before regardless of these
            # settings).
            for label in notify_about_to_start_labels:
                self._notify("about_to_start", label)
            for label in notify_started_labels:
                self._notify("started", label)
            for label in locked_skip_labels:
                self._notify(
                    "failed", label, details={"reason": "session_locked"},
                    message_override=(
                        f"'{label}' was skipped -- the PC session was locked when it "
                        "was due to start."))
                self._log.log_instant(
                    label, "Schedule Skipped -- Session Locked",
                    "The PC session was locked when this was due to start -- skipped "
                    "rather than run against a lock screen (input would have landed "
                    "nowhere, and any screenshot would have shown the lock screen "
                    "itself, not the real desktop). A recurring item moves on to its "
                    "next scheduled occurrence; a one-time item is marked missed.",
                    "schedule", status="failed")
            if locked_skip_labels:
                self._push_log_state()
            if item_to_run is not None:
                # Blocks until this one item's own run fully finishes --
                # what actually guarantees only one scheduled item is
                # ever mid-run at a time, the same way _schedule_lock
                # guarantees only one thread is ever inspecting/mutating
                # _scheduled_items at a time.
                self._run_scheduled_item(item_to_run)
                with self._schedule_lock:
                    self._advance_or_remove_finished_item(item_to_run)
                    self._push_schedule_state()
                    if self._scheduled_items:
                        _schedule_persistence.save_scheduled_items(self._scheduled_items)
                    else:
                        _schedule_persistence.clear_scheduled_items()
            else:
                # Pushed every second regardless of whether anything's
                # status actually changed -- this is what makes the
                # Schedule table's own "time remaining" countdowns
                # actually tick down live rather than only updating at
                # the handful of moments a status transition happens.
                self._push_schedule_state()
                time.sleep(1.0)

    def _advance_or_remove_finished_item(self, item: dict):
        """Called (with _schedule_lock already held) right after an
        item's own run has fully finished -- decides whether it just
        finished for good (remove it, the original one-shot behavior,
        unchanged for any item with no recurrence at all) or needs to
        be rescheduled for its own next occurrence instead (a
        recurring item that hasn't ended yet).

        Recomputing start_at/stop_at here, rather than the moment the
        item was first created, is what lets a recurring item survive
        indefinitely as the SAME dict/token in _scheduled_items -- the
        Scheduled Items table shows one persistent row per recurring
        rule, not a new one appearing after every single run."""
        recurrence = item.get("recurrence")
        if not recurrence:
            self._scheduled_items = [i for i in self._scheduled_items if i is not item]
            return

        recurrence["occurrences"] = recurrence.get("occurrences", 0) + 1
        next_start = _recurrence.compute_next_occurrence(item["start_at"], recurrence)
        if next_start is None:
            # The recurrence itself has ended (an occurrence-count or
            # end-date limit reached) -- removed exactly like a
            # one-shot item finishing, not left behind as a dead,
            # never-running row.
            self._scheduled_items = [i for i in self._scheduled_items if i is not item]
            return

        # Overlap protection -- interval recurrence only (every N
        # minutes/hours; see recurrence.py's own MIN_INTERVAL_MINUTES).
        # Every other recurrence type here has always had a minimum gap
        # of a full day between occurrences, far longer than any real
        # task/queue run could plausibly take, so next_start being
        # already due (or overdue) by the time the run that JUST
        # finished actually wraps up was never a real possibility for
        # them. An interval rule has no such guarantee: a run that
        # takes longer than its own interval means the plain next
        # occurrence computed above can already be in the past. Firing
        # it anyway wouldn't be a second CONCURRENT run (this worker
        # only ever runs one item at a time -- see _schedule_worker's
        # own comment on why blocking here is what enforces that), but
        # it WOULD mean firing again immediately, back to back, with no
        # real gap at all -- silently ignoring the interval the person
        # actually configured. Skipped instead, logged the same way
        # schedule_persistence.py's own reboot catch-up already is, and
        # fast-forwarded (reusing that exact same step-forward logic)
        # to the next occurrence that's genuinely still in the future.
        if recurrence.get("type") == "interval":
            now = datetime.now()
            if next_start <= now:
                caught_up = _recurrence.fast_forward_recurrence(recurrence, next_start, now)
                if caught_up is None:
                    self._log.log_instant(
                        item.get("name", ""), "Schedule Occurrence Skipped",
                        "Its own run took longer than its recurrence interval, and the "
                        "recurrence itself ran out while catching back up to a real "
                        "future time -- removed.",
                        "schedule", status="cancelled")
                    self._scheduled_items = [i for i in self._scheduled_items if i is not item]
                    return
                self._log.log_instant(
                    item.get("name", ""), "Schedule Occurrence Skipped",
                    "Its own run took longer than its recurrence interval -- one or "
                    "more already-due occurrences were skipped rather than starting "
                    "a second run before the first one finished; fast-forwarded to "
                    "its next real occurrence.",
                    "schedule")
                next_start = caught_up

        # stop_at (if this item ever had one) shifts by the exact same
        # delta as start_at, preserving whatever run-duration window
        # was originally configured for every future occurrence too --
        # not just carried over as a now-stale absolute timestamp from
        # the very first run.
        if item.get("stop_at") is not None:
            item["stop_at"] = item["stop_at"] + (next_start - item["start_at"])
        item["start_at"] = next_start
        item["status"] = "waiting"

    def _task_allows_interrupt(self, path: str) -> bool:
        """Live lookup of a task's own allow_interrupt opt-in, same
        "always reflects the current file, never a snapshot" reasoning
        _item_priority already uses -- toggling this in Edit Task
        takes effect for any of that task's already-scheduled future
        runs too, not just newly-scheduled ones."""
        for entry in self._recorded_tasks_cache:
            if entry["path"] == path:
                return bool(entry.get("allowInterrupt", False))
        return False

    def _run_preempting_task(self, task_path: Path):
        """Runs a single higher-priority task to completion via a
        throwaway, fully isolated Player instance -- deliberately NOT
        the shared self._playing/_play_pause_event/etc. state the Play
        screen itself uses, since that state is already "owned" by
        whatever task this is preempting (see _preemption_watcher just
        below). Reusing the shared state here would require it to
        represent two concurrent play sessions at once, which nothing
        else in this app currently needs to do -- this isolated path
        is the deliberate, scoped-down alternative for this first
        version of preemption specifically. Known, deliberate
        limitation: the interrupting task does not show up on the Play
        screen while it runs, and always plays exactly once (no
        repeat-count loop, no stop-deadline) regardless of how it was
        itself configured when scheduled -- getting the paused task
        back its own turn as soon as possible matters more here than
        replicating every Play-screen feature for the interrupter.
        Never raises -- a failure loading or running the interrupting
        task must not prevent the paused task from being resumed
        afterward."""
        try:
            task = Task.load(task_path)
        except (OSError, ValueError, KeyError):
            return
        try:
            # Same "remember location" disk-persistence wiring as the
            # Play/Queue workers -- a single call here (no repeat
            # loop, matching this method's own "always plays exactly
            # once" scope), so the snapshot/compare wraps just this
            # one play() call directly rather than a loop around it.
            location_snapshot = snapshot_known_locations(task.events)
            Player().play(task.events, stop_event=threading.Event(), task_name=task.name,
                          task_dir=Path(task_path).parent)
            if known_locations_changed(task.events, location_snapshot):
                task.save(task_path)
        except Exception:
            pass

    def _preemption_watcher(self, running_item: dict, stop_signal: threading.Event):
        """Runs alongside a task-type scheduled item's own play thread
        -- only ever spawned at all if that specific task opted in to
        allow_interrupt (see task.py's own docstring on why this is
        per-task, checked live via _task_allows_interrupt, not a
        single global switch). Polls for a higher-priority item
        becoming due; if one shows up, pauses this task at its own
        next clean step boundary (see player.py's own pause_event
        handling -- always between actions, never mid-click/mid-
        keystroke), runs the higher-priority one to completion via an
        isolated player (_run_preempting_task), then resumes exactly
        where this one left off.

        This is the real mechanism the "Allow this task to be
        interrupted..." checkbox's own risk warning describes: while
        paused, the interrupting task can change window focus, close
        windows, or otherwise alter the desktop, and this task's own
        remaining steps resume into whatever that leaves behind, not
        necessarily what they were originally recorded against."""
        running_priority_rank = _PRIORITY_ORDER.get(
            self._item_priority(running_item), len(_PRIORITY_LEVELS))
        while not stop_signal.is_set():
            stop_signal.wait(0.5)
            if stop_signal.is_set():
                break
            if self._play_paused:
                # Already preempted once and still working through
                # that -- never try to stack a second preemption on
                # top of one already in progress.
                continue

            interrupter = None
            with self._schedule_lock:
                candidates = [
                    i for i in self._scheduled_items
                    if i is not running_item
                    and i.get("status") == "waiting_for_resource"
                    # Queues aren't supported as PREEMPTORS in this
                    # first version -- only as the thing being
                    # preempted is task-only too (see the caller's own
                    # guard before this watcher is ever spawned at
                    # all). A queue's own multi-task run has no single
                    # clean isolated-player equivalent the way one
                    # task does.
                    and i.get("kind") == "task"
                    and (_PRIORITY_ORDER.get(self._item_priority(i), len(_PRIORITY_LEVELS))
                         < running_priority_rank)
                ]
                if candidates:
                    candidates.sort(key=lambda i: (
                        _PRIORITY_ORDER.get(self._item_priority(i), len(_PRIORITY_LEVELS)),
                        i["start_at"]))
                    interrupter = candidates[0]
                    # Claimed immediately, inside the same lock this was
                    # found under -- keeps the main worker loop's own
                    # due_candidates pass (which also only runs with
                    # this same lock held) from ever picking this same
                    # item up a second time.
                    interrupter["status"] = "running"
            if interrupter is None:
                continue

            self._play_pause_event.set()
            for _ in range(40):  # up to ~10s to actually reach a checkpoint and pause
                if self._play_paused or stop_signal.is_set():
                    break
                time.sleep(0.25)

            with self._schedule_lock:
                running_item["status"] = "preempted"
            self._push_schedule_state()
            self._log.log_instant(
                self._schedule_item_label(running_item), "Preempted",
                f"Paused for higher-priority item "
                f"'{self._schedule_item_label(interrupter)}'.", "schedule")
            self._push_log_state()

            self._run_preempting_task(Path(interrupter["path"]))
            with self._schedule_lock:
                self._advance_or_remove_finished_item(interrupter)
                self._push_schedule_state()
                if self._scheduled_items:
                    _schedule_persistence.save_scheduled_items(self._scheduled_items)
                else:
                    _schedule_persistence.clear_scheduled_items()

            self._play_pause_event.clear()
            self._play_paused = False
            with self._schedule_lock:
                running_item["status"] = "running"
            self._push_schedule_state()
            self._log.log_instant(
                self._schedule_item_label(running_item), "Resumed",
                "Resumed after the higher-priority item finished.", "schedule")
            self._push_log_state()

    def _schedule_lock_watcher(self, stop_signal: threading.Event):
        """Runs alongside a SCHEDULED item's own play/queue thread (see
        _run_scheduled_item, the only caller), polling roughly once a
        second for the OS session becoming locked partway through an
        unattended run -- see session_lock.py's own docstring for why
        that matters (simulated input lands nowhere against a locked
        desktop, and a screenshot taken then would show the lock
        screen itself). Deliberately checks is_session_locked() only
        while THIS run is active, not continuously -- a lightweight
        poll for the handful of minutes a run actually takes, not a
        standing background cost for the whole time the app is open.

        On detecting a lock, sets self._schedule_run_lock_abort (which
        _run_scheduled_item checks once its own thread.join() returns,
        to report and log this run as FAILED rather than however
        stop_event alone would otherwise be interpreted -- see that
        method's own finally block) and signals whichever stop_event(s)
        are actually in play for this run's own kind. Deliberately
        reuses the exact SAME stop_event(s) a manual Stop click on
        Play/Queue already signals -- Player.play()'s own step loop
        already checks stop_event between every action (see player.py),
        so this aborts at the very next clean step boundary rather than
        needing a second, parallel way to cut playback short. Harmless
        to set an event for a kind that isn't actually running right
        now (e.g. setting _queue_stop_event during a task-kind run) --
        nothing is listening to it either way.

        None (detection unavailable -- see session_lock.py's own fail-
        open reasoning) is treated as "not locked", same as everywhere
        else this is checked: this watcher must never become a second
        way for a scheduled run to silently stop making progress, on
        top of the very thing it exists to catch."""
        while not stop_signal.wait(1.0):
            if _session_lock.is_session_locked() is True:
                self._schedule_run_lock_abort = True
                if self._play_stop_event is not None:
                    self._play_stop_event.set()
                if self._queue_stop_event is not None:
                    self._queue_stop_event.set()
                if self._queue_current_entry_stop_event is not None:
                    self._queue_current_entry_stop_event.set()
                return

    def _run_scheduled_item(self, item: dict):
        """Actually runs one scheduled item, reusing the exact same
        Play/Queue engine (and all of its existing loop/special-action/
        logging machinery) the interactive Play and Queue screens use,
        rather than a separate, independently-maintained execution path
        -- see this section's own module-level comment. Blocks until
        that run finishes.

        Deliberately loads into the same _play_loaded_task/_task_queue
        the Play/Queue screens themselves show and can Stop from --
        meaning a scheduled run is fully visible while it's happening,
        not a hidden background process, the same way the existing
        Queue feature already "borrows" this same shared engine, just
        triggered by a schedule instead of a manual click.

        Also where notifications.py's own "about_to_end"/"completed"/
        "failed" events fire from (see that module's own docstring for
        the full unified desktop/webhook system -- "about_to_start"/
        "started" fire from _schedule_worker instead, above, since
        those two happen before this method is ever called). A
        successful load-then-run is "completed"; a load failure (bad/
        missing task.json) or an unhandled exception mid-run is
        "failed" -- both genuinely didn't finish, as opposed to
        finishing but with some individual steps reporting their own
        outcome (e.g. a Screen IR timeout), which is NOT a failure of
        this kind.

        Also where mid-run session-lock detection lives (see
        _schedule_lock_watcher's own docstring) -- deliberately only
        here, never for a manual Play/Queue click: someone actively
        watching a manual run could lock their own screen for a moment
        on purpose (stepping away, a company policy auto-lock) without
        meaning to abort anything, and is right there to notice and
        react if something genuinely goes wrong either way. A
        SCHEDULED run has, by definition, no one necessarily watching
        -- exactly the unattended situation this whole check exists
        for -- so only this method spawns the watcher."""
        label = self._schedule_item_label(item)
        succeeded = False
        self._schedule_run_lock_abort = False
        about_to_end_timer = None
        stop_at = item.get("stop_at")
        if stop_at is not None:
            lead_seconds = _notifications.load_settings()["leadTimeSeconds"]
            fire_in = (stop_at - datetime.now()).total_seconds() - lead_seconds
            if fire_in > 0:
                about_to_end_timer = threading.Timer(
                    fire_in, lambda: self._notify("about_to_end", label))
                about_to_end_timer.daemon = True
                about_to_end_timer.start()
        lock_watcher_stop = threading.Event()
        lock_watcher_thread = threading.Thread(
            target=self._schedule_lock_watcher, args=(lock_watcher_stop,), daemon=True)
        lock_watcher_thread.start()
        try:
            if item["kind"] == "task":
                result = self._load_play_task(Path(item["path"]))
                if not result.get("ok"):
                    return
                self._playing = True
                self._last_play_summary = ""
                self._play_loop_current = 0
                self._play_loop_total = item["repeat_count"]
                self._play_start_wait_display = ""
                self._play_stop_deadline_display = ""
                self._play_stop_deadline_at = item["stop_at"]
                self._play_stop_event = threading.Event()
                self._play_pause_event = threading.Event()
                self._play_paused = False
                self._play_current_action_index = 0
                self._play_image_recognition_outcomes = {}
                self._play_ocr_text_outcomes = {}
                self._play_log_id = self._log.start(
                    self._play_loaded_task.name, "Play (scheduled)",
                    f"{item['repeat_count']} loop(s).", "schedule")
                self._push_play_state()
                self._push_log_state()
                thread = threading.Thread(
                    target=self._play_worker,
                    args=(self._play_loaded_task, self._play_stop_event,
                          item["repeat_count"], None, item["stop_at"]),
                    daemon=True,
                )
                thread.start()

                # The preemption watcher (see its own docstring) only
                # ever gets spawned if THIS specific task opted in --
                # looked up live, not snapshotted, so a person flipping
                # this on/off in Edit Task affects an already-scheduled
                # run of it too.
                watcher_thread = None
                watcher_stop = None
                if self._task_allows_interrupt(item["path"]):
                    watcher_stop = threading.Event()
                    watcher_thread = threading.Thread(
                        target=self._preemption_watcher,
                        args=(item, watcher_stop),
                        daemon=True,
                    )
                    watcher_thread.start()

                thread.join()

                if watcher_thread is not None:
                    watcher_stop.set()
                    watcher_thread.join(timeout=2.0)
            else:  # "queue"
                result = self._load_saved_queue(Path(item["path"]))
                if not result.get("ok"):
                    return
                # Each queue entry keeps its own start/stop fields (set
                # when it was originally saved to the queue) -- unrelated
                # to this scheduled item's own start/stop, which only
                # ever governed *when the whole queue run begins*, not
                # each entry's individual timing within it.
                play_result = self.play_queue()
                if play_result.get("ok") and self._queue_thread is not None:
                    self._queue_thread.join()
            succeeded = True
        except Exception:
            # A scheduled run failing must never take the whole
            # scheduler thread down with it -- the next due item still
            # deserves its turn. (Task.load/queue-loading failures are
            # already handled above via each result's own "ok" check;
            # this is a last-resort net for anything else unexpected.)
            pass
        finally:
            if about_to_end_timer is not None:
                about_to_end_timer.cancel()
            lock_watcher_stop.set()
            lock_watcher_thread.join(timeout=2.0)
            if self._schedule_run_lock_abort:
                # Overrides whatever _play_finished/_queue_worker just
                # logged on their own (typically "cancelled", the same
                # status a manual Stop click produces, since this
                # reused that exact same stop_event -- see
                # _schedule_lock_watcher's own docstring) with the
                # specific, accurate reason: this wasn't a person
                # choosing to stop it, and it didn't just quietly
                # finish either. self._log.finish() is safe to call a
                # second time on the same entry -- it just overwrites
                # the status/description already set, same as any
                # other correction-after-the-fact in this codebase.
                log_id = self._play_log_id if item["kind"] == "task" else self._queue_log_id
                reason = ("The PC session became locked partway through this run -- "
                           "aborted immediately rather than continuing to click/type/"
                           "capture against a lock screen.")
                if log_id is not None:
                    self._log.finish(log_id, "failed", reason)
                    self._push_log_state()
                self._notify(
                    "failed", label, details={"reason": "session_locked_mid_run"},
                    message_override=(
                        f"'{label}' failed -- the PC session became locked partway "
                        "through the run."))
            else:
                self._notify("completed" if succeeded else "failed", label)

    def _schedule_state_dict(self) -> dict:
        by_path = {t["path"]: t["name"] for t in self._recorded_tasks_cache}
        by_qpath = {q["path"]: q["name"] for q in self._saved_queues_cache}
        selected_task_names = [by_path.get(p, p) for p in sorted(self._schedule_selected_task_paths)]
        selected_queue_names = [by_qpath.get(p, p) for p in sorted(self._schedule_selected_queue_paths)]

        now = datetime.now()
        rows = []
        with self._schedule_lock:
            stop_running_enabled = any(item["status"] == "running" for item in self._scheduled_items)
            for i, item in enumerate(self._scheduled_items):
                if item["status"] == "running":
                    starts_in = "Running now"
                elif item["status"] == "preempted":
                    starts_in = "Paused -- yielding to a higher-priority item"
                elif item["status"] == "paused":
                    # Deliberately NOT a countdown -- a paused item's
                    # own start_at is left untouched (see
                    # pause_scheduled_items' own docstring), so
                    # showing a ticking countdown here would silently
                    # imply it's still headed toward firing, which is
                    # exactly the one thing being paused prevents.
                    starts_in = "Paused"
                elif item["status"] == "expired":
                    starts_in = "Expired -- never got a turn"
                elif item["status"] == "missed" and item.get("missed_reason") == "session_locked":
                    # Distinct from the plain "missed" text just below
                    # -- see _skip_scheduled_item_for_lock's own
                    # docstring on why this needs to read differently
                    # from the ordinary "the app was closed" case.
                    starts_in = "Missed -- the PC session was locked"
                elif item["status"] == "missed" and item.get("missed_reason") == "interrupted_mid_run":
                    # Distinct from BOTH the plain "missed" text just
                    # below and the session-locked text just above --
                    # this item was found still marked "running" on
                    # disk at load time (see schedule_persistence.py's
                    # own load_scheduled_items), meaning it was actually
                    # executing when the app last closed ungracefully
                    # (a crash or power loss), not merely that its
                    # window passed with nothing running at all.
                    starts_in = "Missed -- interrupted mid-run"
                elif item["status"] == "missed":
                    starts_in = "Missed -- never ran"
                elif item["start_at"] <= now:
                    # Its own due time has already passed, but it's not
                    # the one running -- it's genuinely waiting on the
                    # single shared resource, regardless of whether the
                    # scheduler thread's own status field has caught up
                    # to say so yet (that thread blocks for the entire
                    # duration of whatever item it's currently running --
                    # see _schedule_worker -- so it can't necessarily
                    # revisit and relabel every other item's status the
                    # instant this one's own due time arrives). Computed
                    # straight from the timestamps every time this is
                    # called, so it's always correct regardless of that
                    # timing.
                    starts_in = "Waiting for the current task/queue to finish"
                else:
                    starts_in = _format_hms((item["start_at"] - now).total_seconds())
                if item["status"] == "running" and item["stop_at"] is not None:
                    ends_in = _format_hms((item["stop_at"] - now).total_seconds())
                elif item["stop_at"] is not None:
                    ends_in = _format_hms((item["stop_at"] - now).total_seconds())
                else:
                    ends_in = "--"
                rows.append({
                    "id": i + 1,
                    "token": item["token"],
                    "kind": item["kind"],
                    "name": item["name"],
                    "startsIn": starts_in,
                    "endsIn": ends_in,
                    "status": item["status"],
                    "startAtLabel": item["start_at"].strftime("%d-%m-%Y-%A %I:%M:%S %p"),
                    "recurrenceLabel": _recurrence.describe_recurrence(item.get("recurrence")),
                    "runHistory": self._schedule_item_run_history(item),
                })

        return {
            "taskList": self._recorded_tasks_cache,
            "queueList": self._saved_queues_cache,
            "selectedTaskPaths": sorted(self._schedule_selected_task_paths),
            "selectedQueuePaths": sorted(self._schedule_selected_queue_paths),
            "selectedTaskNames": selected_task_names,
            "selectedQueueNames": selected_queue_names,
            "scheduleError": self._schedule_error,
            "repeatCountError": self._schedule_repeat_error,
            "startTimeError": self._schedule_start_time_error,
            "stopTimeError": self._schedule_stop_time_error,
            "startDayError": self._schedule_start_day_error,
            "stopDayError": self._schedule_stop_day_error,
            "recurrenceError": self._schedule_recurrence_error,
            "scheduleToast": self._schedule_toast,
            "cancelError": self._schedule_cancel_error,
            "stopRunningBtnEnabled": stop_running_enabled,
            "items": rows,
        }

    def _push_schedule_state(self):
        self._push("renderScheduleState", self._schedule_state_dict())

    # -- Manage section (bulk-delete recorded tasks / saved queues) -------------
    #
    # A dedicated place to clean up Recorded Tasks / Saved Queues in
    # bulk, separate from Play/Describe/Edit Task's own pickers (which
    # only ever select one task to load) and separate from the Queue
    # section's own "Delete Tasks" (which removes an entry from the
    # *in-memory queue being built*, not a saved queue folder on disk).
    # Both lists here read from the exact same two caches
    # (_recorded_tasks_cache / _saved_queues_cache) every other section
    # already uses, so nothing about how a task/queue is discovered or
    # displayed is duplicated -- only "select several, then delete them
    # for good" is new.

    def refresh_manage_state(self):
        """Called from the frontend whenever the Manage screen is shown
        -- same reasoning as refresh_recorded_task_list/
        refresh_saved_queue_list: re-scan disk so a task/queue added,
        renamed, or removed elsewhere is reflected here too, not frozen
        at whatever it looked like the last time this screen was
        open."""
        self._recorded_tasks_cache = _discover_recorded_tasks()
        self._saved_queues_cache = _discover_saved_queues()
        self._push_manage_state()
        self._push_schedule_state()
        return {"ok": True}

    def _manage_state_dict(self) -> dict:
        any_active = self._any_play_active()
        return {
            "taskList": self._recorded_tasks_cache,
            "queueList": self._saved_queues_cache,
            "tasksError": self._manage_tasks_error,
            "tasksToast": self._manage_tasks_toast,
            "queuesError": self._manage_queues_error,
            "queuesToast": self._manage_queues_toast,
            # Deleting a recorded task or saved queue while something's
            # actively playing/recording is a real correctness hazard
            # (the same reasoning the Queue section's own edit lock
            # uses) -- e.g. the task file a live playback session is
            # currently reading events from could disappear out from
            # under it mid-run.
            "locked": any_active or self._recording or self._counting_down,
        }

    def _push_manage_state(self):
        self._push("renderManageState", self._manage_state_dict())

    def _unload_play_task_if_path_matches(self, deleted_path: Path):
        """If Play currently has exactly this task loaded, clears it
        back to the same "nothing loaded" state selecting a different
        task would leave behind (see _load_play_task) -- called
        whenever a task gets deleted elsewhere (Manage's bulk delete)
        so a stale "Loaded: X" toast, its read-only fields, and any
        of its now-meaningless in-progress messages don't linger
        around describing a task that no longer exists on disk."""
        if self._play_loaded_task_path is None or self._play_loaded_task_path != deleted_path:
            return
        self._clear_play_loaded_state()
        self._play_status = "That task was just deleted."

    def _unload_describe_task_if_path_matches(self, deleted_path: Path):
        """Describe's own version of _unload_play_task_if_path_matches
        -- see that method's docstring. Describe only ever tracks the
        loaded task/path plus a select error/toast, so there's far
        less state to reset here."""
        if self._describe_loaded_task_path is None or self._describe_loaded_task_path != deleted_path:
            return
        name = self._describe_loaded_task.name
        self._describe_loaded_task = None
        self._describe_loaded_task_path = None
        self._describe_select_error = ""
        self._describe_select_toast = ""
        self._describe_unload_toast = f"Unloaded: {name} (it was just deleted)"
        self._clear_toast_soon("_describe_unload_toast")

    def _unload_edit_task_if_path_matches(self, deleted_path: Path):
        """Edit Task's own version of _unload_play_task_if_path_matches
        -- see that method's docstring. Also clears the save/insert
        messages, which would otherwise describe edits to a task file
        that no longer exists for SAVE (overwrites original) to write
        back to."""
        if self._edit_loaded_task_path is None or self._edit_loaded_task_path != deleted_path:
            return
        name = self._edit_loaded_task.name
        self._edit_loaded_task = None
        self._edit_loaded_task_path = None
        self._edit_select_error = ""
        self._edit_select_toast = ""
        self._edit_save_error = ""
        self._edit_save_toast = ""
        self._edit_insert_toast = ""
        self._edit_unload_toast = f"Unloaded: {name} (it was just deleted)"
        self._clear_toast_soon("_edit_unload_toast")

    def _reload_play_task_if_path_matches(self, recorded_path: Path,
                                           reason: str = "just re-recorded") -> bool:
        """If Play currently has exactly this task loaded, re-reads it
        fresh from disk -- called whenever a task's saved file changes
        out from under whatever's currently loaded (re-recording under
        an existing name -- see stop_record's own comment -- or, via
        the `reason` override, an Edit Task save to that same file).
        Without this, a task left loaded in Play from *before* the
        change would keep showing the old step list/description,
        quietly out of sync with what's now actually on disk (and what
        would actually play), until the user happened to unload and
        reselect it themselves -- worse than just stale for an edit
        specifically, since PLAYING it would silently run the pre-edit
        actions, not what was just saved. Reuses _load_play_task
        wholesale -- same validation, same full state reset -- rather
        than trying to patch the loaded Task object in place, so this
        can never drift from what manually reselecting the same task
        would produce. Refused (silently, matching _load_play_task's
        own guard) while something's actively playing -- the task file
        a live run is reading from shouldn't be swapped out from under
        it mid-session, and re-recording/editing under that same name
        while it was already mid-playback would be a strange, unlikely
        scenario either way.

        Returns whether it actually reloaded anything -- stop_record
        (and save_edit_task) use this (across all three of these
        sibling methods) to fire a single combined floating toast
        naming only the sections that were genuinely affected, rather
        than several near-identical ones stacking up for one change."""
        if self._play_loaded_task_path is None or self._play_loaded_task_path != recorded_path:
            return False
        if self._any_play_active():
            return False
        self._load_play_task(recorded_path)
        self._play_select_toast = f"Reloaded: {self._play_loaded_task.name} ({reason})"
        return True

    def _reload_describe_task_if_path_matches(self, recorded_path: Path,
                                               reason: str = "just re-recorded") -> bool:
        """Describe's own version of _reload_play_task_if_path_matches
        -- see that method's docstring."""
        if self._describe_loaded_task_path is None or self._describe_loaded_task_path != recorded_path:
            return False
        self._load_describe_task(recorded_path)
        self._describe_select_toast = f"Reloaded: {self._describe_loaded_task.name} ({reason})"
        return True

    def _reload_edit_task_if_path_matches(self, recorded_path: Path,
                                           reason: str = "just re-recorded") -> bool:
        """Edit Task's own version of _reload_play_task_if_path_matches
        -- see that method's docstring. Deliberately does NOT fire
        while Edit Task has this same task open with unsaved changes
        pending (Edit Task doesn't track a separate dirty flag the way
        a text editor would -- every edit there saves immediately, see
        that section's own docstring), so there's no unsaved work this
        could silently discard; it's safe to always reload."""
        if self._edit_loaded_task_path is None or self._edit_loaded_task_path != recorded_path:
            return False
        self._load_edit_task(recorded_path)
        self._edit_select_toast = f"Reloaded: {self._edit_loaded_task.name} ({reason})"
        return True

    def _unload_queue_identity_if_path_matches(self, deleted_path: Path):
        """If the Queue section's in-memory queue was loaded from (or
        last saved as) exactly this now-deleted saved-queue file,
        clears only that *identity* -- the "Loaded: X" banner and the
        saved-queues picker's "selected" highlight -- not the actual
        in-memory list of tasks the queue currently holds. Those tasks
        were only ever associated with this file by name/location for
        display purposes; the entries themselves (and the recorded
        tasks they each reference) are unaffected by deleting the
        saved-queue file that happened to record them under this
        name, exactly like closing a document doesn't delete its
        contents just because its save-file was deleted elsewhere."""
        if self._current_queue_path is None or self._current_queue_path != deleted_path:
            return
        name = self._current_queue_name
        self._current_queue_name = None
        self._current_queue_path = None
        # Deliberately different wording from unload_saved_queue's own
        # "Unloaded: X" -- that phrasing implies the whole queue was
        # cleared, which this explicitly does NOT do (see this
        # method's own docstring on why the entries stay).
        self._queue_unload_toast = f"'{name}' was deleted (your current queue keeps its tasks)"
        self._clear_toast_soon("_queue_unload_toast")

    @staticmethod
    def _delete_recorded_task_path(path_str: str) -> bool:
        """Deletes one entry from _discover_recorded_tasks' listing --
        either a whole task folder (the current, folder-per-task
        layout: <RECORDINGS_DIR>/<name>/task.json) or a bare legacy
        .json file sitting directly under RECORDINGS_DIR (the old,
        pre-folder layout _discover_recorded_tasks also still lists,
        see its own docstring). Which one applies is inferred from the
        path's parent, not tracked separately, since that's exactly
        what determines whether "delete this task" means "delete one
        file" or "delete a whole folder (task.json + any recording.mp4
        alongside it)"."""
        p = Path(path_str)
        try:
            if p.parent == RECORDINGS_DIR:
                if p.is_file():
                    p.unlink()
            else:
                shutil.rmtree(p.parent, ignore_errors=True)
            return True
        except OSError:
            return False

    def delete_recorded_tasks(self, paths):
        """paths: list of the same 'path' strings _discover_recorded_tasks
        hands to the frontend (i.e. exactly what's checked in the
        Manage screen's task list)."""
        self._manage_tasks_error = ""
        if self._any_play_active() or self._recording or self._counting_down:
            self._manage_tasks_error = (
                "Can't delete recorded tasks while something is recording or playing.")
            self._push_manage_state()
            return {"ok": False}
        if not paths:
            self._manage_tasks_error = "Select at least one recorded task to delete."
            self._push_manage_state()
            return {"ok": False}

        deleted_names = []
        hotkey_changed = False
        by_path = {t["path"]: t["name"] for t in self._recorded_tasks_cache}
        for path_str in paths:
            if self._delete_recorded_task_path(path_str):
                deleted_names.append(by_path.get(path_str, Path(path_str).stem))
                # Dynamically propagated to every other section that
                # might currently have this exact task open -- see
                # each _unload_*_if_path_matches's own docstring for
                # why this can't just wait for the next time someone
                # tries to use the stale loaded task and gets a "file
                # not found" error instead.
                deleted_path = Path(path_str)
                self._unload_play_task_if_path_matches(deleted_path)
                self._unload_describe_task_if_path_matches(deleted_path)
                self._unload_edit_task_if_path_matches(deleted_path)
                # Same reasoning as the three unloads above, for Task
                # Hotkeys' own registry -- see
                # _reconcile_task_hotkey_assignment's own docstring.
                if self._reconcile_task_hotkey_assignment(deleted_path, None):
                    hotkey_changed = True

        self._recorded_tasks_cache = _discover_recorded_tasks()
        if hotkey_changed:
            if self._task_hotkey_assignments:
                _task_hotkey_persistence.save_task_hotkeys(self._task_hotkey_assignments)
            else:
                _task_hotkey_persistence.clear_task_hotkeys()
            if self._authenticated:
                self._start_hotkey_listener(is_restart=True)
        count = len(deleted_names)
        if count:
            self._manage_tasks_toast = f"{count} recorded task{'s' if count != 1 else ''} deleted."
            self._log.log_instant(
                ", ".join(deleted_names) if count <= 5 else f"{count} tasks",
                "Delete Recorded Task(s)",
                f"Deleted {count} recorded task(s) via Manage.", "manage")
        else:
            self._manage_tasks_error = "Could not delete the selected task(s)."

        self._push_manage_state()
        # Every other picker showing this same list needs to drop the
        # now-deleted entries too, exactly like refresh_recorded_task_list.
        self._push_play_state()
        self._push_describe_state()
        self._push_edit_state()
        self._push_schedule_state()
        self._push_log_state()
        if hotkey_changed:
            self._push_task_hotkeys_state()
        self._clear_toast_soon("_manage_tasks_toast")  # one-shot
        return {"ok": True, "deleted": count}

    def delete_saved_queues(self, paths):
        """paths: list of the same 'path' strings _discover_saved_queues
        hands to the frontend -- each one is a saved queue's own
        folder (<SAVED_QUEUES_DIR>/<name>/), deleted whole
        (manifest.json plus every numbered task .json copy inside)."""
        self._manage_queues_error = ""
        if self._any_play_active():
            self._manage_queues_error = "Can't delete saved queues while a queue is playing."
            self._push_manage_state()
            return {"ok": False}
        if not paths:
            self._manage_queues_error = "Select at least one saved queue to delete."
            self._push_manage_state()
            return {"ok": False}

        by_path = {q["path"]: q["name"] for q in self._saved_queues_cache}
        deleted_names = []
        deleted_paths = []
        for path_str in paths:
            folder = Path(path_str)
            try:
                if folder.is_dir():
                    shutil.rmtree(folder)
                    deleted_names.append(by_path.get(path_str, folder.name))
                    deleted_paths.append(folder)
            except OSError:
                continue

        self._saved_queues_cache = _discover_saved_queues()
        # If the queue currently loaded/named in the Queue section was
        # itself one of the ones just deleted, that section shouldn't
        # keep quietly pointing at a folder that no longer exists on
        # disk (e.g. "Save Queue" would otherwise silently resurrect it
        # under the same name) -- see
        # _unload_queue_identity_if_path_matches for exactly what does
        # and doesn't get cleared.
        for path_str in paths:
            self._unload_queue_identity_if_path_matches(Path(path_str))

        # Same reasoning as delete_recorded_tasks' own identical
        # cleanup -- see _reconcile_task_hotkey_assignment's docstring.
        # Only genuinely-deleted paths (deleted_paths), not every path
        # that was merely requested (a request for an already-gone/
        # non-directory path is silently skipped above and must not
        # be treated as if it just got deleted).
        hotkey_changed = False
        for folder in deleted_paths:
            if self._reconcile_task_hotkey_assignment(folder, None):
                hotkey_changed = True
        if hotkey_changed:
            if self._task_hotkey_assignments:
                _task_hotkey_persistence.save_task_hotkeys(self._task_hotkey_assignments)
            else:
                _task_hotkey_persistence.clear_task_hotkeys()
            if self._authenticated:
                self._start_hotkey_listener(is_restart=True)

        count = len(deleted_names)
        if count:
            self._manage_queues_toast = f"{count} saved queue{'s' if count != 1 else ''} deleted."
            self._log.log_instant(
                ", ".join(deleted_names) if count <= 5 else f"{count} queues",
                "Delete Saved Queue(s)",
                f"Deleted {count} saved queue(s) via Manage.", "manage")
        else:
            self._manage_queues_error = "Could not delete the selected queue(s)."

        self._push_manage_state()
        self._push_queue_state()
        self._push_log_state()
        self._push_schedule_state()
        self._clear_toast_soon("_manage_queues_toast")  # one-shot
        return {"ok": True, "deleted": count}

    def rename_recorded_task(self, old_path_str: str, new_name: str):
        """Renames a recorded task: both its own folder (or, for a
        legacy flat <name>.json predating the folder-per-task layout,
        migrates it into one, same as every current recording already
        uses) and the display name stored inside task.json.

        Refuses -- rather than silently overwriting -- if a
        *different* task already occupies the target name. This is
        deliberately stricter than begin_record's own "recording under
        an existing name replaces it" behavior: that's a person
        looking right at the name field moments before pressing
        Record, actively choosing to reuse it; a rename is a
        deliberate identity change for one specific, already-existing
        task, and silently destroying a different, unrelated task
        because of a rename typo would be a much worse surprise."""
        self._manage_tasks_error = ""
        if self._any_play_active() or self._recording or self._counting_down:
            self._manage_tasks_error = (
                "Can't rename recorded tasks while something is recording or playing.")
            self._push_manage_state()
            return {"ok": False}

        new_name = (new_name or "").strip()
        if not new_name:
            self._manage_tasks_error = "Enter a name for the task."
            self._push_manage_state()
            return {"ok": False}

        old_path = Path(old_path_str)
        new_dir = ensure_recordings_dir() / _sanitize_task_folder_name(new_name)
        # Same inference _delete_recorded_task_path above uses: a path
        # whose parent IS RECORDINGS_DIR itself is a legacy flat
        # <name>.json; anything else is <RECORDINGS_DIR>/<folder>/task.json.
        is_legacy_flat = (old_path.parent == RECORDINGS_DIR)
        old_dir = None if is_legacy_flat else old_path.parent
        same_target = (old_dir == new_dir) if old_dir is not None else False

        if new_dir.exists() and not same_target:
            self._manage_tasks_error = (
                f"A recorded task named '{new_name}' already exists. Choose a "
                f"different name, or delete/rename that one first.")
            self._push_manage_state()
            return {"ok": False}

        try:
            data = json.loads(old_path.read_text())
            old_display_name = data.get("name") or old_path.stem
            data["name"] = new_name
            if is_legacy_flat:
                new_dir.mkdir(parents=True, exist_ok=True)
                (new_dir / "task.json").write_text(json.dumps(data, indent=2, default=str))
                old_path.unlink()
            else:
                if not same_target:
                    old_dir.rename(new_dir)
                (new_dir / "task.json").write_text(json.dumps(data, indent=2, default=str))
        except (OSError, ValueError) as e:
            self._manage_tasks_error = f"Could not rename task: {e}"
            self._push_manage_state()
            return {"ok": False}

        new_path = new_dir / "task.json"
        # Any section with this exact task already loaded in memory
        # keeps working regardless (the Task object itself, already
        # fully parsed into memory, is untouched -- only where it
        # lives on disk changed) -- but its displayed name/path should
        # reflect the rename immediately rather than silently going
        # stale until the task is reselected.
        if self._play_loaded_task_path == old_path and self._play_loaded_task is not None:
            self._play_loaded_task.name = new_name
            self._play_loaded_task_path = new_path
        if (self._describe_loaded_task_path == old_path
                and self._describe_loaded_task is not None):
            self._describe_loaded_task.name = new_name
            self._describe_loaded_task_path = new_path
        if self._edit_loaded_task_path == old_path and self._edit_loaded_task is not None:
            self._edit_loaded_task.name = new_name
            self._edit_loaded_task_path = new_path

        # Same "carry the assignment forward under its new path" move
        # as the three in-memory loaded-task touch-ups just above --
        # see _reconcile_task_hotkey_assignment's own docstring for
        # why this one needs it too.
        hotkey_changed = self._reconcile_task_hotkey_assignment(old_path, new_path)
        if hotkey_changed:
            if self._task_hotkey_assignments:
                _task_hotkey_persistence.save_task_hotkeys(self._task_hotkey_assignments)
            else:
                _task_hotkey_persistence.clear_task_hotkeys()
            if self._authenticated:
                self._start_hotkey_listener(is_restart=True)

        self._recorded_tasks_cache = _discover_recorded_tasks()
        self._manage_tasks_toast = f"Renamed '{old_display_name}' to '{new_name}'."
        self._log.log_instant(new_name, "Rename Recorded Task",
                               f"Renamed from '{old_display_name}'.", "manage")
        self._push_manage_state()
        self._push_play_state()
        self._push_describe_state()
        self._push_edit_state()
        self._push_schedule_state()
        self._push_log_state()
        if hotkey_changed:
            self._push_task_hotkeys_state()
        self._clear_toast_soon("_manage_tasks_toast")  # one-shot
        return {"ok": True}

    def duplicate_task(self, task_path_str: str):
        """Duplicates a recorded task: copies its whole folder (task.json
        plus image_recognition/ and any other assets, same "whole folder"
        contents export_task bundles) under a new, auto-generated unique
        name -- "<original> (copy)", then "<original> (copy 2)", "(copy 3)",
        etc. if that's already taken -- and gives the duplicate its own
        display name inside task.json so it doesn't just look like a
        renamed alias of the original in the task list."""
        self._manage_tasks_error = ""
        if self._any_play_active() or self._recording or self._counting_down:
            self._manage_tasks_error = (
                "Can't duplicate recorded tasks while something is recording or playing.")
            self._push_manage_state()
            return {"ok": False}

        old_path = Path(task_path_str)
        is_legacy_flat = (old_path.parent == RECORDINGS_DIR)
        old_dir = None if is_legacy_flat else old_path.parent

        try:
            data = json.loads(old_path.read_text())
        except (OSError, ValueError) as e:
            self._manage_tasks_error = f"Could not duplicate task: {e}"
            self._push_manage_state()
            return {"ok": False}
        base_name = data.get("name") or old_path.stem

        recordings_dir = ensure_recordings_dir()
        candidate = f"{base_name} (copy)"
        n = 2
        while (recordings_dir / _sanitize_task_folder_name(candidate)).exists():
            candidate = f"{base_name} (copy {n})"
            n += 1
        new_name = candidate
        new_dir = recordings_dir / _sanitize_task_folder_name(new_name)

        try:
            if is_legacy_flat:
                new_dir.mkdir(parents=True, exist_ok=True)
            else:
                shutil.copytree(old_dir, new_dir)
            data["name"] = new_name
            (new_dir / "task.json").write_text(json.dumps(data, indent=2, default=str))
        except (OSError, ValueError) as e:
            self._manage_tasks_error = f"Could not duplicate task: {e}"
            self._push_manage_state()
            return {"ok": False}

        self._recorded_tasks_cache = _discover_recorded_tasks()
        self._manage_tasks_toast = f"Duplicated '{base_name}' as '{new_name}'."
        self._log.log_instant(new_name, "Duplicate Recorded Task",
                               f"Duplicated from '{base_name}'.", "manage")
        self._push_manage_state()
        self._push_log_state()
        self._clear_toast_soon("_manage_tasks_toast")  # one-shot
        return {"ok": True, "name": new_name, "path": str(new_dir / "task.json")}

    def list_task_versions(self, task_path_str: str):
        """Lists the version-history snapshots save_edit_task has
        accumulated for one task (see _snapshot_task_version_before_
        overwrite) -- newest first, each with the filename
        restore_task_version needs plus a human-readable timestamp for
        display."""
        task_path = Path(task_path_str)
        versions_dir = task_path.parent / "versions"
        versions = []
        if versions_dir.is_dir():
            for f in sorted(versions_dir.glob("task_*.json"), reverse=True):
                versions.append({
                    "filename": f.name,
                    "savedAt": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                })
        return {"ok": True, "versions": versions}

    def restore_task_version(self, task_path_str: str, version_filename: str):
        """Restores one version-history snapshot as the currently-
        loaded Edit Task's in-memory state (same "not written to disk
        until Save" contract as every other edit_* mutation -- this
        doesn't touch task.json itself, just loads the snapshot's
        content into the editor so it can be reviewed/tweaked and then
        explicitly saved like any other edit). Refuses a filename
        that isn't a plain "task_*.json" versions-folder entry, or one
        that would resolve outside that folder -- version_filename
        ultimately comes from client-supplied text."""
        task_path = Path(task_path_str)
        versions_dir = task_path.parent / "versions"
        name = Path(version_filename).name  # strip any path components
        if not name.startswith("task_") or not name.endswith(".json"):
            return {"ok": False, "error": "Invalid version filename."}
        version_path = versions_dir / name
        try:
            version_path = version_path.resolve()
            if versions_dir.resolve() not in version_path.parents:
                return {"ok": False, "error": "Invalid version filename."}
            if not version_path.is_file():
                return {"ok": False, "error": "That version no longer exists."}
            restored = Task.load(version_path)
        except (OSError, ValueError) as e:
            return {"ok": False, "error": str(e)}

        if (self._edit_loaded_task_path is not None
                and self._edit_loaded_task_path.resolve() == task_path.resolve()
                and self._edit_loaded_task is not None):
            self._edit_loaded_task.events = restored.events
            self._edit_loaded_task.priority = restored.priority
            self._edit_loaded_task.allow_interrupt = restored.allow_interrupt
            self._edit_loaded_task.generate_description()
            self._edit_save_toast = f"Restored version from {name}."
            self._log.log_instant(self._edit_loaded_task.name, "Restore Version",
                                   f"Restored from {name} (not yet saved).", "edit")
            self._clear_toast_soon("_edit_save_toast")
            self._push_edit_state()
            self._push_log_state()
        return {"ok": True}

    def export_task(self, task_path_str: str):
        """Bundles a recorded task's whole folder (task.json plus
        image_recognition/ and any other assets it has -- recording.mp4,
        screen_ir_score_history.json) into a single, portable .zip --
        the whole point of an export is having everything this task
        actually needs in one file that can be copied/shared/moved,
        not a bare task.json missing the template images its own
        Screen IR steps depend on. A legacy flat <name>.json (predating
        the folder-per-task layout, so no sibling assets ever exist for
        one) is zipped as just that one file.

        Desktop window: opens a native SAVE dialog, same
        webview.FileDialog.SAVE pattern as export_log. Remote/browser
        session: hands the zip's own bytes back base64-encoded instead
        (a native dialog would pop up on THIS machine, not whichever
        device actually made the request -- meaningless over there;
        see export_log's own identical remote branch) -- app.js's own
        client-side download flow decodes and saves it there."""
        self._manage_tasks_error = ""
        if self._any_play_active() or self._recording or self._counting_down:
            self._manage_tasks_error = "Can't export a task while something is recording or playing."
            self._push_manage_state()
            return {"ok": False}

        task_path = Path(task_path_str)
        if not task_path.is_file():
            self._manage_tasks_error = "That task no longer exists."
            self._push_manage_state()
            return {"ok": False}

        try:
            data = json.loads(task_path.read_text())
        except (OSError, ValueError) as e:
            self._manage_tasks_error = f"Could not read task: {e}"
            self._push_manage_state()
            return {"ok": False}
        task_name = data.get("name") or task_path.stem

        # Same legacy-flat-file inference as rename_recorded_task's
        # own identical check just above.
        is_legacy_flat = (task_path.parent == RECORDINGS_DIR)
        task_dir = None if is_legacy_flat else task_path.parent

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            if task_dir is not None:
                for f in sorted(task_dir.rglob("*")):
                    if f.is_file():
                        zf.write(f, f.relative_to(task_dir).as_posix())
            else:
                zf.write(task_path, "task.json")
        zip_bytes = buf.getvalue()

        filename = f"{_sanitize_task_folder_name(task_name)}.memtask.zip"

        if self._expose_server.is_remote_call():
            self._manage_tasks_toast = f"Task '{task_name}' exported."
            self._push_manage_state()
            self._clear_toast_soon("_manage_tasks_toast")
            return {"ok": True, "remoteDownload": True, "filename": filename,
                    "contentBase64": base64.b64encode(zip_bytes).decode("ascii")}

        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=str(Path.home()),
            save_filename=filename,
            file_types=("memory_asst task (*.zip)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False}
        save_path = Path(result[0] if isinstance(result, (list, tuple)) else result)
        try:
            save_path.write_bytes(zip_bytes)
        except OSError as e:
            self._manage_tasks_error = f"Could not export task: {e}"
            self._push_manage_state()
            return {"ok": False}

        self._manage_tasks_toast = f"Task '{task_name}' exported to {save_path.name}."
        self._push_manage_state()
        self._clear_toast_soon("_manage_tasks_toast")
        return {"ok": True}

    def export_tasks(self, task_path_strs: List[str]):
        """The bulk counterpart to export_task above -- bundles
        SEVERAL recorded tasks' whole folders into ONE outer .zip,
        each task under its own sanitized-name subfolder (so two
        tasks that both have, say, an image_recognition/step_0001.png
        never collide at the same zip path the way they would if this
        just concatenated export_task's own single-task zip layout
        directly). import_task below auto-detects this exact shape
        (no task.json at the zip's own root, but one or more
        subfolders that each have their own) and imports every one it
        finds -- the two formats are deliberately readable by the
        exact same import flow, not a separate one a person would
        need to know to pick between.

        A single task's own name/data problem (unreadable task.json,
        since deleted, etc.) is skipped with a warning collected into
        the final toast/error, rather than failing the WHOLE export
        over one bad entry among possibly many good ones -- see this
        method's own loop below.

        Same desktop-dialog vs. remote-base64 split as export_task's
        own identical branching; see that method's own docstring for
        the full "why"."""
        self._manage_tasks_error = ""
        if self._any_play_active() or self._recording or self._counting_down:
            self._manage_tasks_error = "Can't export tasks while something is recording or playing."
            self._push_manage_state()
            return {"ok": False}

        if not task_path_strs:
            self._manage_tasks_error = "No tasks selected to export."
            self._push_manage_state()
            return {"ok": False}

        buf = io.BytesIO()
        exported_names = []
        skipped = []
        # Two different tasks could sanitize to the SAME folder name
        # (e.g. "Check Price!" and "Check Price?" both become
        # "Check_Price_") -- disambiguated with a numeric suffix
        # rather than silently letting the second one's own files
        # overwrite the first's inside the same zip.
        used_folder_names: set = set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for task_path_str in task_path_strs:
                task_path = Path(task_path_str)
                if not task_path.is_file():
                    skipped.append(task_path.stem)
                    continue
                try:
                    data = json.loads(task_path.read_text())
                except (OSError, ValueError):
                    skipped.append(task_path.stem)
                    continue
                task_name = data.get("name") or task_path.stem

                folder_name = _sanitize_task_folder_name(task_name)
                base_folder_name = folder_name
                suffix = 2
                while folder_name in used_folder_names:
                    folder_name = f"{base_folder_name}_{suffix}"
                    suffix += 1
                used_folder_names.add(folder_name)

                is_legacy_flat = (task_path.parent == RECORDINGS_DIR)
                if is_legacy_flat:
                    zf.write(task_path, f"{folder_name}/task.json")
                else:
                    task_dir = task_path.parent
                    for f in sorted(task_dir.rglob("*")):
                        if f.is_file():
                            zf.write(f, f"{folder_name}/{f.relative_to(task_dir).as_posix()}")
                exported_names.append(task_name)

        if not exported_names:
            self._manage_tasks_error = "None of the selected tasks could be exported."
            self._push_manage_state()
            return {"ok": False}

        zip_bytes = buf.getvalue()
        filename = f"memory_asst_tasks_{len(exported_names)}.memtask.zip"

        toast = f"{len(exported_names)} task(s) exported."
        if skipped:
            toast += f" {len(skipped)} skipped (couldn't be read)."

        if self._expose_server.is_remote_call():
            self._manage_tasks_toast = toast
            self._push_manage_state()
            self._clear_toast_soon("_manage_tasks_toast")
            return {"ok": True, "remoteDownload": True, "filename": filename,
                    "contentBase64": base64.b64encode(zip_bytes).decode("ascii")}

        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=str(Path.home()),
            save_filename=filename,
            file_types=("memory_asst tasks (*.zip)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False}
        save_path = Path(result[0] if isinstance(result, (list, tuple)) else result)
        try:
            save_path.write_bytes(zip_bytes)
        except OSError as e:
            self._manage_tasks_error = f"Could not export tasks: {e}"
            self._push_manage_state()
            return {"ok": False}

        self._manage_tasks_toast = f"{toast} Saved to {save_path.name}."
        self._push_manage_state()
        self._clear_toast_soon("_manage_tasks_toast")
        return {"ok": True}

    @staticmethod
    def _safe_zip_extract(zf: "zipfile.ZipFile", dest_dir: Path) -> None:
        """Extracts every member of zf into dest_dir, refusing any
        entry whose own resolved path would land OUTSIDE dest_dir --
        a real, not just theoretical, risk for an uploaded/imported
        zip specifically ("zip slip": a malicious entry name like
        "../../../etc/cron.d/evil" escaping the intended extraction
        directory entirely). zipfile.extractall's own path handling
        already neutralizes a LEADING "/" or a drive letter, but does
        NOT stop ".." components from walking back out of dest_dir on
        every platform/Python version this app supports -- this check
        is the actual guarantee, not a convenience."""
        dest_dir = dest_dir.resolve()
        for member in zf.infolist():
            target = (dest_dir / member.filename).resolve()
            try:
                target.relative_to(dest_dir)
            except ValueError:
                raise ValueError(f"Refusing unsafe zip entry: {member.filename!r}")
        zf.extractall(dest_dir)

    def import_task(self, content_base64: Optional[str] = None,
                     overwrite_confirmed: bool = False):
        """Desktop window (content_base64 not given): opens a native
        OPEN dialog to pick a .zip exported by export_task above.
        Remote/browser session: content_base64 is the zip's own bytes,
        base64-encoded, read client-side from a plain file input (see
        app.js's own importTask) -- there's no native dialog to open
        on THIS machine for a file that lives on a different one.

        Extracts into Recorded Tasks/<name>/, refusing on a name
        collision unless overwrite_confirmed=True -- same "check
        first, confirm if needed" pattern as begin_record/
        create_blank_task's own identical guard.

        Returns a resolutionWarning (not a blocking error -- the
        import still succeeds either way) if the imported task's own
        recorded_desktop_size differs from THIS machine's current
        screen size -- see Task's own recorded_desktop_size docstring
        for the full "why" (in short: raw coordinate clicks may not
        line up on a different-sized screen; Screen IR/OCR steps
        should still work regardless)."""
        self._manage_tasks_error = ""
        if self._any_play_active() or self._recording or self._counting_down:
            self._manage_tasks_error = "Can't import a task while something is recording or playing."
            self._push_manage_state()
            return {"ok": False}

        if content_base64 is not None:
            try:
                zip_bytes = base64.b64decode(content_base64)
            except (ValueError, TypeError):
                self._manage_tasks_error = "That file doesn't look like a valid export."
                self._push_manage_state()
                return {"ok": False}
        elif self._expose_server.is_remote_call():
            # Shouldn't happen -- app.js always sends content_base64
            # for a remote session (see this method's own docstring) --
            # but a direct/malformed call still fails cleanly here
            # rather than trying (and failing) to open a native dialog
            # on the SERVER's own machine on someone else's behalf.
            self._manage_tasks_error = "No file was provided to import."
            self._push_manage_state()
            return {"ok": False}
        else:
            result = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                directory=str(Path.home()),
                file_types=("memory_asst task (*.zip)", "All files (*.*)"),
            )
            if not result:
                return {"ok": False}
            open_path = Path(result[0] if isinstance(result, (list, tuple)) else result)
            try:
                zip_bytes = open_path.read_bytes()
            except OSError as e:
                self._manage_tasks_error = f"Could not read file: {e}"
                self._push_manage_state()
                return {"ok": False}

        tmp_dir = None
        try:
            try:
                zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
            except zipfile.BadZipFile:
                self._manage_tasks_error = "That file isn't a valid memory_asst task export (.zip)."
                self._push_manage_state()
                return {"ok": False}

            tmp_dir = Path(tempfile.mkdtemp(prefix="memory_asst_import_"))
            try:
                self._safe_zip_extract(zf, tmp_dir)
            except ValueError as e:
                self._manage_tasks_error = f"Could not import task: {e}"
                self._push_manage_state()
                return {"ok": False}

            task_json_path = tmp_dir / "task.json"
            if not task_json_path.is_file():
                # Not a single-task export (task.json isn't at the
                # zip's own root) -- check for export_tasks' own bulk
                # shape instead: one or more immediate subfolders,
                # each with its own task.json, before giving up and
                # reporting this .zip as invalid outright.
                task_json_paths = sorted(tmp_dir.glob("*/task.json"))
                if task_json_paths:
                    return self._import_multiple_tasks(task_json_paths, overwrite_confirmed, zip_bytes)
                self._manage_tasks_error = (
                    "That .zip doesn't contain a task.json -- not a valid memory_asst task export.")
                self._push_manage_state()
                return {"ok": False}

            try:
                imported_task = Task.load(task_json_path)
            except (OSError, ValueError) as e:
                self._manage_tasks_error = f"Could not import task: {e}"
                self._push_manage_state()
                return {"ok": False}

            target_name = imported_task.name
            target_dir = ensure_recordings_dir() / _sanitize_task_folder_name(target_name)
            if target_dir.exists() and not overwrite_confirmed:
                self._manage_tasks_error = (
                    f"A task named '{target_name}' already exists. Choose a "
                    f"different name, or rename/delete the existing one first (Manage).")
                self._push_manage_state()
                # Hand the already-read zip bytes back to app.js so its
                # retry (with overwrite_confirmed=True) can resend THIS
                # SAME content_base64 instead of leaving it None -- on
                # the desktop path (no content_base64 was given; this
                # method opened its own native file dialog above) a
                # naive retry would call import_task(None, True) again,
                # which re-triggers that native OPEN dialog and forces
                # the user to re-pick the exact same file a second time
                # before the overwrite actually happens. Base64 round-
                # trips through pywebview's JS bridge fine (same
                # encoding content_base64 already arrives in for a
                # remote session), and this is a one-shot confirmation
                # dialog, not stored anywhere, so the extra payload size
                # is a non-issue.
                return {
                    "ok": False, "nameCollision": True, "taskName": target_name,
                    "contentBase64": base64.b64encode(zip_bytes).decode("ascii"),
                }

            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            try:
                shutil.copytree(tmp_dir, target_dir)
            except OSError as e:
                self._manage_tasks_error = f"Could not import task: {e}"
                self._push_manage_state()
                return {"ok": False}
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        self._recorded_tasks_cache = _discover_recorded_tasks()
        self._manage_tasks_toast = f"Task '{target_name}' imported."
        self._log.log_instant(target_name, "Import Task", "", "manage")
        self._push_manage_state()
        self._clear_toast_soon("_manage_tasks_toast")

        resolution_warning = None
        try:
            current_size = _get_screen_size()
        except Exception:
            current_size = None
        recorded_size = imported_task.recorded_desktop_size
        if current_size is not None and recorded_size and list(current_size) != list(recorded_size):
            resolution_warning = (
                f"This task was recorded at {recorded_size[0]}x{recorded_size[1]}; your "
                f"current screen is {current_size[0]}x{current_size[1]}. Raw coordinate "
                f"clicks may land in the wrong place -- Screen IR/OCR steps should still "
                f"work correctly regardless.")

        return {"ok": True, "taskName": target_name, "resolutionWarning": resolution_warning}

    def _import_multiple_tasks(self, task_json_paths: List[Path], overwrite_confirmed: bool,
                                zip_bytes: bytes):
        """The bulk half of import_task's own overall flow -- see that
        method's own docstring for how a multi-task .zip (see
        export_tasks' own docstring for that shape) gets detected and
        routed here. Each subfolder is imported independently: one bad
        entry (unreadable task.json, a copy failure, etc.) is skipped
        with a count in the final toast rather than failing every
        other genuinely good task in the same .zip over it.

        Collisions are collected ACROSS ALL tasks first, and reported
        together in ONE confirmation -- a person overwhelmed by
        several separate "already exists" prompts, one per colliding
        task, would be a much worse experience than seeing the whole
        list up front and confirming once.

        No per-task resolutionWarning here (unlike import_task's own
        single-task return) -- with potentially many tasks imported at
        once, each with its own recorded_desktop_size, there's no
        single warning that could represent all of them; a person
        who needs that detail for a specific task can already get it
        by re-checking that one task's own Screen IR steps in Edit
        Task afterward."""
        tasks_to_import = []  # (source_dir, imported_task, target_dir)
        skipped = 0
        for task_json_path in task_json_paths:
            try:
                imported_task = Task.load(task_json_path)
            except (OSError, ValueError):
                skipped += 1
                continue
            target_dir = ensure_recordings_dir() / _sanitize_task_folder_name(imported_task.name)
            tasks_to_import.append((task_json_path.parent, imported_task, target_dir))

        if not tasks_to_import:
            self._manage_tasks_error = "None of the tasks in that .zip could be read."
            self._push_manage_state()
            return {"ok": False}

        collisions = [t.name for (_, t, d) in tasks_to_import if d.exists()]
        if collisions and not overwrite_confirmed:
            names_str = ", ".join(f"'{n}'" for n in collisions)
            self._manage_tasks_error = (
                f"{len(collisions)} task(s) already exist: {names_str}. Choose to overwrite, "
                f"or rename/delete the existing ones first (Manage).")
            self._push_manage_state()
            # See import_task's own identical comment above: hand the
            # already-read zip bytes back so a desktop retry doesn't
            # have to re-open the native file dialog and make the user
            # re-pick the same .zip a second time.
            return {
                "ok": False, "nameCollision": True, "taskNames": collisions,
                "contentBase64": base64.b64encode(zip_bytes).decode("ascii"),
            }

        imported_count = 0
        for source_dir, imported_task, target_dir in tasks_to_import:
            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            try:
                shutil.copytree(source_dir, target_dir)
                imported_count += 1
                self._log.log_instant(imported_task.name, "Import Task", "", "manage")
            except OSError:
                skipped += 1

        self._recorded_tasks_cache = _discover_recorded_tasks()
        toast = f"{imported_count} task(s) imported."
        if skipped:
            toast += f" {skipped} skipped."
        self._manage_tasks_toast = toast
        self._push_manage_state()
        self._clear_toast_soon("_manage_tasks_toast")
        return {"ok": True, "importedCount": imported_count, "skippedCount": skipped}

    def rename_saved_queue(self, old_path_str: str, new_name: str):
        """Renames a saved queue: both its own folder and the display
        name stored inside manifest.json. Same "refuse rather than
        silently overwrite a different, existing queue" policy as
        rename_recorded_task above -- see that method's docstring."""
        self._manage_queues_error = ""
        if self._any_play_active():
            self._manage_queues_error = "Can't rename saved queues while a queue is playing."
            self._push_manage_state()
            return {"ok": False}

        new_name = (new_name or "").strip()
        if not new_name:
            self._manage_queues_error = "Enter a name for the queue."
            self._push_manage_state()
            return {"ok": False}

        old_dir = Path(old_path_str)
        new_dir = ensure_saved_queues_dir() / _sanitize_folder_name(new_name)

        if new_dir.exists() and new_dir != old_dir:
            self._manage_queues_error = (
                f"A saved queue named '{new_name}' already exists. Choose a "
                f"different name, or delete/rename that one first.")
            self._push_manage_state()
            return {"ok": False}

        manifest_path = old_dir / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text())
            old_display_name = manifest.get("name") or old_dir.name
            manifest["name"] = new_name
            if new_dir != old_dir:
                old_dir.rename(new_dir)
            (new_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
        except (OSError, ValueError) as e:
            self._manage_queues_error = f"Could not rename queue: {e}"
            self._push_manage_state()
            return {"ok": False}

        # The Queue section's own "currently loaded" state (built from
        # loaded_entries' in-memory Task objects, same reasoning as
        # Play/Describe/Edit above) needs the same touch-up if this
        # queue happens to be the one currently loaded there.
        if self._current_queue_path == old_dir:
            self._current_queue_name = new_name
            self._current_queue_path = new_dir

        # Same "carry the assignment forward under its new path" move
        # rename_recorded_task's own identical fix above makes -- see
        # _reconcile_task_hotkey_assignment's docstring.
        hotkey_changed = self._reconcile_task_hotkey_assignment(old_dir, new_dir)
        if hotkey_changed:
            if self._task_hotkey_assignments:
                _task_hotkey_persistence.save_task_hotkeys(self._task_hotkey_assignments)
            else:
                _task_hotkey_persistence.clear_task_hotkeys()
            if self._authenticated:
                self._start_hotkey_listener(is_restart=True)

        self._saved_queues_cache = _discover_saved_queues()
        self._manage_queues_toast = f"Renamed '{old_display_name}' to '{new_name}'."
        self._log.log_instant(new_name, "Rename Saved Queue",
                               f"Renamed from '{old_display_name}'.", "manage")
        self._push_manage_state()
        self._push_queue_state()
        self._push_log_state()
        self._push_schedule_state()
        if hotkey_changed:
            self._push_task_hotkeys_state()
        self._clear_toast_soon("_manage_queues_toast")  # one-shot
        return {"ok": True}

    # -- global hotkeys (isolated subprocess) ------------------------------------

    def _start_hotkey_listener(self, is_restart: bool = False):
        self._stop_hotkey_listener()

        # Built from hotkeys.ACTIONS itself (excluding the two
        # tap-counted ones, handled separately below) rather than a
        # hand-written dict repeating each action's own name -- a
        # previous version of this method listed each action_key: name
        # pair by hand, which meant adding a new action to ACTIONS (the
        # Customize Hotkeys section's own source of truth) didn't
        # actually make that action work as a real hotkey unless this
        # method was *also* separately updated to match -- exactly the
        # kind of two-places-to-keep-in-sync drift this app's own
        # color-palette and hotkey-scheme bugs already showed to be a
        # real, recurring risk, not a hypothetical one.
        hotkey_map = {
            _hotkeys.get_hotkey(a.key): a.key
            for a in _hotkeys.ACTIONS if not a.tap_counted
        }

        # Task Hotkeys' own per-task/queue bindings merge into this
        # SAME hotkey_map/SAME listener process, rather than a second,
        # competing GlobalHotKeys listener -- see this module's own
        # Task Hotkeys section further down, and hotkey_process.py's
        # own run_hotkey_process, which has no notion of "built-in" vs
        # "task/queue" at all: it just watches whatever combo strings
        # this dict's keys name and reports back whatever name a combo
        # maps to. A synthetic action name (never a real ACTIONS key,
        # so it can never collide with _HOTKEY_ACTION_HANDLERS' own
        # dispatch table) is generated per assignment; self.
        # _task_hotkey_dispatch is what _hotkey_reader_loop actually
        # uses to turn that synthetic name back into a real (kind,
        # identifier) pair to start.
        self._task_hotkey_dispatch = {}
        for i, (identifier, entry) in enumerate(self._task_hotkey_assignments.items()):
            combo = entry.get("combo")
            kind = entry.get("kind")
            if not combo or kind not in ("task", "queue"):
                continue
            action_name = f"__task_hotkey_{i}__"
            hotkey_map[combo] = action_name
            self._task_hotkey_dispatch[action_name] = (kind, identifier)

        if len(set(hotkey_map)) != len(hotkey_map):
            print("Warning: two or more hotkey actions are bound to the same "
                  "key combination -- only one of them will actually fire. "
                  "Check your ~/.memory_asst/config.json overrides.",
                  file=sys.stderr)

        tap_counted_config = {
            "skip_key": _hotkeys.final_key_char(_hotkeys.get_skip_queue_hotkey()),
            "prev_key": _hotkeys.final_key_char(_hotkeys.get_prev_queue_hotkey()),
            "skip_action": "skip_queue",
            "prev_action": "prev_queue",
        }

        self._hotkey_queue = mp.Queue()
        # REVERTED -- see log_lifecycle_event's own docstring and the
        # git history here for the full story: mp.set_executable()
        # pointing at pythonw.exe (originally added to stop a console
        # window from appearing when this process restarts) was
        # confirmed, via a real user's own hotkey_debug.log, to cause
        # a FAR WORSE regression -- the multiprocessing spawn
        # bootstrap itself silently failing to invoke run_hotkey_
        # process at all in roughly 2 out of 3 observed launches (the
        # process got a real pid, mp.Process().start() "succeeded",
        # but the target function's own first line of code -- logged
        # unconditionally, before even importing pynput -- never ran).
        # That means the keyboard hook was never installed and every
        # hotkey silently did nothing, which is a much worse outcome
        # than the cosmetic console-window issue this was meant to
        # fix. Reverted outright rather than left in behind a
        # condition or a retry -- a reliable hotkey system that
        # occasionally shows a console window during a restart (which,
        # per that same log, isn't even confirmed to happen in normal
        # operation -- no restart was ever logged in either report
        # collected so far) is unambiguously better than one that
        # silently doesn't work most of the time.
        self._hotkey_process = mp.Process(
            target=run_hotkey_process, args=(self._hotkey_queue, hotkey_map, tap_counted_config),
            daemon=True,
        )
        self._hotkey_process.start()
        self._log_hotkey_lifecycle_event(
            f"_start_hotkey_listener(is_restart={is_restart}): spawned hotkey process, pid={self._hotkey_process.pid}")

        self._hotkey_reader_stop = threading.Event()
        self._hotkey_reader_thread = threading.Thread(
            target=self._hotkey_reader_loop,
            args=(self._hotkey_queue, self._hotkey_reader_stop),
            daemon=True,
        )
        self._hotkey_reader_thread.start()

        if not is_restart:
            self._hotkey_restart_count = 0
            self._hotkey_watchdog_stop = threading.Event()
            self._hotkey_watchdog_thread = threading.Thread(
                target=self._hotkey_watchdog_loop, args=(self._hotkey_watchdog_stop,),
                daemon=True,
            )
            self._hotkey_watchdog_thread.start()

    def _log_hotkey_lifecycle_event(self, message: str):
        """Thin delegate to hotkey_process.py's own shared
        log_lifecycle_event -- see that function's own docstring for
        the full "why a shared, file-based log" reasoning. Kept as a
        method here (rather than every call site importing and calling
        the module-level function directly) purely so existing call
        sites throughout this class didn't need touching when the
        actual implementation moved to live in the one module both
        this parent process AND the separate hotkey child process can
        import, so events from both sides land in one shared,
        chronologically-ordered file."""
        _log_hotkey_lifecycle_event_impl(message)

    def _hotkey_reader_loop(self, queue, stop_event: threading.Event):
        while not stop_event.is_set():
            try:
                item = queue.get(timeout=0.5)
            except Exception:
                continue
            # (action_name, count) for every action -- count is always
            # 1 for ordinary press-once hotkeys, and whatever was
            # actually tapped for Skip/Previous (see hotkey_process.py).
            action, count = item
            handler = self._HOTKEY_ACTION_HANDLERS.get(action)
            if handler is None:
                # Not one of the 14 built-in actions -- check whether
                # it's one of Task Hotkeys' own synthetic action names
                # instead (see _start_hotkey_listener's own dispatch-
                # table build). Both schemes share this exact same
                # reader thread/queue rather than each running their
                # own -- see hotkey_process.py's own module docstring
                # on why there's only ever one listener process at all.
                target = self._task_hotkey_dispatch.get(action)
                if target is None:
                    continue
                kind, identifier = target
                try:
                    if kind == "task":
                        self._start_task_via_hotkey(identifier)
                    else:
                        self._start_queue_via_hotkey(identifier)
                except Exception:
                    # Same "one hotkey action failing must never take
                    # the whole hotkey system down" reasoning as the
                    # built-in-action branch's own try/except below.
                    traceback.print_exc()
                continue
            if action == "play_toggle":
                print(f"[{time.strftime('%H:%M:%S')}] Play/Stop toggle hotkey received "
                      f"from hotkey process.", file=sys.stderr)
            try:
                handler(self, count)
            except Exception:
                # A single hotkey action failing must never take the
                # whole hotkey system down with it for the rest of the
                # session -- confirmed as a real, not just
                # theoretical, risk during this feature's own testing:
                # an uncaught exception here previously killed this
                # reader thread outright, silently disabling every one
                # of this app's hotkeys (not just whichever action
                # actually failed) until the app was restarted, since
                # the watchdog loop below only checks whether the
                # *hotkey process* is still alive, not this thread.
                traceback.print_exc()

    def _hotkey_watchdog_loop(self, stop_event: threading.Event):
        while not stop_event.is_set():
            time.sleep(5)
            if stop_event.is_set():
                return
            if self._hotkey_process is not None and not self._hotkey_process.is_alive():
                self._hotkey_restart_count += 1
                self._log_hotkey_lifecycle_event(
                    f"_hotkey_watchdog_loop: hotkey process (pid={self._hotkey_process.pid}) found dead. "
                    f"playing={self._playing}, recording={self._recording}, "
                    f"restart_count={self._hotkey_restart_count}/{_HOTKEY_MAX_AUTO_RESTARTS}")
                if self._hotkey_restart_count <= _HOTKEY_MAX_AUTO_RESTARTS:
                    print(f"Hotkey process found dead -- restarting it "
                          f"(attempt {self._hotkey_restart_count}/"
                          f"{_HOTKEY_MAX_AUTO_RESTARTS})...", file=sys.stderr)
                    self._start_hotkey_listener(is_restart=True)
                else:
                    print("Warning: the global hotkey process keeps dying and "
                          "auto-restart has given up. Global hotkeys won't work "
                          "until you relaunch the app -- the on-screen Stop "
                          "button (and, during playback, the floating STOP "
                          "window) still work regardless.", file=sys.stderr)
                    return

    def _stop_hotkey_listener(self):
        if self._hotkey_reader_stop is not None:
            self._hotkey_reader_stop.set()
        if self._hotkey_process is not None:
            try:
                self._hotkey_process.terminate()
                self._hotkey_process.join(timeout=2)
                if self._hotkey_process.is_alive():
                    # terminate() (SIGTERM-equivalent) didn't actually
                    # take within the timeout -- escalate to kill()
                    # (SIGKILL-equivalent) rather than just giving up
                    # and moving on with it possibly still running.
                    # Same escalation tunnel.py's own stop() already
                    # uses for its own child process, for the same
                    # reason: a lingering child left running past
                    # shutdown can hold this app's own folder open
                    # (its inherited current directory) long after the
                    # main process is gone -- see uninstall.py's own
                    # extra_pids safety net, and _shutdown's own note
                    # on the tunnel process for the concrete report
                    # this traces back to.
                    self._hotkey_process.kill()
                    self._hotkey_process.join(timeout=2)
            except Exception:
                pass
        self._hotkey_process = None
        self._hotkey_reader_stop = None
        self._hotkey_reader_thread = None
        self._hotkey_queue = None

    def _stop_hotkey_watchdog(self):
        if self._hotkey_watchdog_stop is not None:
            self._hotkey_watchdog_stop.set()

    # Hotkeys work regardless of which sidebar section is currently
    # visible (see module docstring) -- each handler both performs the
    # action and switches the visible section to the relevant one, so
    # the user actually sees the countdown/status it's about to affect.

    def _hotkey_record_toggle(self, count=1):
        """Record and Stop used to be two separate hotkeys; now one
        toggle handles both, mirroring the same shape
        _hotkey_special_action_toggle already uses successfully for
        Edit Task's own start/stop recording (see that method).
        Deliberately does nothing at all while self._counting_down is
        true (the delay-before-recording countdown) rather than either
        skipping straight to recording or stopping early -- a
        countdown exists to give someone a moment to get positioned
        before capture starts, and having a stray press of this same
        toggle silently skip or abort that felt more likely to catch
        someone off guard than simply not reacting until the countdown
        finishes on its own. Cancel (a genuinely different action --
        discard vs. Stop's finish-and-save) stays its own separate
        hotkey either way; see _hotkey_cancel_record below, unaffected
        by any of this."""
        if self._counting_down:
            return
        if self._recording:
            self._eval("if (typeof switchToSection === 'function') switchToSection('record');")
            self.stop_record()
        elif not self._any_play_active():
            # The _any_play_active() check here is purely a UX nicety,
            # not a correctness requirement -- begin_record() (called
            # via beginRecord() below) already refuses on its own if
            # Play/Queue/Preview is active. Checking it here too just
            # avoids switching to the Record section and showing an
            # error for an action that was never going to succeed,
            # rather than actually preventing anything this method
            # wouldn't already prevent by itself.
            self._eval("if (typeof switchToSection === 'function') switchToSection('record');"
                        "if (typeof beginRecord === 'function') beginRecord();")

    def _hotkey_cancel_record(self, count=1):
        if self._recording or self._counting_down:
            self._eval("if (typeof switchToSection === 'function') switchToSection('record');")
            self.cancel_record()

    def _hotkey_cancel_test_now(self, count=1):
        # Global hotkey so cancelling an in-flight Screen IR "Test now"
        # run never requires moving the real mouse over to the
        # wizard's own in-window Cancel button -- see
        # _ScreenIRApi.cancel_test_now's own docstring (overlay.py) for
        # why that matters specifically for the scroll-search variant.
        # A safe no-op whenever no Screen IR window is currently open
        # (self._screen_ir_api is None) or no test is currently running
        # (cancel_test_now's own "nothing running" no-op guard).
        if self._screen_ir_api is not None:
            self._screen_ir_api.cancel_test_now()

    def _hotkey_record_pause_resume(self, count=1):
        if self._recording and self._recorder is not None:
            # Captured before pause_resume_record() runs -- pausing
            # freezes further capture, but this hotkey's OWN keystrokes
            # (modifiers + trigger letter) were already recorded before
            # the handler even started running, the same "the hotkey
            # that triggered this action shouldn't appear as part of
            # the action" gap _hotkey_screen_ir_toggle's own stripping
            # exists for -- missed here when this hotkey was first
            # added. A no-op on the resume direction (nothing gets
            # captured while already paused, so there's nothing to
            # strip), which is why this doesn't need to special-case
            # pause vs. resume at all.
            trigger_t = self._recorder.now()
            self._eval("if (typeof switchToSection === 'function') switchToSection('record');")
            self.pause_resume_record()
            try:
                self._recorder.strip_keys_near(
                    trigger_t, set(_MODIFIER_CANONICAL.keys()) | {_hotkeys.final_key_char(
                        _hotkeys.get_hotkey("record_pause_resume"))})
            except Exception:
                pass

    def _hotkey_play_toggle(self, count=1):
        """Play and Stop used to be two separate hotkeys; now one
        toggle handles both -- see _hotkey_record_toggle's own
        docstring for the general reasoning. Unlike Record, Play has
        no separate "counting down" state distinct from self._playing
        (begin_play sets self._playing = True immediately, before any
        wait -- see that method) -- so there's no equivalent
        transitional state to ignore here; every press is meaningful
        as either "start" or "stop" depending on self._playing alone."""
        if self._playing:
            self._eval("if (typeof switchToSection === 'function') switchToSection('play');")
            self.stop_play()
        elif (self._play_loaded_task is not None and not self._any_play_active()
              and not self._recording and not self._counting_down):
            # The recording check here is the same UX-only nicety as
            # _hotkey_record_toggle's own comment on its start branch
            # -- begin_play() already refuses on its own either way.
            self._eval("if (typeof switchToSection === 'function') switchToSection('play');"
                        "if (typeof beginPlay === 'function') beginPlay();")

    def _hotkey_pause_resume_play(self, count=1):
        if self._playing:
            self._eval("if (typeof switchToSection === 'function') switchToSection('play');")
            self.pause_resume_play()

    def _hotkey_save_to_queue(self, count=1):
        if self._play_loaded_task is not None and not self._any_play_active():
            self._eval("if (typeof switchToSection === 'function') switchToSection('play');"
                        "if (typeof saveToQueue === 'function') saveToQueue();")

    def _hotkey_queue_toggle(self, count=1):
        """Play Tasks and Stop Tasks used to be two separate hotkeys;
        now one toggle handles both -- see _hotkey_record_toggle's own
        docstring for the general reasoning. Same as Play: play_queue
        sets self._queue_playing = True immediately (see that method),
        no separate transitional state to account for here either."""
        if self._queue_playing:
            self._eval("if (typeof switchToSection === 'function') switchToSection('queue');")
            self.stop_queue()
        elif (self._task_queue and not self._any_play_active()
              and not self._recording and not self._counting_down):
            # Same UX-only nicety as _hotkey_play_toggle's own comment
            # -- play_queue() already refuses on its own either way.
            self._eval("if (typeof switchToSection === 'function') switchToSection('queue');")
            self.play_queue()

    def _hotkey_pause_resume_queue(self, count=1):
        if self._queue_playing:
            self._eval("if (typeof switchToSection === 'function') switchToSection('queue');")
            self.pause_resume_queue()

    def _hotkey_save_queue(self, count=1):
        if self._task_queue and not self._any_play_active():
            self._eval("if (typeof switchToSection === 'function') switchToSection('queue');"
                        "if (typeof saveQueue === 'function') saveQueue();")

    def _hotkey_skip_queue(self, count=1):
        if self._queue_playing:
            self._eval("if (typeof switchToSection === 'function') switchToSection('queue');")
            self.skip_queue_tasks(count)

    def _hotkey_prev_queue(self, count=1):
        if self._queue_playing:
            self._eval("if (typeof switchToSection === 'function') switchToSection('queue');")
            self.prev_queue_tasks(count)

    def get_hotkey_customize_state(self) -> dict:
        if not self._authenticated:
            return {}
        return {
            "validModifiers": [m.capitalize() if m != "cmd" else "Cmd" for m in _hotkeys.VALID_MODIFIERS],
            "validNamedKeys": [_hotkeys.format_hotkey_for_display(f"<{k}>")
                                for k in _hotkeys.VALID_NAMED_KEYS],
            "actions": [
                {
                    "key": a.key,
                    "label": a.label,
                    "current": _hotkeys.format_hotkey_for_display(_hotkeys.get_hotkey(a.key)),
                    "default": _hotkeys.format_hotkey_for_display(a.default),
                    "isDefault": _hotkeys.is_default(a.key),
                }
                for a in _hotkeys.ACTIONS
            ],
            "error": self._hotkey_customize_error,
            "toast": self._hotkey_customize_toast,
        }

    def save_custom_hotkeys(self, entries: dict):
        """entries: {action_key: typed_combo_string} for every action
        being saved -- always all 12 at once (see this session's own
        Customize Hotkeys section, which always submits every row
        together, not one at a time), so a save either fully succeeds
        or changes nothing at all, never leaving some actions updated
        and others not because a later row in the same batch turned
        out invalid.
        """
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._any_automation_active():
            # Saving new hotkeys means restarting the hotkey listener
            # process (see _start_hotkey_listener's own is_restart
            # handling) -- doing that while a recording/play/queue is
            # actively relying on that same listener risks a brief
            # window where neither the old nor new hotkey combo
            # actually works, right when someone might need Stop to
            # respond. The on-screen Stop/Cancel buttons still work
            # regardless (see win32_input.py's own self-window-
            # exclusion docstring on why those aren't hotkey-
            # dependent), so nothing is ever truly unstoppable the way
            # logout() guards against -- this is a smaller, still
            # worth avoiding, correctness/consistency gap, not a
            # stranding risk.
            error = "Can't change hotkeys while a recording or playback is in progress."
            self._hotkey_customize_error = error
            self._push_hotkey_customize_state()
            return {"ok": False, "error": error}

        self._hotkey_customize_error = ""
        valid_keys = {a.key for a in _hotkeys.ACTIONS}
        unknown = set(entries) - valid_keys
        if unknown:
            self._hotkey_customize_error = f"Unknown hotkey action(s): {', '.join(sorted(unknown))}."
            self._push_hotkey_customize_state()
            return {"ok": False, "error": self._hotkey_customize_error, "fieldErrors": {}}

        parsed = {}
        field_errors = {}
        requires_modifier_by_key = {a.key: a.requires_modifier for a in _hotkeys.ACTIONS}
        for key, raw in entries.items():
            combo, err = _hotkeys.parse_user_combo(
                raw or "", require_modifier=requires_modifier_by_key.get(key, True))
            if err:
                field_errors[key] = err
            else:
                parsed[key] = combo

        # Collisions -- two different actions ending up bound to the
        # exact same combo, which would mean only one of them ever
        # actually fires (see _start_hotkey_listener's own warning for
        # the same situation) -- checked here, before anything is
        # saved, so this is refused outright rather than silently
        # letting the second one win.
        combo_to_keys: dict = {}
        for key, combo in parsed.items():
            combo_to_keys.setdefault(combo, []).append(key)
        for combo, keys in combo_to_keys.items():
            if len(keys) > 1:
                label = _hotkeys.format_hotkey_for_display(combo)
                for key in keys:
                    field_errors[key] = (
                        f'"{label}" is already used by another action below -- '
                        f"each hotkey can only be bound to one action.")

        # Extended collision check -- also refuses a built-in action's
        # combo colliding with a Task Hotkeys assignment (see the
        # Task Hotkeys section further down, and that section's own
        # save_task_hotkey, which runs the identical check in the
        # other direction). Both directions share one unified
        # collision space, matching the single unified "hotkeys
        # already in use" table Task Hotkeys shows (see
        # get_task_hotkeys_state) -- a person can't accidentally steal
        # a task/queue's hotkey for a built-in action any more than
        # they could steal another built-in action's own.
        for key, combo in parsed.items():
            if key in field_errors:
                continue
            owner = self._task_hotkey_owner_of_combo(combo)
            if owner is not None:
                label = _hotkeys.format_hotkey_for_display(combo)
                field_errors[key] = (
                    f'"{label}" is already used by the Task Hotkeys assignment for '
                    f'"{owner}" -- free it up there first (Task Hotkeys section) or '
                    f"choose a different combination here.")

        if field_errors:
            self._hotkey_customize_error = "Fix the highlighted field(s) below and try again."
            self._push_hotkey_customize_state()
            return {"ok": False, "error": self._hotkey_customize_error, "fieldErrors": field_errors}

        for key, combo in parsed.items():
            _hotkeys.set_hotkey(key, combo)

        # Re-applies immediately -- restarts the actual OS-level
        # listener process with the freshly saved bindings (see
        # _start_hotkey_listener's own is_restart handling), so a
        # newly typed combo works right away rather than needing the
        # whole app relaunched.
        if self._authenticated:
            self._start_hotkey_listener(is_restart=True)

        self._hotkey_customize_toast = "Hotkeys saved."
        self._log.log_instant("", "Customize Hotkeys", "Saved new hotkey bindings.", "customize_hotkeys")
        self._push_log_state()
        self._push_hotkey_customize_state()
        self._push_hotkey_labels()  # every button's own hint text, elsewhere in the app
        # Task Hotkeys' own "hotkeys already in use" table includes
        # every one of these 14 built-in actions alongside its own
        # per-task/queue assignments (see get_task_hotkeys_state) --
        # pushed here so that table live-updates the instant a change
        # happens here, even if the person is currently sitting on the
        # Task Hotkeys screen rather than this one. Without this, that
        # table would only ever refresh the next time someone
        # navigated away from Task Hotkeys and back (or reloaded),
        # which is exactly the stale-until-revisited gap this feature
        # was explicitly asked to avoid.
        self._push_task_hotkeys_state()
        self._clear_toast_soon("_hotkey_customize_toast")  # one-shot
        return {"ok": True}

    def reset_custom_hotkeys(self):
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        for a in _hotkeys.ACTIONS:
            _hotkeys.reset_hotkey(a.key)
        if self._authenticated:
            self._start_hotkey_listener(is_restart=True)
        self._hotkey_customize_error = ""
        self._hotkey_customize_toast = "Hotkeys reset to defaults."
        self._log.log_instant("", "Customize Hotkeys", "Reset all hotkeys to defaults.", "customize_hotkeys")
        self._push_log_state()
        self._push_hotkey_customize_state()
        self._push_hotkey_labels()  # every button's own hint text, elsewhere in the app
        self._push_task_hotkeys_state()  # see save_custom_hotkeys' own identical call for why
        self._clear_toast_soon("_hotkey_customize_toast")  # one-shot
        return {"ok": True}

    def _hotkeys_dict(self) -> dict:
        # format_hotkey_for_display (not label_for, which only ever
        # recognized an exact CANDIDATES match) so a custom-typed
        # combo from the Customize Hotkeys section displays just as
        # cleanly under each button as a default one does, instead of
        # falling back to the raw pynput string. Shared by
        # get_initial_state (the full page load) and
        # _push_hotkey_labels below (a lightweight, targeted push for
        # just this one thing after a Customize Hotkeys save/reset,
        # rather than needing a full get_initial_state round trip to
        # get every button's own hint text back in sync with what was
        # just changed).
        return {a.key: _hotkeys.format_hotkey_for_display(_hotkeys.get_hotkey(a.key))
                for a in _hotkeys.ACTIONS}

    def _push_hotkey_labels(self):
        self._eval(f"window.applyHotkeyLabels({json.dumps(self._hotkeys_dict())})")

    def _push_hotkey_customize_state(self):
        self._eval(f"window.renderHotkeyCustomizeState({json.dumps(self.get_hotkey_customize_state())})")

    _HOTKEY_ACTION_HANDLERS = {
        "record_toggle": _hotkey_record_toggle,
        "cancel_record": _hotkey_cancel_record,
        "record_pause_resume": _hotkey_record_pause_resume,
        "play_toggle": _hotkey_play_toggle,
        "pause_resume_play": _hotkey_pause_resume_play,
        "save_to_queue": _hotkey_save_to_queue,
        "queue_toggle": _hotkey_queue_toggle,
        "pause_resume_queue": _hotkey_pause_resume_queue,
        "save_queue": _hotkey_save_queue,
        "skip_queue": _hotkey_skip_queue,
        "prev_queue": _hotkey_prev_queue,
        "special_action_toggle": _hotkey_special_action_toggle,
        "special_action_cancel": _hotkey_special_action_cancel,
        "screen_ir_toggle": _hotkey_screen_ir_toggle,
        "cancel_test_now": _hotkey_cancel_test_now,
        # ocr_text_toggle deliberately NOT here anymore -- see
        # hotkeys.py's own ACTIONS list comment on its retirement
        # (Option A: match type is now chosen inside the Screen IR
        # wizard itself, not by which of two separate hotkeys started
        # it). test_hotkey_action_handlers_dispatch_table_matches_
        # actions_schema (test_webui_app_helpers.py) enforces that this
        # dict's own keys and hotkeys.ACTIONS' own keys stay in exact
        # sync in both directions -- leaving a handler entry here for
        # an action no longer in ACTIONS at all would silently violate
        # that (a handler with nothing routing to it), the same way
        # leaving it in ACTIONS without a handler would silently mean
        # a registered hotkey nothing could ever respond to.
        # _hotkey_ocr_text_toggle itself is left defined on this class
        # (as a permanent no-op) rather than deleted outright, same
        # "don't force a rebuild from scratch if this ever comes back"
        # reasoning as everywhere else this retirement touched.
    }

    # -- Task Hotkeys (per-task/queue global hotkey triggers) -------------------
    #
    # A completely separate feature from Customize Hotkeys above, even
    # though it shares that section's own hotkey-listener machinery
    # and typed-combo parsing (see task_hotkey_persistence.py's own
    # module docstring for the full "why a separate registry"
    # reasoning). Customize Hotkeys owns the app's 14 fixed, built-in
    # action hotkeys; this owns an open-ended, grows-as-you-go mapping
    # from a hotkey combo straight to "start playing this ONE specific
    # task or queue" -- no picker, no confirmation, just an immediate
    # begin_play()/play_queue() with the same "start now, no scheduled
    # window" defaults the Play/Queue screens' own buttons use.

    def _task_hotkey_owner_of_combo(self, combo: str, exclude_identifier: Optional[str] = None) -> Optional[str]:
        """Returns the display name of whichever task/queue currently
        owns `combo` in the Task Hotkeys registry, or None if nothing
        does. Used by BOTH directions of the collision check this
        feature's own spec calls for: save_custom_hotkeys (above) uses
        this to refuse a built-in action stealing a task/queue's own
        combo, and save_task_hotkey (below) uses it to refuse two
        different tasks/queues sharing one. `exclude_identifier` lets
        save_task_hotkey re-check a combo against every OTHER
        assignment without tripping over the very entry it's about to
        overwrite (re-saving a task's own existing combo unchanged
        must not read as "colliding with itself")."""
        for identifier, entry in self._task_hotkey_assignments.items():
            if identifier == exclude_identifier:
                continue
            if entry.get("combo") == combo:
                return self._task_hotkey_display_name(identifier, entry)
        return None

    def _task_hotkey_display_name(self, identifier: str, entry: dict) -> str:
        """The human-readable name to show for a task/queue hotkey
        assignment -- looked up fresh from whichever cache
        (_recorded_tasks_cache/_saved_queues_cache) is currently
        authoritative for names, rather than a name snapshotted at
        save time, so a task/queue renamed elsewhere (Manage's own
        Rename button) is reflected here immediately without this
        registry itself needing to know or care that a rename
        happened -- the SAME "the path is the stable identifier, the
        name is just a live lookup" reasoning _schedule_state_dict's
        own by_path/by_qpath dicts already rely on for Schedule's own
        table. Falls back to the bare filename/folder name if the
        path no longer appears in either cache at all (e.g. the task
        was deleted but its hotkey assignment hasn't been cleaned up
        yet) -- never raises, never shows a blank name."""
        kind = entry.get("kind")
        cache = self._recorded_tasks_cache if kind == "task" else self._saved_queues_cache
        for item in cache:
            if item["path"] == identifier:
                return item["name"]
        return Path(identifier).stem

    def get_task_hotkeys_state(self) -> dict:
        """Backs the Task Hotkeys screen: the shared hotkey-syntax
        help text (same wording as Customize Hotkeys' own -- see
        app.js's renderTaskHotkeysState, which builds it from these
        same validModifiers/validNamedKeys fields the exact same way
        renderHotkeyCustomizeState already does), the task/queue
        picker lists, every current assignment (so the picker can
        pre-fill a hotkey field the moment something already assigned
        is clicked), and the single unified "hotkeys already in use"
        table this feature's own spec calls for -- built from BOTH
        hotkeys.ACTIONS (the 14 built-in actions) AND this registry
        side by side, not as two separate tables, so a person can see
        at a glance everything that's taken regardless of which of the
        two systems claimed it."""
        if not self._authenticated:
            return {}

        in_use = [
            {
                "label": a.label,
                "combo": _hotkeys.format_hotkey_for_display(_hotkeys.get_hotkey(a.key)),
                "source": "Built-in action",
            }
            for a in _hotkeys.ACTIONS
        ]
        for identifier, entry in self._task_hotkey_assignments.items():
            in_use.append({
                "label": self._task_hotkey_display_name(identifier, entry),
                "combo": _hotkeys.format_hotkey_for_display(entry["combo"]),
                "source": "Queue" if entry.get("kind") == "queue" else "Task",
            })
        # Sorted by combo purely for a stable, predictable reading
        # order (alphabetical by displayed key combo) -- there's no
        # inherently "correct" order across two structurally different
        # sources otherwise.
        in_use.sort(key=lambda row: row["combo"])

        assignments = {
            identifier: {
                "kind": entry.get("kind"),
                "combo": _hotkeys.format_hotkey_for_display(entry.get("combo", "")),
                "name": self._task_hotkey_display_name(identifier, entry),
            }
            for identifier, entry in self._task_hotkey_assignments.items()
        }

        return {
            "validModifiers": [m.capitalize() if m != "cmd" else "Cmd" for m in _hotkeys.VALID_MODIFIERS],
            "validNamedKeys": [_hotkeys.format_hotkey_for_display(f"<{k}>")
                                for k in _hotkeys.VALID_NAMED_KEYS],
            "taskList": self._recorded_tasks_cache,
            "queueList": self._saved_queues_cache,
            "assignments": assignments,
            "inUseTable": in_use,
            "error": self._task_hotkey_error,
            "fieldError": self._task_hotkey_field_error,
            "toast": self._task_hotkey_toast,
            # Same guard save_task_hotkey/reset_task_hotkeys themselves
            # enforce (see either's own docstring) -- surfaced here too
            # so the frontend can disable Save/Reset outright rather
            # than letting someone click through to a rejection.
            "guardActive": self._any_automation_active(),
        }

    def _push_task_hotkeys_state(self):
        self._eval(f"window.renderTaskHotkeysState({json.dumps(self.get_task_hotkeys_state())})")

    def save_task_hotkey(self, kind: str, identifier: str, combo_raw: str) -> dict:
        """Validates and persists ONE task/queue's hotkey assignment
        (or removes it outright, if `combo_raw` is blank -- the
        Task Hotkeys form's own Save button doubles as "clear this
        assignment" when the field is emptied out and saved, same as
        leaving a Customize Hotkeys field blank would be treated
        rather than a separate control being needed just for that).
        `identifier` is the task.json/queue-folder path string (see
        task_hotkey_persistence.py's own module docstring); `kind` is
        "task" or "queue", supplied by the caller (the frontend
        already knows which picker list the clicked item came from)
        rather than inferred here.

        Guarded by the exact same self._any_automation_active() check
        save_custom_hotkeys already enforces, for the identical reason
        given there: saving means restarting the shared hotkey
        listener process (see _start_hotkey_listener's own is_restart
        handling), and doing that while a recording/play/queue is
        actively relying on it risks a brief window where nothing
        responds, right when Stop might be needed most."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if kind not in ("task", "queue"):
            return {"ok": False, "error": "Unknown kind."}
        if self._any_automation_active():
            error = "Can't change a task/queue hotkey while a recording or playback is in progress."
            self._task_hotkey_error = error
            self._push_task_hotkeys_state()
            return {"ok": False, "error": error}

        self._task_hotkey_error = ""
        self._task_hotkey_field_error = ""
        raw = (combo_raw or "").strip()

        if not raw:
            # Blank field -- remove any existing assignment for this
            # identifier outright (see this method's own docstring).
            # Not an error, even if there was never an assignment to
            # begin with -- saving an already-empty field is a no-op
            # success, exactly like Customize Hotkeys never treats
            # re-saving an already-default row as any kind of failure.
            self._task_hotkey_assignments.pop(identifier, None)
        else:
            combo, err = _hotkeys.parse_user_combo(raw, require_modifier=True)
            if err:
                self._task_hotkey_field_error = err
                self._push_task_hotkeys_state()
                return {"ok": False, "error": err}

            # Collision check, BOTH directions -- against the 14
            # built-in actions (hotkeys.ACTIONS) and against every
            # OTHER task/queue assignment (excluding this identifier's
            # own current one, so re-saving it unchanged never reads
            # as colliding with itself). See save_custom_hotkeys' own
            # extended check above for the reverse direction of this
            # exact same unified collision space.
            for a in _hotkeys.ACTIONS:
                if _hotkeys.get_hotkey(a.key) == combo:
                    label = _hotkeys.format_hotkey_for_display(combo)
                    err = (f'"{label}" is already used by the built-in action '
                           f'"{a.label}" -- free it up in Customize Hotkeys first, or '
                           f"choose a different combination here.")
                    self._task_hotkey_field_error = err
                    self._push_task_hotkeys_state()
                    return {"ok": False, "error": err}
            owner = self._task_hotkey_owner_of_combo(combo, exclude_identifier=identifier)
            if owner is not None:
                label = _hotkeys.format_hotkey_for_display(combo)
                err = (f'"{label}" is already assigned to "{owner}" -- free it up there '
                       f"first, or choose a different combination here.")
                self._task_hotkey_field_error = err
                self._push_task_hotkeys_state()
                return {"ok": False, "error": err}

            self._task_hotkey_assignments[identifier] = {"kind": kind, "combo": combo}

        if self._task_hotkey_assignments:
            _task_hotkey_persistence.save_task_hotkeys(self._task_hotkey_assignments)
        else:
            _task_hotkey_persistence.clear_task_hotkeys()

        # Re-applies immediately -- same "restart the shared listener
        # process so a newly typed/removed combo takes effect right
        # away, no relaunch needed" reasoning as save_custom_hotkeys'
        # own identical call.
        if self._authenticated:
            self._start_hotkey_listener(is_restart=True)

        # display_name is looked up fresh via _task_hotkey_display_name
        # rather than reused from anywhere above -- it needs to work
        # identically whether this identifier still has an assignment
        # (the "saved" branch) or just lost its last one (the
        # "cleared" branch, where self._task_hotkey_assignments no
        # longer has an entry for it at all) -- {"kind": kind} is a
        # throwaway stand-in entry, just enough for that lookup's own
        # cache-selection logic (task vs. queue cache) to work.
        display_name = self._task_hotkey_display_name(
            identifier, self._task_hotkey_assignments.get(identifier, {"kind": kind}))
        if raw:
            combo_display = _hotkeys.format_hotkey_for_display(self._task_hotkey_assignments[identifier]["combo"])
            self._task_hotkey_toast = f"Hotkey saved for '{display_name}'."
            description = f"Assigned {combo_display}."
        else:
            self._task_hotkey_toast = f"Hotkey cleared for '{display_name}'."
            description = "Hotkey assignment removed."
        self._log.log_instant(display_name, "Task Hotkeys", description, "task_hotkeys")
        self._push_log_state()
        self._push_task_hotkeys_state()
        self._clear_toast_soon("_task_hotkey_toast")  # one-shot
        return {"ok": True}

    def reset_task_hotkeys(self, items: list) -> dict:
        """Bulk-removes the hotkey assignment for every {kind,
        identifier} dict in `items` -- the one action this feature's
        own spec explicitly calls for multi-select on (see the Task
        Hotkeys picker's own checkbox column, mirroring Manage's own
        bulk-delete checkbox pattern). A single-item list works
        exactly the same way, so this is also what backs an
        individual Reset click on the assignment form, not just the
        bulk picker action.

        Same guard, same listener-restart, same overall shape as
        save_task_hotkey above -- see that method's own docstring for
        why both exist."""
        if not self._authenticated:
            return {"ok": False, "error": "Not logged in."}
        if self._any_automation_active():
            error = "Can't change a task/queue hotkey while a recording or playback is in progress."
            self._task_hotkey_error = error
            self._push_task_hotkeys_state()
            return {"ok": False, "error": error}

        self._task_hotkey_error = ""
        removed_names = []
        for item in (items or []):
            identifier = item.get("identifier")
            if identifier is None or identifier not in self._task_hotkey_assignments:
                continue
            entry = self._task_hotkey_assignments[identifier]
            removed_names.append(self._task_hotkey_display_name(identifier, entry))
            del self._task_hotkey_assignments[identifier]

        if not removed_names:
            return {"ok": True}  # nothing to do -- not an error

        if self._task_hotkey_assignments:
            _task_hotkey_persistence.save_task_hotkeys(self._task_hotkey_assignments)
        else:
            _task_hotkey_persistence.clear_task_hotkeys()

        if self._authenticated:
            self._start_hotkey_listener(is_restart=True)

        count = len(removed_names)
        self._task_hotkey_toast = (
            f"Hotkey removed for '{removed_names[0]}'." if count == 1
            else f"Hotkeys removed for {count} tasks/queues.")
        self._log.log_instant(
            ", ".join(removed_names), "Task Hotkeys",
            f"Removed hotkey assignment{'s' if count != 1 else ''} for: {', '.join(removed_names)}.",
            "task_hotkeys")
        self._push_log_state()
        self._push_task_hotkeys_state()
        self._clear_toast_soon("_task_hotkey_toast")  # one-shot
        return {"ok": True}

    def _reconcile_task_hotkey_assignment(self, old_path: Path, new_path: "Path | None"):
        """Keeps the Task Hotkeys registry (self._task_hotkey_assignments,
        keyed by task.json/queue-folder path -- see
        task_hotkey_persistence.py's own module docstring) from
        silently going stale whenever Manage deletes or renames the
        exact task/queue a hotkey happens to be bound to.

        This is the one piece of state that _delete_recorded_task_path/
        delete_saved_queues/rename_recorded_task/rename_saved_queue
        DIDN'T already migrate the way they already do for
        self._play_loaded_task_path/_describe_loaded_task_path/
        _edit_loaded_task_path/_current_queue_path above -- Task
        Hotkeys was added in a later round than all four of those
        call sites, and none of them were revisited to fold this
        registry into the same cleanup.

        Without this, deleting a task/queue that had a hotkey left a
        permanently dangling entry behind: still occupying that combo
        (so it could never be reassigned to anything else), still
        showing up in the "hotkeys already in use" table -- under a
        wrong, misleading label to boot, since
        _task_hotkey_display_name's own fallback (Path(identifier).stem)
        resolves to the literal word "task" for any folder-based
        task, not the deleted task's real former name -- and, if its
        combo were ever pressed again, silently failing to start
        anything (_start_task_via_hotkey's own "hotkey_load_failed"
        notification) with no visible link back to Task Hotkeys itself
        explaining why. Renaming was equally affected: the assignment
        stayed keyed to the OLD path, which no longer appears in
        _recorded_tasks_cache/_saved_queues_cache at all after a
        rename (the folder itself is moved, not just relabeled), so a
        renamed task's hotkey silently stopped being findable by
        get_task_hotkeys_state's own by-path lookups even though the
        combo itself was still technically reserved underneath.

        `new_path=None` means "this task/queue was deleted" -- the
        assignment (if any) is dropped outright. A concrete `new_path`
        means "this task/queue was renamed from old_path to new_path"
        -- the assignment (if any) is moved to the new key, keeping
        its combo, exactly like _play_loaded_task_path etc. above
        already move forward across a rename rather than being lost.

        Callers are responsible for persisting (_task_hotkey_persistence.
        save_task_hotkeys/clear_task_hotkeys), restarting the listener
        (_start_hotkey_listener(is_restart=True) -- the running
        process's own dispatch table still has the OLD identifier
        baked in otherwise) and re-pushing state (_push_task_hotkeys_
        state) themselves, same as save_task_hotkey/reset_task_hotkeys
        already do -- this method only touches the in-memory dict, so
        one caller deleting/renaming several tasks/queues in a loop
        can do all of that exactly once at the end instead of once per
        item."""
        old_key = str(old_path)
        entry = self._task_hotkey_assignments.pop(old_key, None)
        if entry is None:
            return False
        if new_path is not None:
            self._task_hotkey_assignments[str(new_path)] = entry
        return True

    def _currently_active_label(self) -> str:
        """A short human-readable description of whatever's currently
        occupying the shared Play/Queue engine -- used only by
        _start_task_via_hotkey/_start_queue_via_hotkey's own "Hotkey
        Skipped -- Already Running" log entry (see either method's
        docstring), so that entry can name what's actually running,
        not just that SOMETHING is."""
        if self._playing and self._play_loaded_task is not None:
            return self._play_loaded_task.name
        if self._queue_playing:
            return self._current_queue_name or "the current queue"
        if self._preview_active:
            return "a Preview"
        return "another automation"

    def _hotkey_run_completion_watcher(self, thread: threading.Thread, label: str):
        """Waits for a hotkey-triggered run's own worker thread to
        finish, then fires the exact same notifications.py "completed"
        /"failed" event a scheduled run's own _run_scheduled_item
        fires after ITS join() returns (see that method) -- reused
        here rather than duplicated, so a hotkey-triggered run gets
        the identical desktop/webhook visibility a scheduled run
        already gets, per this feature's own notification-tie-in
        requirement. Runs on its own daemon thread (spawned by
        _start_task_via_hotkey/_start_queue_via_hotkey right after
        kicking the run off) specifically so the hotkey reader thread
        itself (_hotkey_reader_loop) never blocks waiting for an
        entire task/queue run to finish before it can notice the NEXT
        hotkey press."""
        try:
            thread.join()
            self._notify("completed", label)
        except Exception:
            self._notify("failed", label)

    def _start_task_via_hotkey(self, identifier: str):
        """Entry point invoked from the hotkey reader thread (see
        _hotkey_reader_loop) when a task-specific global hotkey fires
        -- never called from a button click. Mirrors
        _run_scheduled_item's own task branch: load the task into the
        exact same _play_loaded_task slot the interactive Play screen
        itself uses (via _load_play_task, not a separate/duplicated
        loader), then start it with begin_play()'s own "repeat once,
        start right now, no scheduled stop deadline" defaults -- the
        same defaults leaving every one of Play's own date/time fields
        blank already produces. Because this ends up calling the exact
        same begin_play() the Play screen's own button calls, the run
        that results is genuinely indistinguishable from one started
        by hand: it shows up in Play's own live state, and Play's own
        Stop button (and the floating STOP window) already fully
        control it with zero extra code needed anywhere for that (see
        this feature's own spec on why no new pause/stop UI belongs in
        Task Hotkeys itself).

        Already-running behavior: if ANYTHING is already playing
        (_any_play_active()) -- or a recording is in progress -- this
        new run is skipped outright, never silently queued and never
        silently dropped with no trace. A distinct "Hotkey Skipped --
        Already Running" entry is logged instead, naming both this
        hotkey's own intended target and whatever's actually running
        right now, matching the same "always leave a visible trace,
        never a silent no-op" precedent Schedule Skipped -- Session
        Locked and Schedule Missed -- Interrupted Mid-Run already set
        for their own, different reasons."""
        if not self._authenticated:
            return
        entry = self._task_hotkey_assignments.get(identifier, {"kind": "task"})
        label = self._task_hotkey_display_name(identifier, entry)

        if self._any_play_active() or self._recording or self._counting_down:
            running_label = self._currently_active_label() if self._any_play_active() else "a recording"
            self._log.log_instant(
                label, "Hotkey Skipped -- Already Running",
                f"A hotkey-triggered start for '{label}' was skipped -- "
                f"'{running_label}' is already running. Hotkey-triggered runs never "
                f"queue up silently; press the hotkey again once the current run "
                f"finishes.",
                "task_hotkeys", status="failed")
            self._push_log_state()
            return

        self._eval("if (typeof switchToSection === 'function') switchToSection('play');")
        result = self._load_play_task(Path(identifier))
        if not result.get("ok"):
            self._notify("failed", label, details={"reason": "hotkey_load_failed"})
            return
        play_result = self.begin_play("1")
        if not play_result.get("ok"):
            self._notify("failed", label, details={"reason": "hotkey_start_failed"})
            return
        self._notify("started", label)
        thread = self._play_thread
        if thread is not None:
            watcher = threading.Thread(
                target=self._hotkey_run_completion_watcher, args=(thread, label), daemon=True)
            watcher.start()

    def _start_queue_via_hotkey(self, identifier: str):
        """Queue's own version of _start_task_via_hotkey -- see that
        method's docstring for the full reasoning, identical in every
        respect except loading through _load_saved_queue (the same
        loader the Queue screen's own picker uses) and starting via
        play_queue() (Queue's own "start now" flow, which -- unlike
        Play -- has no repeat-count/date-time settings of its own to
        default at all; each queue entry already carries its own
        repeat count and timing from when it was originally saved to
        the queue, unaffected by how the run itself was triggered)."""
        if not self._authenticated:
            return
        entry = self._task_hotkey_assignments.get(identifier, {"kind": "queue"})
        label = self._task_hotkey_display_name(identifier, entry)

        if self._any_play_active() or self._recording or self._counting_down:
            running_label = self._currently_active_label() if self._any_play_active() else "a recording"
            self._log.log_instant(
                label, "Hotkey Skipped -- Already Running",
                f"A hotkey-triggered start for '{label}' was skipped -- "
                f"'{running_label}' is already running. Hotkey-triggered runs never "
                f"queue up silently; press the hotkey again once the current run "
                f"finishes.",
                "task_hotkeys", status="failed")
            self._push_log_state()
            return

        self._eval("if (typeof switchToSection === 'function') switchToSection('queue');")
        result = self._load_saved_queue(Path(identifier))
        if not result.get("ok"):
            self._notify("failed", label, details={"reason": "hotkey_load_failed"})
            return
        play_result = self.play_queue()
        if not play_result.get("ok"):
            self._notify("failed", label, details={"reason": "hotkey_start_failed"})
            return
        self._notify("started", label)
        thread = self._queue_thread
        if thread is not None:
            watcher = threading.Thread(
                target=self._hotkey_run_completion_watcher, args=(thread, label), daemon=True)
            watcher.start()

    # -- shutdown -----------------------------------------------------------

    def _on_closing(self) -> Optional[bool]:
        """Registered on window.events.closing (fires BEFORE the
        window actually disappears, unlike events.closed -- see
        _shutdown's own docstring -- and, confirmed directly from
        pywebview's own source, a handler returning False here
        genuinely vetoes the close: pywebview's Event.set() reports
        "at least one handler vetoed" whenever any registered handler
        returns False, and every platform backend's own close handler
        checks that before actually tearing the window down).

        Deliberately does NOT show a synchronous, blocking
        confirmation dialog and wait for a click -- that would mean
        holding up the GTK/WebView2/Cocoa main loop's own close
        handling on a cross-thread round trip to the frontend, and
        getting that wrong (a dialog that somehow never resolves) risks
        permanently freezing the app's ability to close at all except
        by force-killing it. Instead: if anything's actually running,
        veto this close attempt, kick off the exact same graceful
        stop-and-save _shutdown() already does correctly (in the
        background, so this returns immediately rather than blocking
        the close handler itself), and tell the person plainly why
        their close didn't immediately work. Once that finishes (a
        couple seconds at most -- see _shutdown's own timeouts),
        a second close attempt finds nothing active and goes through
        normally. A little more friction than instantly vanishing
        mid-recording, but nothing about it can get permanently
        stuck.

        Background/tray mode changes this branch entirely (checked
        FIRST, before any of the above): if a real tray icon is
        currently running (self._tray is not None -- see that
        attribute's own docstring), closing the window always just
        hides it, regardless of whether anything's actively running.
        That's the whole point of enabling background/tray mode in the
        first place -- a recording/playback/schedule shouldn't need to
        stop just because the window closed; Quit, from the tray
        icon's own menu, is the only thing that ends the process from
        this point on."""
        if self._tray is not None:
            if self._window is not None:
                try:
                    self._window.hide()
                except Exception:
                    pass
            return False
        if not self._any_automation_active():
            return None
        self._show_floating_toast(
            "A recording or playback was in progress -- stopping and saving it now. "
            "Close the app again in a moment.", kind="info")
        threading.Thread(target=self._shutdown, daemon=True).start()
        return False

    def _shutdown(self):
        """Best-effort cleanup when the app is actually closing --
        wired to window.events.closed (see the bottom of this module),
        so everything here runs after the window is already gone; the
        person closing the app gets no chance to see or react to
        anything that happens in here. Every branch below is
        deliberately wrapped in its own try/except: one piece failing
        to clean up must never stop the rest from at least trying.

        Recording specifically reuses the real stop_record() -- not
        just the bare Recorder.stop() this used to call directly --
        because stop_record() is what actually SAVES the task to disk
        (builds the Task, writes task.json, updates caches); the raw
        Recorder.stop() call only stops capturing and returns the
        events, discarding them the moment nothing holds onto the
        return value. That gap meant force-closing the app during an
        active recording silently discarded the entire task, with no
        warning before the window closed and no indication afterward
        that anything was lost.

        Queue gets the same graceful-stop signaling Play already had
        -- previously missing here entirely. This matters for a
        concrete, physical reason, not just tidiness: Player.play()
        has a force-release safety net so a mid-drag/mid-click
        interruption doesn't leave a mouse button stuck down at the OS
        level, but that safety net only runs if playback is stopped
        via its own stop_event, not if the whole process is torn down
        out from under it. Without this, force-closing mid-Queue-run
        risked leaving a mouse button physically held down until
        clicked again elsewhere."""
        self._stop_hotkey_watchdog()
        if self._counting_down or self._recording:
            try:
                self.stop_record()
            except Exception:
                pass
        if self._playing and self._play_stop_event is not None:
            try:
                self._play_stop_event.set()
                if self._play_thread is not None:
                    self._play_thread.join(timeout=2)
            except Exception:
                pass
        if self._queue_playing and self._queue_stop_event is not None:
            try:
                self._queue_stop_event.set()
                if self._queue_thread is not None:
                    self._queue_thread.join(timeout=2)
            except Exception:
                pass
        try:
            self._stop_hotkey_listener()
        except Exception:
            pass
        try:
            if self._expose_server.is_running():
                self._expose_server.stop()
        except Exception:
            pass
        try:
            # Real, confirmed gap this session found: the QuickTunnel
            # (cloudflared) process backing "Expose API publicly" was
            # never stopped here at all -- only self._expose_server
            # above was, a separate object. If a tunnel was active,
            # its child process survived the app closing entirely,
            # left running with this app's own folder as its current
            # directory -- which is exactly the kind of leftover
            # handle that can block a folder's own deletion later
            # (see uninstall.py's own extra_pids safety net, which
            # this same PID also feeds into, as a second layer against
            # exactly this).
            if self._tunnel.is_running():
                self._tunnel.stop()
        except Exception:
            pass
        try:
            self._local_media_server.stop()
        except Exception:
            pass
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
            self._tray = None


def _get_workarea():
    """Returns (x, y, width, height) of the primary screen's usable
    desktop area -- i.e. its resolution minus whatever's reserved for
    the taskbar (Windows), menu bar + Dock (macOS), or panels, so a
    centered window lands in the space the user can actually see and
    doesn't get tucked under or overlapped by them.

    Precise on Windows and macOS, via the same OS APIs the window
    manager itself uses to lay out maximized windows:
    - Windows: SystemParametersInfoW(SPI_GETWORKAREA), a Win32 call
      that returns the desktop rect with the taskbar already excluded
      on whichever edge it's docked to.
    - macOS: AppKit's NSScreen.visibleFrame(), which already excludes
      the menu bar and Dock. AppKit's coordinate origin is bottom-left
      of the screen, so its y is flipped here to match the top-left
      convention every other platform (and pywebview's x/y window
      params) use.

    Falls back to tkinter's raw screen size for any other platform (or
    if either OS call fails for some reason) -- there's no equivalent
    stdlib work-area query for GTK, so this can slightly overestimate
    the usable area there; _centered_geometry's own clamping still
    keeps the window fully on-screen even so, it just won't dodge a
    panel as precisely."""
    if sys.platform == "win32":
        try:
            import ctypes

            class _RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long),
                ]

            rect = _RECT()
            SPI_GETWORKAREA = 0x0030
            ok = ctypes.windll.user32.SystemParametersInfoW(
                SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
            )
            if ok:
                return (
                    rect.left, rect.top,
                    rect.right - rect.left, rect.bottom - rect.top,
                )
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            from AppKit import NSScreen  # noqa: PLC0415 -- macOS-only, pywebview already depends on pyobjc there
            screen = NSScreen.mainScreen()
            visible = screen.visibleFrame()
            full = screen.frame()
            x = visible.origin.x
            width = visible.size.width
            height = visible.size.height
            y = full.size.height - (visible.origin.y + visible.size.height)
            return x, y, width, height
        except Exception:
            pass

    size = _get_screen_size()
    if size is not None:
        w, h = size
        return 0, 0, w, h
    return None


def _win_logical_pixel_scale():
    """Logical-to-physical pixel scale factor for the primary display
    (e.g. 1.25 at 125% Windows display scaling), matching exactly what
    pywebview's WinForms backend computes internally for itself
    (webview/platforms/winforms.py's `_scale` property, via
    GetDpiForWindow(...)/96).

    This matters because `webview.create_window`'s width/height/x/y
    arguments are documented -- and implemented -- as *logical*
    pixels: pywebview multiplies whatever we pass in by that same
    scale factor before applying it to the actual native window. Since
    _get_workarea()/_centered_geometry() above work in *physical*
    pixels (SystemParametersInfoW returns physical pixels once the
    process is DPI-aware, which is exactly what ensure_dpi_awareness()
    sets up, and physical pixels are also the natural unit for "how
    big should this look on screen"), that geometry has to be divided
    by this same scale before being handed to create_window on
    Windows -- otherwise the scale factor gets applied twice (once by
    us not dividing it out, once by pywebview), so the window comes
    out visibly oversized and off-center on any scaled display
    (125%/150%/etc., the Windows default on most modern laptops and
    high-DPI monitors).

    Uses GetDpiForSystem, available on Windows 10 1607+; on anything
    older, or if the call fails, 1.0 is a safe no-op fallback (the
    window will simply come out correctly sized/positioned as if the
    display were unscaled)."""
    try:
        import ctypes
        return ctypes.windll.user32.GetDpiForSystem() / 96.0
    except Exception:
        return 1.0


def _get_screen_size():
    """Reliable, timing-independent screen size query. `webview.screens`
    turned out to be the wrong tool for this: on at least one real
    Windows setup it produced a window placed toward the bottom-right of
    the screen instead of centered, almost certainly because it was
    being queried *before* any webview window (or the underlying GUI
    toolkit's display connection) existed yet -- silently returning
    nothing usable at that point rather than raising, so the fallback
    path (no explicit x/y) kicked in and the OS picked its own default
    placement instead of centering. Tkinter is stdlib, its screen-size
    query has always been synchronously available with no such
    first-window-must-exist caveat, and it's created/destroyed here
    without ever being shown (withdrawn immediately) purely to read
    two numbers -- it never appears as a visible window."""
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        w = root.winfo_screenwidth()
        h = root.winfo_screenheight()
        root.destroy()
        return w, h
    except Exception:
        return None


def _centered_geometry(desired_width: int, desired_height: int, min_width: int = 200,
                        min_height: int = 150):
    """Fixed size, but clamped to (and truly centered -- both
    horizontally and vertically -- within) the actual primary screen's
    *usable* area (see _get_workarea). A hardcoded size can genuinely
    run past the edge of a shorter/narrower display (a small laptop,
    an unusual resolution) with no way to reach whatever got pushed
    off-screen, since the window is deliberately non-resizable. Falls
    back to the unclamped desired size (letting the OS pick placement)
    if screen info isn't available for some reason -- better than
    crashing startup over a sizing nicety."""
    width, height = desired_width, desired_height
    x = y = None
    area = _get_workarea()
    if area is not None:
        area_x, area_y, area_w, area_h = area
        width = min(desired_width, max(min_width, int(area_w)))
        height = min(desired_height, max(min_height, int(area_h)))
        x = int(area_x + max(0, (area_w - width) // 2))
        y = int(area_y + max(0, (area_h - height) // 2))
    return width, height, x, y


class _SuppressUserDataCleanupWarning(logging.Filter):
    """On Windows, pywebview logs a WARNING on shutdown ("Failed to
    delete user data folder: [WinError 32] ...") when it can't remove
    the WebView2 private-mode temp profile folder because the WebView2
    browser subprocess is still holding a lock on files under it for a
    moment after close. pywebview already wraps that deletion in a
    try/except -- it's purely a noisy exit message with no effect on
    the app -- so this filters out only that one message and leaves
    every other pywebview log line (including genuine startup/runtime
    errors, which log at ERROR) untouched. Deliberately not solved by
    switching pywebview to a persistent (non-private-mode) profile
    folder instead: that trades a cosmetic warning for a real failure
    mode, since a profile folder left behind by an unclean previous
    exit can be locked and cause WebView2's environment creation to
    fail outright on the next launch -- a blank, non-rendering window.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return "Failed to delete user data folder" not in record.getMessage()


# Fixed window dimensions -- roomy enough for the sidebar (168px) plus
# the widest form content (max-width: 640px in CSS, centered within
# whatever's left) without feeling like a maximized app, while still
# comfortably fitting a typical laptop display. `_centered_geometry`
# clamps these down further on anything smaller.
_WINDOW_WIDTH = 1080
_WINDOW_HEIGHT = 760
_WINDOW_MIN_WIDTH = 860
_WINDOW_MIN_HEIGHT = 560


def launch(start_mode: str = "record", headless: bool = False):
    """headless: True only when launched via the OS's own autostart
    entry (see autostart.py) -- creates the window hidden from the
    start instead of visible, so a background-launched session doesn't
    flash a window on screen the instant someone logs into their OS.
    Has no effect at all unless background/tray mode is also actually
    enabled (see background_settings.py) -- a stale --headless flag
    with that preference since turned off still shows the window
    normally, same reasoning as cli.py's own comment on this same
    parameter.

    Background/tray mode itself, when enabled, changes three things
    regardless of whether THIS particular launch is headless or not:
    a tray icon is created before the GUI event loop starts (see
    tray.py's own module docstring on why that ordering matters),
    closing the window hides it instead of fully quitting (see
    Api._on_closing's own updated docstring), and Quit is only ever
    reachable from the tray icon's own menu from that point on."""
    try:
        import pynput  # noqa: F401
    except ImportError:
        print("pynput is required for recording/playback. Install with: "
              "pip install pynput", file=sys.stderr)
        sys.exit(1)

    logging.getLogger("pywebview").addFilter(_SuppressUserDataCleanupWarning())

    # Must happen before any window is created -- see platform_setup's
    # docstring. This affects pynput's coordinate reporting for the
    # *target* application being recorded/played, not our own window's
    # rendering (WebView2/WebKit handle their own DPI scaling
    # correctly regardless), so it's still needed here.
    ensure_dpi_awareness()

    api = Api(initial_section=start_mode)
    api.try_auto_login()
    api.resume_persisted_schedule()

    background_enabled = _background_settings.load_settings()["enabled"]
    start_hidden = headless and background_enabled

    # Fixed-size *default*, centered on launch -- but resizable=True
    # now, per request: the earlier fixed/locked window was deliberate
    # (a utility app doesn't need to fill the screen by default), but
    # the person using it should still be free to maximize or resize
    # by hand if they want more room, rather than being locked out of
    # it entirely. On Windows, pywebview's WinForms backend ties the
    # maximize button directly to this same setting (MaximizeBox
    # mirrors `resizable`), so there's no separate flag needed to
    # re-enable it -- same single cross-platform setting as before,
    # just flipped.
    width, height, x, y = _centered_geometry(
        _WINDOW_WIDTH, _WINDOW_HEIGHT,
        min_width=_WINDOW_MIN_WIDTH, min_height=_WINDOW_MIN_HEIGHT,
    )
    # The geometry above is in physical pixels (see _get_workarea's
    # docstring), but pywebview's WinForms backend treats
    # create_window's width/height/x/y as logical pixels and scales
    # them up itself -- see _win_logical_pixel_scale's docstring for
    # why. Converting back to logical pixels here is what actually
    # makes the window land at the size/position we computed, instead
    # of being scaled a second time (visibly oversized and off-center
    # on any scaled display). Only WinForms does this internal
    # scaling; on macOS/Linux the physical-pixel geometry is used as
    # computed.
    if sys.platform == "win32":
        scale = _win_logical_pixel_scale()
        if scale and scale != 1.0:
            width = max(1, round(width / scale))
            height = max(1, round(height / scale))
            if x is not None:
                x = round(x / scale)
            if y is not None:
                y = round(y / scale)
    window = webview.create_window(
        "memory_asst",
        url=str(_ASSETS_DIR / "index.html"),
        js_api=api,
        width=width,
        height=height,
        x=x,
        y=y,
        resizable=True,
        background_color="#070b13",
        hidden=start_hidden,
    )
    api._set_window(window)
    window.events.closing += api._on_closing
    window.events.closed += api._shutdown

    icon_path = _resolve_icon_path()

    if background_enabled:
        # Built and started BEFORE webview.start() below -- see
        # tray.py's own module docstring for exactly why that ordering
        # is what makes pystray's run_detached() correctly share
        # pywebview's own GUI event loop instead of needing (or
        # fighting with) one of its own. Kept on the Api instance
        # itself (api._tray) so _on_closing can tell whether
        # background/tray mode is genuinely active right now -- not
        # just "was requested" -- since tray.start() can itself fail
        # soft (see that method's own docstring) on a machine that
        # can't actually show one; closing must never silently become
        # unrecoverable just because the tray icon didn't come up.
        tray_controller = _tray.TrayController(
            on_open=lambda: _tray_open(api, window),
            on_quit=lambda: _tray_quit(api, window),
            icon_path=icon_path,
        )
        if tray_controller.start():
            api._tray = tray_controller

    # NOT api._start_hotkey_listener() here -- global hotkeys are only
    # started once, from Api._finish_login, after a successful
    # login/setup. Starting them unconditionally at process start (the
    # old behavior) would mean a hotkey -- e.g. Ctrl+Alt+Shift+R for Record
    # -- could trigger a real action while the login/setup screen is
    # still showing and nothing has been authenticated yet, which
    # would make the login screen a UI-only gate with an unlocked back
    # door right next to it. See Api's "Authentication" section for
    # the full reasoning.
    # debug=True enables each platform's own real developer tools
    # (F12, or right-click -> Inspect) inside this window -- gated
    # behind an env var rather than always on, so ordinary use never
    # shows a "developer" surface by default, but it's one env var
    # away when actually needed. Reported request: multiple rounds of
    # "the URL still isn't showing" that this sandbox's own testing
    # (real cloudflared binary, real backend calls, a real headless
    # browser) could not reproduce -- meaning whatever's actually
    # happening is specific to the real desktop window's own real
    # browser engine on the real machine seeing the problem, which is
    # exactly what real devtools, opened on THAT machine, can show
    # directly (console errors, the actual Network/API calls firing or
    # not, the DOM as it genuinely renders) instead of this session
    # continuing to guess from the outside.
    webview.start(icon=icon_path, debug=bool(os.environ.get("MEMORY_ASST_DEBUG")))


def launch_doc_window():
    """Opens the documentation window (`memory_asst --doc`) -- a
    plain, static HTML page (doc.html) with NO backend API binding at
    all (no js_api=, unlike launch() above): nothing in the doc page
    ever calls back into Python, it's pure reference content. A
    deliberately separate, much simpler window-creation path rather
    than reusing launch()'s own -- no pynput requirement (viewing
    documentation needs no recording/playback capability at all), no
    DPI-awareness/background-tray/geometry complexity that only
    matters for the main app's own interactive window. Blocks until
    the window is closed, exactly like launch() does -- this is the
    entire lifetime of the process for a `--doc` invocation, there's
    nothing else running alongside it."""
    icon_path = _resolve_icon_path()
    webview.create_window(
        "memory_asst -- Documentation",
        url=str(_ASSETS_DIR / "doc.html"),
        width=1100,
        height=800,
        min_size=(700, 500),
        resizable=True,
        background_color="#070b13",
    )
    webview.start(icon=icon_path, debug=bool(os.environ.get("MEMORY_ASST_DEBUG")))


def open_doc_window_from_running_app(section_id: Optional[str] = None):
    """Opens the documentation window AS A NEW WINDOW inside the main
    app's own ALREADY-RUNNING event loop -- called from a "Learn
    more" link anywhere in the main app's own UI (see Api.open_doc_
    window below), now that bulky inline explanations throughout
    index.html have been trimmed down in favor of pointing here
    instead. Deliberately NOT the same code path as launch_doc_
    window() above (used only for a standalone `memory_asst --doc`
    invocation, which has no event loop yet and must start its own
    via webview.start()) -- the main app's own webview.start() call is
    already running by the time this is ever reached, and calling it
    a second time from the same process is not how pywebview's own
    multi-window support works; only create_window() is needed here,
    which pywebview picks up into the SAME already-running loop
    automatically.

    section_id: optional -- deep-links straight to that section (see
    doc.js's own DOMContentLoaded handler, which already reads
    location.hash for exactly this) instead of opening on the
    documentation's own default first page."""
    url = str(_ASSETS_DIR / "doc.html")
    if section_id:
        url += f"#{section_id}"
    webview.create_window(
        "memory_asst -- Documentation",
        url=url,
        width=1100,
        height=800,
        min_size=(700, 500),
        resizable=True,
        background_color="#070b13",
    )


def _tray_open(api: "Api", window) -> None:
    """The tray menu's "Open" action (and the tray icon's own default
    click). Shows the window, and -- if a schedule notification fired
    since the last time this ran -- also jumps straight to the
    Schedule screen. See _notify_schedule_item's own docstring for why
    this exists: pystray's own notifications have no click action of
    their own at all, so the tray icon itself is the practical stand-
    in for "click the notification to see what it was about." An
    ordinary Open with no pending notification just shows the window
    where it was left, without changing section."""
    try:
        window.show()
    except Exception:
        pass
    if api._schedule_notification_pending:
        api._schedule_notification_pending = False
        api._eval("if (typeof switchToSection === 'function') switchToSection('schedule');")


def _tray_quit(api: "Api", window) -> None:
    """The tray menu's own "Quit" action -- runs the real, full
    shutdown sequence (the same one an ordinary close-without-tray-mode
    already uses) and then actually ends the process. Nothing else
    will: pystray's own icon.stop() (already called by
    TrayController._handle_quit right after this) only ends the tray
    icon's own part of things, not the rest of the app -- window.destroy()
    is what actually breaks webview.start() out of its own blocking
    event loop, the only way this process legitimately exits once
    background/tray mode has kept it running past every window close
    up to this point."""
    try:
        api._shutdown()
    except Exception:
        pass
    try:
        window.destroy()
    except Exception:
        pass
