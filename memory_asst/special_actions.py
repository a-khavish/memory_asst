"""
System-level "special actions" -- set the volume, take a screenshot,
and so on -- insertable into a task while editing it, never captured
live while Recording.

# Why these can't be recorded live

Every other event type in this app captures something a person visibly
*did*: a click at a coordinate, a key that was pressed, text that was
typed. These aren't that. A few concrete reasons this category is
edit-time-only, not a Recording feature:
- Most of them (volume/brightness/mic control) aren't triggered by
  pressing a key at all -- they're OS/API calls this app would be
  making on the user's behalf, not something to detect the user doing.
  (The old Power & Session category -- Lock, Sleep, Restart, Power
  Off -- had an even stronger version of this same problem, plus
  Restart/Power Off ending the very process that would be recording
  them; it was removed from this catalog entirely, see CATALOG's own
  comment, rather than kept as a still-edit-time-only feature.)
- The genuine keyboard-key ones still here (Skip/Previous Track)
  easily could be recorded live like any other key -- they're grouped
  here instead purely for a consistent, single place to find and reuse
  them, not because of a technical limitation. (Print Screen was
  removed from this catalog -- it added no value over the existing
  Screenshot action, which actually saves a file.)

# Why some catalog items you might expect aren't here

- **"Shutdown/Restart and Update"**: there is no public Windows API for
  this. The Start menu's "Update and shut down" button is implemented
  internally by explorer.exe talking to Windows Update directly, not
  through ExitWindowsEx, shutdown.exe, or anything else a third-party
  process can call. The only way to *genuinely* install updates
  programmatically is the Windows Update Agent COM API, which can take
  anywhere from minutes to over an hour and often needs its own
  follow-up reboot -- fundamentally different in character from every
  other action here (all near-instant), and a poor fit for "one step in
  a task". Left out entirely rather than shipped as something that
  either lies about what it does or silently blocks a task for an
  unpredictable, very long time.
- **Emoji picker**: dropped per explicit request -- Windows has a real
  shortcut (Win+.) but there's no standard Linux equivalent to build
  against at all (varies by desktop environment; many have none).
- **Screen recording start/stop**: deliberately not included yet --
  it's a genuinely different kind of feature (needs its own decisions
  about where output goes, what settings to use, one recording per task
  vs. per play-session) that deserves its own scoping pass rather than
  being bolted on here, and overlaps with the "record a scheduled
  meeting" idea discussed separately.

# Absolute values, not relative nudges, wherever the OS supports it

Volume and brightness are exposed as "set to X" (0-100), not "up"/
"down" -- a relative nudge's actual effect on replay depends on
whatever the level happened to already be, which makes it useless for
reliable automation. Where the OS genuinely has no absolute concept
(there's no "set track position N", tracks are just next/previous),
that's what's offered instead. Mute is two explicit actions (Mute /
Unmute) rather than one ambiguous "Toggle Mute" for the same reason.

# Platform coverage

Every action here is implemented for both Windows and Linux (the two
platforms with real, if different, low-level control surfaces for all
of these). macOS is not implemented in this version -- its equivalents
(CoreAudio for volume/mic, IOKit/DisplayServices for brightness) are a
distinct third implementation this project has no way to test against
real hardware for; calling any action on macOS returns a clear
"not implemented on this platform" result rather than silently doing
nothing or guessing.
"""

from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, List, Optional


@dataclass(frozen=True)
class SpecialAction:
    action_id: str
    label: str
    category: str
    description: str = ""               # shown in the catalog's expandable info row
    needs_value: bool = False           # True for volume_set / brightness_set
    value_label: str = ""               # e.g. "Volume %" -- shown next to the input when needs_value
    value_min: int = 0
    value_max: int = 100


# Display order matters here -- it's what the numbered picker in Edit
# Task shows -- but action_id (not position in this list) is what's
# ever saved to a task file. See SpecialActionEvent's docstring.
CATALOG: List[SpecialAction] = [
    # The entire "Power & Session" category (Lock Screen, Sleep, Restart,
    # Power Off) was removed on request -- every one of them is a
    # privileged, OS-level session-control call rather than something
    # equivalent to a simulated click/keypress, so none of them fit this
    # catalog's own "a step this app performs on your behalf" model as
    # well as just recording the real mouse/keyboard steps that trigger
    # the same outcome through the OS's own UI (Start menu, Win+L, the
    # power button, etc.) and replaying THAT like any other task.
    # -- Capture --
    SpecialAction("screenshot", "Screenshot", "Capture",
                  "Saves a PNG screenshot to Pictures/memory_asst Screenshots. Choose "
                  "the full screen or a specific region when inserting this action."),
    SpecialAction("screen_recording_start", "Start Screen Recording", "Capture",
                  "Starts a screen recording (with your chosen framerate/quality/"
                  "audio) that keeps running until a matching Stop Screen Recording "
                  "step. A task with a Start must also have a matching Stop, or "
                  "saving will be blocked."),
    SpecialAction("screen_recording_stop", "Stop Screen Recording", "Capture",
                  "Stops the screen recording started by an earlier Start Screen "
                  "Recording step and saves it. Can't be used without one -- saving "
                  "will be blocked otherwise."),
    # "Audio" (volume_set, mute, unmute, mic_mute, mic_unmute, skip_track,
    # prev_track) and "Display" (brightness_set) were both removed from
    # this catalog entirely on request, for two related but distinct
    # reasons, and every entry in both categories fits at least one of
    # them:
    #
    # - Real platform failure rate. brightness_set only ever works on a
    #   laptop's own built-in panel via WMI on Windows (external
    #   monitors -- most desktop setups -- generally aren't
    #   software-controllable this way at all, and the catalog's own
    #   now-removed description already said so), needs an unbundled
    #   `brightnessctl` on Linux, and was never implemented on macOS at
    #   all. volume_set/mute/unmute/mic_mute/mic_unmute needed the
    #   optional `pycaw`+`comtypes` extra on Windows or `pactl`
    #   (PulseAudio/PipeWire) on Linux, and also had no macOS
    #   implementation at all -- a real, not edge-case, gap.
    # - Non-deterministic outcome at playback time. skip_track/
    #   prev_track's own now-removed description already said the real
    #   problem outright: they affect "whichever app is currently
    #   handling media keys" -- not necessarily the same app that had
    #   media focus when the step was recorded, so the SAME step can
    #   silently do something different (or nothing) on replay. This is
    #   the exact same structural issue the entire Power & Session
    #   category (see this block's own comment above) was removed for:
    #   not reliably reproducing what was actually recorded.
    #
    # Every one of these also has a real, always-available UI
    # equivalent (a volume/brightness slider or OSD, an in-app mute/
    # skip button) that records more reliably as an ordinary click than
    # any of these ever did as a special action -- so removing them
    # loses no real capability, just an unreliable shortcut to
    # something already recordable directly. Removed from CATALOG only
    # (so none can be newly inserted); every implementation and
    # _DISPATCH entry below is left completely UNCHANGED, and
    # describe_special_action's own now-removed-action handling (see
    # that function) keeps giving each of them their real, specific
    # description -- an already-saved task using any of these keeps
    # working and reading exactly as it always did.
    # "Timing" -- wait_delay, the only entry this category ever had --
    # was removed from this catalog on request, alongside every other
    # unit standardized to milliseconds (see events.py's own WaitEvent
    # docstring for the full "why": this whole app's delay-related
    # features -- ImageRecognitionEvent/OcrTextEvent's own
    # delay_before_ms/delay_after_ms, and now a standalone wait/pause
    # anywhere in a task -- are all ms-precision now, and wait_delay's
    # own WHOLE-SECONDS-ONLY precision (see this module's now-removed
    # _wait_delay docstring for why that was a real limitation, not
    # just an inconsistency) couldn't be silently reinterpreted as
    # milliseconds without corrupting the timing of every already-
    # saved task that uses it (a real 5-SECOND wait silently becoming
    # a 5-MILLISECOND one). Removed from here (so it can't be newly
    # inserted) rather than reinterpreted in place -- an already-saved
    # wait_delay step keeps meaning exactly what it always did (see
    # this module's own _DISPATCH, still wired to the unchanged
    # _wait_delay below); WaitEvent (see events.py) is the new,
    # ms-precision, insertable-anywhere standard going forward.
]
CATALOG_BY_ID = {a.action_id: a for a in CATALOG}

# End-of-task-only actions: playing anything queued *after* one of
# these is pointless (Restart/Power Off/Sleep end or suspend the very
# process that would run the rest of the task/queue), so the editor
# warns -- not blocks, per this feature's own design decision -- if one
# of these isn't the last step. Currently empty: Restart/Power Off/Sleep
# (the only actions ever in this set) were removed from CATALOG on
# request -- a task that genuinely needs to end that way can still do it
# via the real mouse/keyboard steps that trigger it through the OS's own
# UI. Left in place, rather than torn out, so any future session-ending
# action (should one ever be added back) has a ready-made place to
# register itself and the warning UI (app.js's own
# #session-ending-warning / session-ending-badge) doesn't need to be
# rebuilt from scratch.
SESSION_ENDING_ACTIONS = set()


def catalog_for_frontend() -> List[dict]:
    entries = [
        {
            "actionId": a.action_id, "label": a.label, "category": a.category,
            "description": a.description,
            "needsValue": a.needs_value, "valueLabel": a.value_label,
            "valueMin": a.value_min, "valueMax": a.value_max,
            "sessionEnding": a.action_id in SESSION_ENDING_ACTIONS,
        }
        for a in CATALOG
    ]
    # Mouse Events / Keyboard Events aren't real CATALOG entries --
    # unlike everything above, picking one doesn't insert a single
    # SpecialActionEvent at all; it records a real mouse/keyboard
    # action (see webui_app.py's begin_special_action_recording and
    # friends) and inserts the actual events that produces. Sent
    # through this same list purely so Edit Task's picker can show
    # them in the same catalog UI, in their own category -- app.js's
    # own click handler recognizes these two action_ids by name and
    # routes them to that confirm-dialog flow instead of the ordinary
    # single-action insert every other catalog entry goes through.
    entries.extend([
        {
            "actionId": "record_mouse_events", "label": "Mouse Events (record)",
            "category": "Record an Action",
            "description": ("Records a real mouse action -- clicks, drags, scrolls -- "
                             "using a hotkey to start and stop, and inserts whatever "
                             "was captured as step(s) right here."),
            "needsValue": False, "valueLabel": "", "valueMin": 0, "valueMax": 0,
            "sessionEnding": False,
        },
        {
            "actionId": "record_keyboard_events", "label": "Keyboard Events (record)",
            "category": "Record an Action",
            "description": ("Records real keyboard input using a hotkey to start and "
                             "stop, and inserts whatever was captured as step(s) right "
                             "here."),
            "needsValue": False, "valueLabel": "", "valueMin": 0, "valueMax": 0,
            "sessionEnding": False,
        },
    ])
    return entries


# Removed-from-CATALOG action labels -- see CATALOG's own comment for
# the full "why removed" reasoning for each. Kept here, independent of
# CATALOG_BY_ID, purely so describe_special_action below can still give
# an already-saved task using one of these its own real, specific
# description instead of the generic "Ran special action '...'."
# fallback -- these actions themselves (see _DISPATCH) are otherwise
# completely unchanged and still run exactly as they always did.
_REMOVED_ACTION_LABELS = {
    "volume_set": "Set Volume",
    "mute": "Mute",
    "unmute": "Unmute",
    "mic_mute": "Mute Microphone",
    "mic_unmute": "Unmute Microphone",
    "skip_track": "Skip Track",
    "prev_track": "Previous Track",
    "brightness_set": "Set Brightness",
}


def describe_special_action(action_id: str, value: Optional[int], params: Optional[dict] = None) -> str:
    """Human-readable text for the steps list / Describe section --
    mirrors how every other event type gets a plain-English description
    (see describe.py)."""
    if action_id == "wait_delay" and value is not None:
        # Special-cased BEFORE the catalog lookup below -- wait_delay
        # was removed from CATALOG entirely (see that block's own
        # comment), so CATALOG_BY_ID.get would otherwise fall through
        # to the generic "Ran special action..." text for every
        # already-saved task that still has one, losing this
        # perfectly good, specific description for no reason -- the
        # action itself still runs exactly as it always did (see
        # _wait_delay's own docstring), so its own description
        # shouldn't degrade just because it can't be newly inserted
        # anymore.
        return f"Wait {value} second{'s' if value != 1 else ''}."
    if action_id in _REMOVED_ACTION_LABELS:
        # Same "special-cased BEFORE the catalog lookup" reasoning as
        # wait_delay just above, for the whole former Audio/Display
        # category (see CATALOG's own comment for the full "why
        # removed") -- an already-saved task using one of these keeps
        # its own real, specific description, not the generic "Ran
        # special action '...'." fallback below.
        label = _REMOVED_ACTION_LABELS[action_id]
        if action_id in ("volume_set", "brightness_set") and value is not None:
            return f"{label} to {value}%."
        return f"{label}."
    action = CATALOG_BY_ID.get(action_id)
    if action is None:
        return f"Ran special action '{action_id}'."
    if action.action_id == "screenshot" and params and params.get("mode") == "region":
        return f"Screenshot of a {params.get('width')}x{params.get('height')} region."
    return f"{action.label}."


def validate_special_action_sequence(events: list) -> Optional[str]:
    """Checks that every screen_recording_start has exactly one matching
    screen_recording_stop later in the same event list, and vice versa
    -- called at save time (see save_edit_task), not at insert time,
    since the pairing can only be judged once the whole sequence is
    known (inserting a Start doesn't know yet whether a Stop will be
    added after it). Returns None if valid, or a human-readable error
    naming the problem and how to fix it if not."""
    active = False
    for evt in events:
        action_id = getattr(evt, "action_id", None)
        if action_id == "screen_recording_start":
            if active:
                return ("Two Start Screen Recording steps in a row with no Stop Screen "
                        "Recording between them -- add a Stop Screen Recording step "
                        "before the second Start, or remove one of the Starts.")
            active = True
        elif action_id == "screen_recording_stop":
            if not active:
                return ("A Stop Screen Recording step has no Start Screen Recording "
                        "before it -- add a Start Screen Recording step earlier in the "
                        "task, or remove this Stop.")
            active = False
    if active:
        return ("This task has a Start Screen Recording step with no matching Stop "
                "Screen Recording after it -- add a Stop Screen Recording step, or "
                "remove the Start.")
    return None


def _run_cmd(args: List[str], timeout: float = 15.0) -> "tuple[bool, Optional[str]]":
    try:
        proc = subprocess.run(args, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return False, f"'{args[0]}' isn't installed/on PATH."
    except Exception as e:
        return False, str(e)
    if proc.returncode != 0:
        stderr = (proc.stderr or b"").decode(errors="replace").strip()
        return False, stderr or f"'{args[0]}' exited with code {proc.returncode}."
    return True, None


def _first_success(attempts: List[Callable[[], "tuple[bool, Optional[str]]"]]) -> "tuple[bool, Optional[str]]":
    """Tries each attempt in order, returning the first success. If all
    fail, returns the *last* attempt's error -- an arbitrary but
    reasonable choice (the last mechanism tried is usually the most
    broadly-applicable fallback, so its error message tends to be the
    most generically useful one to show)."""
    last: "tuple[bool, Optional[str]]" = (False, "No mechanism available.")
    for attempt in attempts:
        try:
            ok, msg = attempt()
        except Exception as e:
            ok, msg = False, str(e)
        if ok:
            return ok, msg
        last = (ok, msg)
    return last


# Power & Session implementations (_lock_screen via loginctl/D-Bus/
# LockWorkStation, plus the earlier-removed _sleep/_restart/_power_off)
# were removed from this module on request, alongside their CATALOG
# entries above -- see that block's own comment.


# Sleep/Restart/Power Off implementations were removed from this module
# on request, alongside their CATALOG entries above -- see that block's
# own comment. (Previously: _sleep via SetSuspendState/systemctl suspend,
# _restart via shutdown /r/systemctl reboot, _power_off via
# shutdown /s/systemctl poweroff.)


# -- Capture --------------------------------------------------------------

def _screenshot(params: Optional[dict]) -> "tuple[bool, Optional[str]]":
    """Saves a timestamped PNG to the user's Pictures folder (created
    if missing) -- Recorded Tasks/Saved Queues are for task data, a
    screenshot is user content, so it doesn't belong in either.

    params, when the action was configured for a specific region
    (chosen by dragging a selection at insert time in Edit Task, not
    at playback time -- the region is fixed once saved): {"mode":
    "region", "x": int, "y": int, "width": int, "height": int}.
    Absent or {"mode": "full"} captures the whole screen, same as
    before this parameter existed."""
    from datetime import datetime
    from pathlib import Path
    out_dir = Path.home() / "Pictures" / "memory_asst Screenshots"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return False, f"Could not create screenshot folder: {e}"
    out_path = out_dir / f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"

    region = None
    if params and params.get("mode") == "region":
        try:
            region = (int(params["x"]), int(params["y"]),
                      int(params["width"]), int(params["height"]))
        except (KeyError, TypeError, ValueError):
            return False, "Screenshot region parameters were invalid."

    if sys.platform == "win32":
        try:
            from PIL import ImageGrab
            if region is not None:
                x, y, w, h = region
                img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
            else:
                img = ImageGrab.grab()
            img.save(out_path)
            return True, None
        except Exception as e:
            return False, f"Screenshot failed: {e}"
    elif sys.platform.startswith("linux"):
        if region is not None:
            x, y, w, h = region
            # No single tool is guaranteed present -- scrot's explicit
            # geometry flag first, ImageMagick's crop as a fallback.
            return _first_success([
                lambda: _run_cmd(["scrot", "-a", f"{x},{y},{w},{h}", str(out_path)]),
                lambda: _run_cmd(["import", "-window", "root",
                                   "-crop", f"{w}x{h}+{x}+{y}", "+repage", str(out_path)]),
            ])
        # No single tool is guaranteed present across desktop
        # environments -- tried in rough order of how common each is.
        return _first_success([
            lambda: _run_cmd(["gnome-screenshot", "-f", str(out_path)]),
            lambda: _run_cmd(["spectacle", "-b", "-n", "-o", str(out_path)]),
            lambda: _run_cmd(["scrot", str(out_path)]),
            lambda: _run_cmd(["import", "-window", "root", str(out_path)]),
        ])
    return False, "Screenshot isn't implemented on this platform."


# -- Audio ------------------------------------------------------------------

def _windows_speaker_volume():
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    speakers = AudioUtilities.GetSpeakers()
    interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def _windows_mic_volume():
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    mic = AudioUtilities.GetMicrophone()
    interface = mic.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def _volume_set(value: Optional[int]) -> "tuple[bool, Optional[str]]":
    pct = max(0, min(100, int(value if value is not None else 50)))
    if sys.platform == "win32":
        try:
            vol = _windows_speaker_volume()
            vol.SetMasterVolumeLevelScalar(pct / 100.0, None)
            return True, None
        except Exception as e:
            return False, f"Set Volume failed ({e}) -- is pycaw installed? " \
                          "pip install \".[windows]\""
    elif sys.platform.startswith("linux"):
        return _run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"])
    return False, "Set Volume isn't implemented on this platform."


def _set_mute(mute: bool, mic: bool) -> "tuple[bool, Optional[str]]":
    if sys.platform == "win32":
        try:
            vol = _windows_mic_volume() if mic else _windows_speaker_volume()
            vol.SetMute(1 if mute else 0, None)
            return True, None
        except Exception as e:
            what = "Mute Microphone" if mic else "Mute"
            return False, f"{what} failed ({e}) -- is pycaw installed? pip install \".[windows]\""
    elif sys.platform.startswith("linux"):
        target = "@DEFAULT_SOURCE@" if mic else "@DEFAULT_SINK@"
        which = "set-source-mute" if mic else "set-sink-mute"
        return _run_cmd(["pactl", which, target, "1" if mute else "0"])
    return False, "Mute isn't implemented on this platform."


def _skip_track() -> "tuple[bool, Optional[str]]":
    try:
        from pynput.keyboard import Controller, Key
        Controller().tap(Key.media_next)
        return True, None
    except Exception as e:
        return False, str(e)


def _prev_track() -> "tuple[bool, Optional[str]]":
    try:
        from pynput.keyboard import Controller, Key
        Controller().tap(Key.media_previous)
        return True, None
    except Exception as e:
        return False, str(e)


# -- Display ----------------------------------------------------------------

def _wait_delay(value: Optional[int]) -> "tuple[bool, Optional[str]]":
    """DEPRECATED as of the WaitEvent feature -- removed from CATALOG
    above (see that block's own comment for the full "why"), so this
    can no longer be newly inserted, but left completely UNCHANGED
    here so an already-saved task's own wait_delay step keeps behaving
    exactly as it always did: `value` is still whole SECONDS, not
    milliseconds -- reinterpreting it here would silently corrupt
    every already-saved use of this action. WaitEvent (events.py) is
    the new, ms-precision, insertable-anywhere replacement.
    """
    seconds = max(0, int(value if value is not None else 0))
    time.sleep(seconds)
    return True, None


def _brightness_set(value: Optional[int]) -> "tuple[bool, Optional[str]]":
    pct = max(0, min(100, int(value if value is not None else 50)))
    if sys.platform == "win32":
        try:
            import wmi
            c = wmi.WMI(namespace="wmi")
            methods = c.WmiMonitorBrightnessMethods()
            if not methods:
                return False, "No WMI-controllable display found (external monitors " \
                               "usually aren't -- this generally only works on a laptop panel)."
            methods[0].WmiSetBrightness(pct, 0)
            return True, None
        except Exception as e:
            return False, f"Set Brightness failed ({e}) -- is wmi installed? " \
                          "pip install \".[windows]\""
    elif sys.platform.startswith("linux"):
        return _run_cmd(["brightnessctl", "set", f"{pct}%"])
    return False, "Set Brightness isn't implemented on this platform."


_DISPATCH: dict = {
    "screenshot": lambda value, params: _screenshot(params),
    "volume_set": lambda value, params: _volume_set(value),
    "mute": lambda value, params: _set_mute(True, mic=False),
    "unmute": lambda value, params: _set_mute(False, mic=False),
    "mic_mute": lambda value, params: _set_mute(True, mic=True),
    "mic_unmute": lambda value, params: _set_mute(False, mic=True),
    "skip_track": lambda value, params: _skip_track(),
    "prev_track": lambda value, params: _prev_track(),
    "brightness_set": lambda value, params: _brightness_set(value),
    "wait_delay": lambda value, params: _wait_delay(value),
    # Deliberately NOT dispatched here -- these two need a ScreenRecorder
    # instance that persists *across* events during one play() call
    # (started on Start, stopped on the later Stop), which this
    # stateless per-call dispatch has no way to hold onto. player.py
    # special-cases these two action_ids directly, before ever reaching
    # run_special_action. This stub exists only so calling either
    # outside that context (e.g. a test, or a future direct caller)
    # fails with a clear explanation instead of a confusing
    # "Unknown special action".
    "screen_recording_start": lambda value, params: (
        False, "screen_recording_start must be run by the player (it needs "
               "session state) -- this direct call path doesn't support it."),
    "screen_recording_stop": lambda value, params: (
        False, "screen_recording_stop must be run by the player (it needs "
               "session state) -- this direct call path doesn't support it."),
}


def run_special_action(action_id: str, value: Optional[int] = None,
                        params: Optional[dict] = None) -> "tuple[bool, Optional[str]]":
    """Runs the given catalog action. Returns (ok, error_message) --
    error_message is None on success, a human-readable string on
    failure (never raises for an expected/anticipated failure mode --
    missing OS tool, unsupported platform, no controllable device --
    since a single special action failing shouldn't be indistinguishable
    from a genuine bug when it shows up in the Logs section)."""
    handler = _DISPATCH.get(action_id)
    if handler is None:
        return False, f"Unknown special action '{action_id}'."
    return handler(value, params)
