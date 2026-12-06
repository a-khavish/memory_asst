"""
Player: replays a recorded event list.

Replay strategy per event:
  1. If the event has semantic context (element_name/role/automation_id),
     try to re-locate that element live via the same accessibility layer
     used during recording, and act on its current position.
  2. If semantic lookup fails (element renamed, removed, or context was
     never captured), fall back to the original raw (x, y) coordinates.

This is the direct fix for the fragility problem in coordinate-only
macro tools: a window that moved or resized between recording and
replay doesn't break the macro, because the target is re-found by name
rather than replayed blindly at a stale pixel location.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Union, Callable, Tuple, Dict

from .events import ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent, ElementContext
from .events import SpecialActionEvent, WaitEvent, CaptureTextEvent, WindowState, ImageRecognitionEvent, OcrTextEvent
from .events import IfEvent, ElseIfEvent, ElseEvent, EndIfEvent
from .events import LoopStartEvent, LoopEndEvent
from . import events as _events
from .platform_setup import ensure_dpi_awareness
from .special_actions import run_special_action as _run_special_action
from . import win32_input as _win32_input
from . import ocr as _ocr
from . import match_history as _match_history
from . import linux_input as _linux_input
from .screen_recorder import (
    ScreenRecorder as _ScreenRecorder,
    DEFAULT_FRAMERATE as _SR_DEFAULT_FRAMERATE,
    DEFAULT_QUALITY_INDEX as _SR_DEFAULT_QUALITY_INDEX,
    crf_for_quality_index as _sr_crf_for_quality_index,
)
from .paths import ensure_effective_play_recordings_dir as _ensure_play_recordings_dir

AnyEvent = Union[ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent,
                  SpecialActionEvent, ImageRecognitionEvent]

# Same pattern describe.py flags as low-confidence: a key pynput couldn't
# map to a name, e.g. "<255>". These are usually vendor/device codes
# (notably emitted in bursts by some touchpad drivers during gestures),
# not real keystrokes, and there's no reliable OS-level way to "press"
# one back -- so playback skips them rather than raising once per event.
_VENDOR_KEYCODE_RE = re.compile(r"^<(vk_)?\d+>$")

# How finely a wait (the gap before an event, or the pacing between
# samples inside a drag/move/typed-text run) is chopped up so a Stop
# request is noticed quickly instead of only between whole events. A
# recording can easily contain a multi-second gap before the next
# event, or a drag/typed-text run lasting several seconds made up of
# many small internal sleeps -- previously stop_event was only checked
# once per *event*, so Stop could appear to hang for as long as the
# single longest event/gap still in flight. 50ms keeps Stop feeling
# instant without meaningfully increasing CPU usage.
_STOP_POLL_SECONDS = 0.05

# How long to wait after a window-state restoration step (see
# _restore_and_check_window below) actually changed something (a
# window becoming foreground, moving, resizing) before continuing with
# whatever replay step comes next -- giving the target a moment to
# actually finish processing that change (window activation, repaint,
# and internal focus/hover-state recalculation aren't instantaneous).
# Only applied when a real change just happened, not on every step --
# and only matters where any of this project's focus/window-state
# helpers (win32_input/linux_input) actually apply, a no-op everywhere
# else.
_WINDOW_ACTIVATION_SETTLE_SECONDS = 0.15


def _interruptible_sleep(seconds: float, stop_event) -> bool:
    """Sleep for `seconds`, but wake up early and return True the
    moment stop_event is set. Returns False if the full duration
    elapsed without a stop request. A no-op stop_event (None) just
    sleeps normally."""
    if seconds <= 0:
        return stop_event is not None and stop_event.is_set()
    if stop_event is None:
        time.sleep(seconds)
        return False
    end = time.monotonic() + seconds
    while True:
        if stop_event.is_set():
            return True
        remaining = end - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(_STOP_POLL_SECONDS, remaining))


# How far apart (pixels, position/size; a plain state-name inequality
# always counts regardless of distance) two WindowStates have to be
# before _restore_and_check_window treats it as real drift worth
# reporting, rather than window-manager decoration noise. Confirmed
# directly against a real window manager (Openbox) during development:
# asking for a window at (200, 150) and reading it back afterward
# consistently landed a pixel or two off (window-frame/border
# accounting, not an actual restoration failure) -- a tolerance below
# this would report false drift on every single window, defeating the
# entire point of only surfacing REAL mismatches.
_WINDOW_STATE_TOLERANCE_PX = 8


def _window_state_differs(expected: "WindowState", actual: Optional["WindowState"]) -> bool:
    """True if `actual` doesn't match `expected` closely enough to
    call it "the same" -- the comparison _restore_and_check_window
    uses to decide whether on_window_drift fires. actual=None (the
    window couldn't be found at all -- see get_window_state_at's own
    contract) always counts as differing, the most severe case (the
    app may not even be open). A plain state-name mismatch (normal
    vs. maximized vs. minimized) always counts regardless of
    position/size, since those aren't really comparable once the
    state itself doesn't match (a maximized window's "position" is
    whatever the OS chose, not meaningful to compare in pixels).
    Position/size are compared with _WINDOW_STATE_TOLERANCE_PX of
    slack each, and only when both are "normal" (comparing exact
    pixels for a maximized/minimized window isn't meaningful either).
    monitor_signature, when both sides have one, must match exactly --
    a window ending up on a different monitor than it was recorded on
    is real drift even if its on-screen position happens to look
    similar by coincidence."""
    if actual is None:
        return True
    if expected.window_state != actual.window_state:
        return True
    if expected.window_state == "normal":
        if (abs(expected.x - actual.x) > _WINDOW_STATE_TOLERANCE_PX
                or abs(expected.y - actual.y) > _WINDOW_STATE_TOLERANCE_PX
                or abs(expected.width - actual.width) > _WINDOW_STATE_TOLERANCE_PX
                or abs(expected.height - actual.height) > _WINDOW_STATE_TOLERANCE_PX):
            return True
    if expected.monitor_signature is not None and actual.monitor_signature is not None:
        if expected.monitor_signature != actual.monitor_signature:
            return True
    return False


def _point_inside_window_state(state: "WindowState") -> Optional[Tuple[int, int]]:
    """A screen point safely inside `state`'s own recorded bounds --
    used by _restore_and_check_window to re-locate a window it just
    asked to move/resize, since the point that found it BEFORE the
    move very possibly doesn't anymore (see that method's own
    docstring for the real bug this fixes). Deliberately offset a
    little from the exact top-left corner (not (state.x, state.y)
    itself), since that exact corner can sit right on a resize handle
    or window-manager decoration in some themes rather than the
    window's real client area. Returns None for a "minimized" state
    (nothing is visibly on-screen to locate a point inside of) or a
    degenerate (zero-or-negative) size -- callers should fall back to
    whatever point they already had in that case."""
    if state.window_state == "minimized" or state.width <= 0 or state.height <= 0:
        return None
    offset_x = min(20, max(1, state.width // 4))
    offset_y = min(20, max(1, state.height // 4))
    return state.x + offset_x, state.y + offset_y


def _get_window_state_multiplatform(x: int, y: int):
    """Tries each platform's own get_window_state_at -- each one is
    already a safe no-op (returns None) on any platform it doesn't
    apply to, so trying both in sequence and taking whichever one
    actually answers is simpler than a separate sys.platform check
    here duplicating what those functions already do internally."""
    result = _win32_input.get_window_state_at(x, y)
    if result is not None:
        return result
    return _linux_input.get_window_state_at(x, y)


def _set_window_state_multiplatform(x: int, y: int, state: "WindowState"):
    """Restore-side counterpart to _get_window_state_multiplatform
    above -- same dispatch reasoning."""
    result = _win32_input.set_window_state(x, y, state)
    if result is not None:
        return result
    return _linux_input.set_window_state(x, y, state)


def _move_mouse(mouse, x: int, y: int) -> None:
    """Sets the cursor position for replay. On Windows, routes through
    win32_input.set_mouse_position (SendInput-based) instead of
    pynput's own mouse.position setter (SetCursorPos-based) -- see
    win32_input.py's own module docstring for the full story, but in
    short: pynput's Windows button press/release already go through
    SendInput (a real, HID-level synthetic event modern apps
    recognize), while its own cursor-movement setter uses the older
    SetCursorPos, which a number of modern apps (the redesigned
    Windows 11 Paint and others built on newer input pipelines) don't
    reliably track drags or autoscroll-gesture position through. Every
    mouse position change during replay -- clicks, drags, scroll
    gestures, idle movement -- goes through this one function specifically so
    that fix applies everywhere uniformly, not just the one place it
    was first noticed. Falls back to pynput's own setter (a plain
    no-op on every non-Windows platform, and the same safety net if
    the Windows path ever fails to determine the virtual screen size
    or the injection call itself fails for any reason)."""
    if _win32_input.set_mouse_position(x, y):
        return
    mouse.position = (x, y)


@dataclass
class ReplayResult:
    total_events: int
    matched_by_element: int
    matched_by_coordinates: int
    failed: int
    errors: List[str]
    position_mismatches: int = 0
    skipped_unplayable: int = 0
    # ImageRecognitionEvent-specific counters (see that class in
    # events.py) -- deliberately separate from matched_by_element/
    # matched_by_coordinates above, which are about semantic
    # accessibility-layer re-location, a different mechanism entirely.
    # matched_by_image: the live-screen OpenCV search found the
    # template above its confidence threshold, so primary_actions ran
    # at the matched position. matched_by_image_fallback: it didn't (or
    # couldn't be attempted at all -- see task_dir's own docstring on
    # play()), so fallback_actions ran instead, at their raw recorded
    # absolute coordinates.
    matched_by_image: int = 0
    matched_by_image_fallback: int = 0
    # Per-event outcome for every ImageRecognitionEvent actually
    # played this run -- keyed by the event's own index within
    # task.events (the same index on_step(i, evt) already reports),
    # value "found" or "fallback" -- lets a caller (see webui_app.py's
    # own use of this after a real Play run) show, for each such step
    # specifically, which of its two action lists actually ran this
    # time, not just the aggregate matched_by_image/
    # matched_by_image_fallback counts above. Deliberately keyed by
    # event index rather than step index (a describe.py/task._steps
    # concept this module has no reason to know about) -- translating
    # to whatever indexing a caller's own UI uses is that caller's job.
    image_recognition_outcomes: Dict[int, str] = field(default_factory=dict)
    # Same shape and same reasoning as the four ImageRecognitionEvent
    # fields just above, for OcrTextEvent (see that class in events.py)
    # instead -- matched_by_ocr_text: the live-screen OCR search found
    # the recorded target text above its confidence threshold.
    # matched_by_ocr_text_fallback: it didn't (or tesseract itself
    # isn't installed -- see ocr.py's find_tesseract). Neither counter
    # increments for an is_wait_only step (see that property's own
    # docstring) that timed out without finding the text -- there's no
    # "fallback action" to have run in that case, only a wait that
    # simply ended.
    matched_by_ocr_text: int = 0
    matched_by_ocr_text_fallback: int = 0
    ocr_text_outcomes: Dict[int, str] = field(default_factory=dict)
    # Set when an ImageRecognitionEvent/OcrTextEvent step's own
    # on_found/on_not_found choice (see events.py's OUTCOME_CHOICES)
    # was "stop_fail" or "stop_success" and that outcome actually
    # occurred -- the whole run ends AT that step, deliberately, not
    # from an error or the person cancelling. stopped_early_success
    # distinguishes which of the two -- only meaningful when
    # stopped_early is True. stop_message is a ready-to-display
    # sentence explaining why (which step, found or not found, which
    # choice was configured), for whatever surfaces a play run's own
    # outcome to a person (see webui_app.py's own use of this).
    stopped_early: bool = False
    stopped_early_success: bool = False
    stop_message: str = ""
    # Keys/buttons that were still "pressed" (no matching release) when
    # playback ended -- and were force-released as a safety net rather
    # than left stuck. Non-empty means something in the recording itself
    # was missing a release (e.g. an older recording saved before a fix
    # to the recording side), not a playback bug -- but it's surfaced
    # here so it's visible instead of silently leaving a key stuck down.
    force_released: List[str] = field(default_factory=list)
    # The FINAL state of this run's own variables dict -- everything
    # captured via CaptureTextEvent during playback, PLUS whatever was
    # seeded in up front via play()'s own initial_variables (see that
    # parameter's own docstring) -- e.g. a value passed in from the
    # command line. Lets a caller (see cli.py's own --var/--output-json
    # flags) get a value BACK out of a task run, not just feed one in
    # -- a captured price, a status read off screen, anything a task's
    # own CaptureTextEvent steps produced along the way. A key that was
    # seeded in but never referenced/changed during playback simply
    # keeps its original seeded value, unchanged -- there's no
    # distinction here between "seeded" and "captured" once playback
    # finishes; they're just entries in the same dict, exactly as they
    # were used during the run itself (see player.py's own
    # _substitute_variables/_evaluate_condition, which never
    # distinguish the two either).
    variables: Dict[str, str] = field(default_factory=dict)
    # The LIST-typed counterpart to variables above -- see
    # Player.play()'s own initial_list_variables docstring for the
    # full feature. Nothing in this app currently builds/appends to a
    # list live during playback, so this is always exactly whatever
    # was seeded in via initial_list_variables -- included here purely
    # for symmetry with variables above (and so a future feature that
    # DOES build a list live during playback has somewhere to report
    # it, without needing a new field added then).
    list_variables: Dict[str, List[str]] = field(default_factory=dict)


class PlaybackError(Exception):
    pass


# Multi-scale search factors for Screen IR template matching -- same
# ballpark tolerance as vision_macro_prototype's own DEFAULT_SCALES
# (the standalone proof-of-concept this feature grew out of), widened
# slightly since a real recording/playback pair is more likely to
# genuinely differ in DPI/display-scale than the prototype's own local
# dev-machine testing needed to cover.
_IR_MATCH_SCALES = [1.0, 0.95, 1.05, 0.9, 1.1, 0.85, 1.15]

# Opt-in EXTRA scales for a genuinely different display-scale setting
# between the recording and playback machines, not just minor
# rendering jitter within the same one -- see
# ImageRecognitionEvent.try_wide_dpi_range's own docstring for the
# full "why this is a separate, off-by-default list rather than
# folding these into _IR_MATCH_SCALES above" reasoning (in short:
# cost). Each value is the ratio between two of the handful of display
# scale percentages Windows/macOS/Linux desktops commonly actually
# ship (100/125/150/175/200%) -- e.g. 0.8 is exactly 100/125 (a
# template recorded at 125% scale, now being searched for on a 100%
# screen), 1.25 is its own reciprocal (the reverse direction), and so
# on for every OTHER-vs-100% and OTHER-vs-OTHER pairing worth covering
# without the list growing unbounded. Deliberately excludes anything
# _IR_MATCH_SCALES above already covers (roughly +/-15%), so combining
# the two lists never wastes a match attempt on a near-duplicate scale
# factor.
_IR_MATCH_SCALES_WIDE_DPI = [
    0.8, 1.25,    # 100% <-> 125%
    0.667, 1.5,   # 100% <-> 150%
    0.571, 1.75,  # 100% <-> 175%
    0.5, 2.0,     # 100% <-> 200%
    0.833, 1.2,   # 125% <-> 150%
    0.75, 1.333,  # 150% <-> 200%
]


def _effective_ir_match_scales(try_wide_dpi_range: bool) -> list:
    """The actual scale list a search should try -- see
    _IR_MATCH_SCALES_WIDE_DPI's own docstring for what the extra
    scales represent and why they're opt-in. Kept as its own tiny
    function (not just inlined at each of the several call sites that
    need it) so there's exactly one place that decides what "wide DPI
    range" actually means, and so a genuinely different combination
    strategy later (weighting, de-duplication, whatever) only needs to
    change here."""
    return _IR_MATCH_SCALES + _IR_MATCH_SCALES_WIDE_DPI if try_wide_dpi_range else _IR_MATCH_SCALES


# Opt-in EXTRA rotation angles (in degrees) to try alongside the normal
# 0-degree search -- see ImageRecognitionEvent.try_rotation_tolerance's
# own docstring for the full "why off by default" reasoning (same
# shape as try_wide_dpi_range's own: cost, and a slightly higher
# chance of a coincidental false match). Deliberately a SMALL range
# (+/-6 degrees, not a full 360-degree sweep) -- the real-world cause
# this addresses is a genuinely tilted monitor, a slightly-off capture
# pipeline, or similar minor physical/rendering skew, not an element
# that's ever actually upside-down or sideways on screen; nothing in
# a normal desktop UI rotates that far, so searching for it would be
# pure wasted time. 0 is listed first, same "try the overwhelmingly
# common case first" reasoning as _IR_MATCH_SCALES's own 1.0.
_IR_MATCH_ROTATION_ANGLES_DEG = [0, -2, 2, -4, 4, -6, 6]


def _effective_ir_rotation_angles(try_rotation_tolerance: bool) -> list:
    """Same shape/purpose as _effective_ir_match_scales above, for
    rotation instead of scale -- see that function's own docstring."""
    return _IR_MATCH_ROTATION_ANGLES_DEG if try_rotation_tolerance else [0]


def _rotate_cv_image(img, angle_deg: int):
    """Rotates an OpenCV (numpy) image by angle_deg around its own
    center, expanding the output canvas so nothing is clipped at the
    corners (a naive same-size rotation would cut off the template's
    own corners the moment angle_deg != 0, which would silently make
    the template smaller/different rather than actually rotated).
    BORDER_REPLICATE fills the new corner regions by repeating each
    edge's own outermost pixels, rather than introducing a stark
    artificial solid color block a real screen would never actually
    contain there -- keeps those filled corners from dragging the
    match score down more than the rotation itself already might.
    angle_deg == 0 returns img unchanged (no-op, not a redundant
    identity rotation) -- this is also relied on by callers as the
    common/fast-path case, same as scale == 1.0 elsewhere."""
    if angle_deg == 0:
        return img
    import math
    h, w = img.shape[:2]
    rad = math.radians(angle_deg)
    new_w = int(abs(w * math.cos(rad)) + abs(h * math.sin(rad)))
    new_h = int(abs(w * math.sin(rad)) + abs(h * math.cos(rad)))
    new_w, new_h = max(1, new_w), max(1, new_h)
    import cv2
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle_deg, 1.0)
    matrix[0, 2] += (new_w - w) / 2
    matrix[1, 2] += (new_h - h) / 2
    return cv2.warpAffine(img, matrix, (new_w, new_h), borderMode=cv2.BORDER_REPLICATE)


def _capture_live_desktop():
    """(PIL.Image, offset_x, offset_y) for a fresh screenshot of the
    full virtual desktop right now, or None on failure. Deliberately
    reuses overlay.py's own per-platform capture helpers (see that
    module) rather than re-solving "how do I grab every monitor" a
    second time here -- this module already depends on overlay.py's
    sibling package for nothing else, so the import is local to this
    function, not a module-level one, to avoid pulling pywebview's own
    import chain into every playback that never touches Screen IR.

    Specifically calls overlay.py's own
    _capture_full_virtual_desktop_in_memory, not the file-writing
    _capture_full_virtual_desktop -- confirmed as a real, not just
    theoretical, performance problem to have used the file-based one
    here: this function is called on EVERY poll of a live Screen IR
    search (see _find_image_recognition_match's own loop), and going
    through a disk write-then-reread that nothing here actually needs
    (unlike the Screen IR window itself, this has no file:// URL to
    load) was adding real, compounding delay to every Screen IR step's
    own playback, especially a step whose element doesn't match
    confidently on the very first poll."""
    from . import overlay as _overlay
    return _overlay._capture_full_virtual_desktop_in_memory()


def _match_template_multiscale(screen_img, template_img, scales, early_exit_confidence=None,
                                grayscale: bool = False, rotation_angles=(0,)):
    """cv2.matchTemplate across `scales`, returning the best
    (top_left_x, top_left_y, width, height, score) found -- same
    approach (and largely the same code) as vision_macro_prototype's
    own matcher.py, which this feature is the "fold it into the real
    app" follow-through on (see that prototype's README, "Suggested
    next steps"). Returns None if cv2/numpy aren't importable or
    neither image could be read, rather than raising -- a missing
    optional dependency degrades this one step to its fallback_actions,
    not the whole playback run.

    early_exit_confidence: if given, stops trying further scales the
    moment one scores at or above this threshold -- confirmed as a
    real, worthwhile saving, not just a theoretical one: `scales`
    (see _IR_MATCH_SCALES, ordered 1.0 first for exactly this reason)
    tries the unscaled template FIRST, which is also the overwhelmingly
    common real match -- nothing about the display changed since this
    template was recorded -- so for that common case, this avoids
    running cv2.matchTemplate against the full screen 6 further,
    entirely redundant times on every single poll of a live search.
    Still searches every scale (to find the genuine best) whenever
    nothing clears the threshold, exactly like before this parameter
    existed -- that's precisely when knowing the true best actually
    matters, for the post-timeout best-effort fallback (see
    _find_image_recognition_match's own use of it).

    grayscale (False, the default -- matching this function's own
    original, only-ever-existed-before behavior exactly): converts
    BOTH images to single-channel grayscale before comparing, instead
    of full color -- see events.py's own ImageRecognitionEvent.grayscale
    docstring for the full feature and why it's opt-in, not a default.

    rotation_angles ((0,), the default -- a single no-op entry, again
    matching this function's own original behavior exactly): for each
    angle, the template is rotated FIRST, then every scale in `scales`
    is tried against that rotated version -- see
    _IR_MATCH_ROTATION_ANGLES_DEG's own docstring for what the extra
    angles represent and why they're opt-in via
    ImageRecognitionEvent.try_rotation_tolerance."""
    try:
        import cv2
        import numpy as np
    except Exception:
        return None

    def _to_cv(pil_img):
        arr = np.array(pil_img.convert("RGB"))
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if grayscale else bgr

    try:
        screen = _to_cv(screen_img)
        template = _to_cv(template_img)
    except Exception:
        return None

    best = None
    for angle in rotation_angles:
        rotated = _rotate_cv_image(template, angle)
        for scale in scales:
            if scale == 1.0:
                candidate = rotated
            else:
                w = max(1, int(rotated.shape[1] * scale))
                h = max(1, int(rotated.shape[0] * scale))
                try:
                    # INTER_AREA for shrinking, INTER_CUBIC for enlarging --
                    # OpenCV's own documented recommendation for each
                    # direction (INTER_LINEAR, the default this used to
                    # rely on unconditionally, moire/aliases noticeably
                    # worse specifically when shrinking a detailed
                    # template, which matters here: shrinking is exactly
                    # what happens whenever the live screen's DPI/display
                    # scale is LOWER than the one this template was
                    # recorded at). A safe, unconditional quality
                    # improvement -- doesn't change what's being searched
                    # for, just how faithfully each candidate size is
                    # actually rendered before comparing it -- so no new
                    # toggle needed for this part specifically.
                    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
                    candidate = cv2.resize(rotated, (w, h), interpolation=interp)
                except Exception:
                    continue
            if candidate.shape[0] > screen.shape[0] or candidate.shape[1] > screen.shape[1]:
                continue  # template bigger than the live screen at this scale -- skip
            try:
                result = cv2.matchTemplate(screen, candidate, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(result)
            except Exception:
                continue
            if best is None or max_val > best[4]:
                best = (max_loc[0], max_loc[1], candidate.shape[1], candidate.shape[0], max_val)
            if early_exit_confidence is not None and best[4] >= early_exit_confidence:
                break
        if early_exit_confidence is not None and best is not None and best[4] >= early_exit_confidence:
            break
    return best


def _match_template_multiscale_all(screen_img, template_img, scales, confidence, grayscale: bool = False,
                                    rotation_angles=(0,)):
    """Like _match_template_multiscale above, but finds EVERY distinct
    occurrence scoring at or above `confidence`, not just the single
    best -- see events.py's own match_mode docstring for the feature
    this supports (a specific numbered occurrence, or every
    occurrence, rather than always just "whichever one matches best").

    Returns a list of (top_left_x, top_left_y, width, height, score)
    tuples, ONE per distinct real match. A genuine match typically
    scores highly across a small CLUSTER of nearby pixels, not just
    one, and can independently clear the threshold at more than one of
    `scales` too -- both would otherwise show up as several separate
    "matches" for the same physical element. Collapsed via simple
    greedy non-maximum suppression: sorted by score descending, each
    candidate is kept only if its own center isn't already within
    roughly half a template dimension of an already-kept, higher-
    scoring one -- generous enough to merge sub-pixel/cross-scale
    duplicates of the same element, tight enough not to merge two
    genuinely different, nearby elements into one.

    Sorted in READING ORDER (top-to-bottom, then left-to-right within
    a row) before returning, not by score -- see match_mode's own
    docstring for why that's the more natural, predictable ordering
    for a person specifying "the 2nd occurrence" to mean, rather than
    "the 2nd-most-confident one", which would be liable to silently
    reorder itself between runs on a borderline case.

    Returns [] (not None) for every "nothing to report" case --
    cv2/numpy unavailable, neither image readable, or genuinely no
    candidate cleared the threshold -- so a caller never needs a
    separate None-check alongside an empty-list check.

    rotation_angles: same meaning as _match_template_multiscale's own
    identically-named parameter -- see that function's own docstring."""
    try:
        import cv2
        import numpy as np
    except Exception:
        return []

    def _to_cv(pil_img):
        arr = np.array(pil_img.convert("RGB"))
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if grayscale else bgr

    try:
        screen = _to_cv(screen_img)
        template = _to_cv(template_img)
    except Exception:
        return []

    candidates = []  # (x, y, w, h, score)
    for angle in rotation_angles:
        rotated = _rotate_cv_image(template, angle)
        for scale in scales:
            if scale == 1.0:
                candidate_template = rotated
            else:
                w = max(1, int(rotated.shape[1] * scale))
                h = max(1, int(rotated.shape[0] * scale))
                try:
                    # Same INTER_AREA (shrink) / INTER_CUBIC (enlarge)
                    # reasoning as _match_template_multiscale's own
                    # identical comment -- this sibling function had
                    # been left on the plain INTER_LINEAR default.
                    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
                    candidate_template = cv2.resize(rotated, (w, h), interpolation=interp)
                except Exception:
                    continue
            if candidate_template.shape[0] > screen.shape[0] or candidate_template.shape[1] > screen.shape[1]:
                continue
            try:
                result = cv2.matchTemplate(screen, candidate_template, cv2.TM_CCOEFF_NORMED)
            except Exception:
                continue
            th, tw = candidate_template.shape[0], candidate_template.shape[1]
            ys, xs = np.where(result >= confidence)
            for x, y in zip(xs, ys):
                candidates.append((int(x), int(y), tw, th, float(result[y, x])))

    if not candidates:
        return []

    candidates.sort(key=lambda c: c[4], reverse=True)
    kept = []
    for cand in candidates:
        cx, cy, cw, ch, cscore = cand
        cx_center, cy_center = cx + cw / 2, cy + ch / 2
        is_duplicate = False
        for kx, ky, kw, kh, kscore in kept:
            kx_center, ky_center = kx + kw / 2, ky + kh / 2
            min_dim = min(cw, ch, kw, kh)
            if abs(cx_center - kx_center) < min_dim * 0.5 and abs(cy_center - ky_center) < min_dim * 0.5:
                is_duplicate = True
                break
        if not is_duplicate:
            kept.append(cand)

    kept.sort(key=lambda c: (round(c[1] / max(1.0, c[3] * 0.5)), c[0]))
    return kept


# Minimum number of Lowe's-ratio-test "good" descriptor matches before
# even attempting a homography -- cv2.findHomography technically only
# needs 4 point correspondences, but that few is essentially noise for
# a real photo/screenshot; this app's own accuracy, not the
# mathematical minimum, is what this threshold is chosen for.
_ORB_MIN_GOOD_MATCHES = 12
# Lowe's ratio test threshold (standard, widely-used default) -- a
# candidate match is only "good" if the best descriptor match is at
# least this much closer than the SECOND-best, which is what actually
# discards ambiguous/repetitive-texture matches (a checkerboard has
# MANY equally-good candidate matches for any one of its cells, all of
# which should be rejected here, not just genuinely wrong ones).
_ORB_LOWE_RATIO = 0.75
# A homography's own quality gate, independent of how many good
# matches fed into it -- RANSAC will happily return AN answer even
# from mostly-garbage input, so the fraction of those good matches
# that turned out to be inliers (not the raw count) is what actually
# says whether the found transform is trustworthy.
_ORB_MIN_INLIER_RATIO = 0.35


# Canny edge detector thresholds -- auto-derived per image from its
# own median pixel intensity (a well-known, widely-used heuristic:
# low = 0.66 * median, high = 1.33 * median) rather than one fixed
# pair of numbers for every image. A pair of hardcoded thresholds
# tuned for one kind of screenshot (a bright, high-contrast app) can
# under- or over-detect edges badly on a very different one (a dark
# theme, a low-contrast muted palette) -- deriving them from the
# image's own brightness distribution keeps edge density roughly
# comparable across very different-looking screenshots, which matters
# here since this whole feature exists specifically FOR the
# very-different-looking-but-same-shape case (a theme/dark-mode swap).
def _auto_canny_thresholds(gray_img, sigma: float = 0.33):
    import numpy as np
    median = float(np.median(gray_img))
    low = int(max(0, (1.0 - sigma) * median))
    high = int(min(255, (1.0 + sigma) * median))
    return low, high


def _match_template_edges(screen_img, template_img, scales, early_exit_confidence=None,
                           rotation_angles=(0,)):
    """Like _match_template_multiscale, but matches Canny EDGE MAPS of
    both images instead of their raw pixel values -- a specifically
    better fit than even grayscale=True (see events.py's own
    ImageRecognitionEvent.grayscale docstring) for a theme/dark-mode
    swap or similar broad color-polarity change: grayscale still
    compares raw intensity values directly, so a light-on-dark element
    that's become dark-on-light (or any other broad brightness/color
    inversion) can score BADLY or even NEGATIVELY correlated with
    itself despite being visually the exact same shape in the exact
    same place -- confirmed directly while building this feature, not
    a theoretical concern: an inverted-color test case scored ~0.20 on
    plain grayscale NCC (and at the WRONG location) vs. ~0.86 on edges
    at the correct one. Edge detection instead looks for gradient
    BOUNDARIES -- where pixel values change sharply -- which stay in
    essentially the same spatial locations regardless of which side of
    that boundary happens to be lighter, so the same underlying shape
    still produces essentially the same edge map either way.

    Same (top_left_x, top_left_y, width, height, score) return shape,
    same scales/rotation_angles/early_exit_confidence semantics, as
    _match_template_multiscale's own identical parameters -- see that
    function's own docstring. `score` here is still cv2.TM_CCOEFF_NORMED,
    just computed on edge maps instead of raw pixels, so it's the same
    0.0-1.0 scale and directly comparable against the same `confidence`
    a step already has configured.

    Deliberately grayscale-only internally (edge detection operates on
    single-channel intensity gradients; there's no meaningful
    equivalent of this function's own "full color" mode the way
    _match_template_multiscale has one) -- this is not itself
    configurable per call, unlike that function's own grayscale
    parameter."""
    try:
        import cv2
        import numpy as np
    except Exception:
        return None

    def _to_edges(pil_img):
        arr = np.array(pil_img.convert("RGB"))
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        low, high = _auto_canny_thresholds(gray)
        return cv2.Canny(gray, low, high)

    try:
        screen = _to_edges(screen_img)
        template = _to_edges(template_img)
    except Exception:
        return None
    if not np.any(template):
        # No edges detected in the template at all -- matchTemplate's
        # own TM_CCOEFF_NORMED is ill-defined for a zero-variance
        # input (same degenerate case _textured_image_with_patch's own
        # test-fixture docstring documents for plain NCC) and reliably
        # reports a spurious, meaningless 1.0 "match" everywhere for
        # one -- confirmed directly while testing this function, not a
        # theoretical concern. A template with literally no detectable
        # edges (a blank/near-uniform region) has nothing for this
        # technique to match on regardless, so this is a correct
        # "nothing to find here" the same way _match_orb_features
        # returning None for a featureless template already is.
        return None

    best = None
    for angle in rotation_angles:
        rotated = _rotate_cv_image(template, angle)
        for scale in scales:
            if scale == 1.0:
                candidate = rotated
            else:
                w = max(1, int(rotated.shape[1] * scale))
                h = max(1, int(rotated.shape[0] * scale))
                try:
                    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
                    candidate = cv2.resize(rotated, (w, h), interpolation=interp)
                except Exception:
                    continue
            if candidate.shape[0] > screen.shape[0] or candidate.shape[1] > screen.shape[1]:
                continue
            try:
                result = cv2.matchTemplate(screen, candidate, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(result)
            except Exception:
                continue
            if best is None or max_val > best[4]:
                best = (max_loc[0], max_loc[1], candidate.shape[1], candidate.shape[0], max_val)
            if early_exit_confidence is not None and best[4] >= early_exit_confidence:
                break
        if early_exit_confidence is not None and best is not None and best[4] >= early_exit_confidence:
            break
    return best


def _match_orb_features(screen_img, template_img, grayscale: bool = False):
    """ORB (Oriented FAST + Rotated BRIEF) feature matching + RANSAC
    homography -- a fundamentally different technique from
    _match_template_multiscale's own pixel-by-pixel normalized cross-
    correlation, used here ONLY as a bounded-cost, opt-in FALLBACK
    (see _find_image_recognition_match's own use of this, gated by
    ImageRecognitionEvent.try_feature_matching_fallback) for when NCC
    template matching has already failed to confidently find a match
    across every scale/rotation it tried. Where NCC needs the target
    to look almost pixel-identical to the recorded template (give or
    take the scale/rotation tolerance this app already searches),
    feature matching instead finds and matches individual distinctive
    LOCAL points (corners, blobs, textured regions) between the two
    images independently of each other's overall brightness/exact
    pixel alignment -- meaningfully more robust to partial occlusion
    (a tooltip briefly covering part of a button), minor redraws
    (antialiasing/subpixel rendering differences NCC is more sensitive
    to), and combined scale+rotation+perspective skew all at once,
    which the scale-then-rotate search grid in _match_template_
    multiscale doesn't attempt to cover jointly. The trade-off: it
    needs the template to actually CONTAIN distinctive local features
    at all -- a plain solid-color icon or a single flat rectangle has
    nothing for ORB to latch onto, and will legitimately return None
    here regardless of whether it's genuinely on screen, which is
    exactly why this is a fallback alongside NCC, never a replacement
    for it.

    Returns (top_left_x, top_left_y, width, height, score) -- same
    shape as _match_template_multiscale's own return value, so callers
    can treat either result uniformly -- or None if ORB couldn't find
    enough distinctive features in either image, couldn't find enough
    good matches between them, or the resulting homography's own
    inlier ratio didn't clear _ORB_MIN_INLIER_RATIO. `score` here is
    the inlier ratio (0.0-1.0) -- a different underlying metric than
    NCC's own correlation coefficient, but the same 0.0-1.0 "higher is
    more confident" scale, so it's meaningful to compare directly
    against the same `confidence` threshold a step already has set for
    its normal NCC search.

    The reported (x, y, width, height) is the axis-aligned bounding
    box of the template's own four corners after being projected
    through the found homography -- a genuine perspective/rotation
    match can project to a non-rectangular quadrilateral on screen,
    which this app's own click-target model (a plain rectangle) has
    no way to represent, so the bounding box is the closest faithful
    approximation; for the moderate rotation/skew this feature is
    actually meant to help with (not an extreme, unrealistic
    perspective warp), that box still closely tracks the real element.
    """
    try:
        import cv2
        import numpy as np
    except Exception:
        return None

    def _to_gray(pil_img):
        arr = np.array(pil_img.convert("RGB"))
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    try:
        screen_gray = _to_gray(screen_img)
        template_gray = _to_gray(template_img)
    except Exception:
        return None

    try:
        orb = cv2.ORB_create(nfeatures=750)
        kp_t, des_t = orb.detectAndCompute(template_gray, None)
        kp_s, des_s = orb.detectAndCompute(screen_gray, None)
    except Exception:
        return None
    if des_t is None or des_s is None or len(kp_t) < 4 or len(kp_s) < 4:
        return None  # nothing distinctive enough in one or both images to match on

    try:
        bf = cv2.BFMatcher(cv2.NORM_HAMMING)
        knn_matches = bf.knnMatch(des_t, des_s, k=2)
    except Exception:
        return None

    good = [m for pair in knn_matches if len(pair) == 2
            for m, n in [pair] if m.distance < _ORB_LOWE_RATIO * n.distance]
    if len(good) < _ORB_MIN_GOOD_MATCHES:
        return None

    src_pts = np.float32([kp_t[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst_pts = np.float32([kp_s[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    try:
        homography, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, ransacReprojThreshold=5.0)
    except Exception:
        return None
    if homography is None or mask is None:
        return None

    inlier_count = int(mask.sum())
    inlier_ratio = inlier_count / len(good)
    if inlier_ratio < _ORB_MIN_INLIER_RATIO:
        return None

    th, tw = template_gray.shape[:2]
    corners = np.float32([[0, 0], [tw, 0], [tw, th], [0, th]]).reshape(-1, 1, 2)
    try:
        projected = cv2.perspectiveTransform(corners, homography).reshape(-1, 2)
    except Exception:
        return None

    xs = projected[:, 0]
    ys = projected[:, 1]
    x0, y0 = float(xs.min()), float(ys.min())
    x1, y1 = float(xs.max()), float(ys.max())
    width, height = x1 - x0, y1 - y0
    if width < 1 or height < 1:
        return None

    return (int(round(x0)), int(round(y0)), int(round(width)), int(round(height)), inlier_ratio)


# Downscale factor applied to BOTH the live screenshot and the
# template before _quick_prescreen_match's own single-scale
# cv2.matchTemplate call below -- a well-established way to make NCC
# matching much cheaper (matchTemplate's own cost scales with the
# product of both images' pixel counts, so halving each dimension
# here cuts that cost to roughly a quarter) at the price of losing
# some precision, which is exactly the trade this quick pass is meant
# to make: see _run_scroll_search's own docstring for why a per-tick
# check needs to be this cheap, and _SCROLL_SEARCH_QUICK_CHECK_
# CONFIDENCE_DELTA just below for how the lost precision is
# compensated for (a deliberately permissive bar, not a strict one).
_SCROLL_SEARCH_QUICK_CHECK_DOWNSCALE = 0.5

# How much LOWER than a step's own real `confidence` threshold the
# quick pass's own bar is set -- see _quick_prescreen_match's own
# docstring for the full "why": this pass runs a single-scale,
# downscaled, no-rotation, no-ORB match, which is both cheaper AND
# genuinely less precise than the real multiscale search
# _find_image_recognition_match performs, so holding it to the exact
# same bar as the real thing would reintroduce false negatives -- a
# target that's actually on screen this tick, but scores just under
# the real `confidence` on this cheaper approximation alone, would be
# silently skipped without ever getting the real, accurate pass's own
# chance to confirm it. 0.25 is a deliberately generous margin: a
# false POSITIVE here (quick pass says "maybe" when the real target
# isn't there) only costs one extra full match pass on that tick --
# cheap, self-correcting, no real harm done -- while a false NEGATIVE
# (quick pass says "no" when the target actually IS there) means this
# tick's own single, narrow window to catch it is gone for good. That
# asymmetry is exactly why this constant favors "err toward running
# the full pass too often" rather than "keep steady-state cost as low
# as theoretically possible."
_SCROLL_SEARCH_QUICK_CHECK_CONFIDENCE_DELTA = 0.25


def _quick_prescreen_match(screen_img, template_img, permissive_confidence: float,
                            grayscale: bool = False) -> bool:
    """The cheap "does this look roughly promising, yes/no" gate used
    by _run_scroll_search's own per-tick check (see that function's
    own docstring for the full two-tier "quick pass, then full pass
    only if promising" design this is one half of). Deliberately NOT
    the same code path as _match_template_multiscale: no
    _IR_MATCH_SCALES sweep (single scale only, at the template's own
    original recorded size) and both images are downscaled first by
    _SCROLL_SEARCH_QUICK_CHECK_DOWNSCALE before the one
    cv2.matchTemplate call this makes -- together, meaningfully
    cheaper than even ONE of the up to seven scaled passes the real
    matcher runs, which matters because this one is meant to run on
    EVERY scroll tick, not throttled the way the real check used to
    be (see the HISTORICAL NOTE just above _SCROLL_SEARCH_BACKTRACK_
    FRACTION for why that throttle existed and why this quick pass is
    what makes removing it safe).

    Returns True/False only -- never a score -- since this is a GATE,
    not a match result: a caller that gets True still has to run the
    real, accurate match to get an actual (x, y, w, h, score) it can
    trust, exactly as _run_scroll_search's own two-tier check does.
    Compares against `permissive_confidence` (deliberately LOWER than
    the step's own real `confidence` -- see
    _SCROLL_SEARCH_QUICK_CHECK_CONFIDENCE_DELTA's own docstring for
    why), not `confidence` itself.

    Fails OPEN (returns True) on any error -- a missing cv2/numpy, a
    corrupt image, a template bigger than the downscaled screen -- so
    a problem in this cheap pre-check can only ever cost an extra,
    otherwise-unnecessary full match pass on that one tick, never
    silently suppress a real check the way failing closed here
    could."""
    try:
        import cv2
        import numpy as np
    except Exception:
        return True

    def _to_cv_small(pil_img):
        arr = np.array(pil_img.convert("RGB"))
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        small = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if grayscale else bgr
        h, w = small.shape[:2]
        new_w = max(1, int(w * _SCROLL_SEARCH_QUICK_CHECK_DOWNSCALE))
        new_h = max(1, int(h * _SCROLL_SEARCH_QUICK_CHECK_DOWNSCALE))
        return cv2.resize(small, (new_w, new_h), interpolation=cv2.INTER_AREA)

    try:
        screen_small = _to_cv_small(screen_img)
        template_small = _to_cv_small(template_img)
    except Exception:
        return True
    if (template_small.shape[0] > screen_small.shape[0]
            or template_small.shape[1] > screen_small.shape[1]):
        # Can't matchTemplate at this size relation at all -- fail
        # open and let the real, multiscale pass judge properly (it
        # tries several OTHER scales too, unlike this single-scale
        # quick pass).
        return True
    try:
        result = cv2.matchTemplate(screen_small, template_small, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(result)
    except Exception:
        return True
    return max_val >= permissive_confidence


def _find_image_recognition_match(template_path, confidence: float, timeout_ms: int,
                                   poll_interval_ms: int, stop_event,
                                   relaxed_confidence_delta: float = 0.0,
                                   grayscale: bool = False,
                                   try_wide_dpi_range: bool = False,
                                   try_rotation_tolerance: bool = False,
                                   try_feature_matching_fallback: bool = False,
                                   try_edge_matching_fallback: bool = False) -> Optional[tuple]:
    """Polls the live screen for `template_path` (an
    ImageRecognitionEvent's own saved template PNG) until a match
    scores at or above `confidence`, or timeout_ms elapses -- mirrors
    vision_macro_prototype's own player.py polling loop. Returns
    (abs_x, abs_y, width, height, score) in absolute virtual-desktop
    coordinates (top-left of the matched region) for whichever match
    scored highest overall, but ONLY if that best score actually
    cleared `confidence` -- a near-miss below threshold still returns
    None (never a "confidently wrong" fallback location), same as the
    prototype's own `score >= confidence` check at its call site.
    Honors stop_event throughout so a mid-search Stop doesn't have to
    wait out the rest of the timeout.

    relaxed_confidence_delta (0.0, the default -- matching this
    function's own original, only-ever-existed-before behavior
    exactly) is the "one more, gentler try before giving up" feature:
    if the timeout elapses with no match clearing `confidence`, but
    the single best score genuinely seen across the WHOLE poll window
    clears the lower bar (confidence - relaxed_confidence_delta), it's
    still returned as a match rather than None. Deliberately NOT a
    separate, later retry pass of its own -- `best` already reflects
    the strongest candidate seen across every poll already run during
    the normal timeout, so re-checking it against a relaxed bar here
    costs nothing extra and needs no additional screen captures.

    try_feature_matching_fallback (False, the default): if NCC found
    NOTHING clearing even the relaxed bar above across the ENTIRE
    timeout window, one single extra live capture + ORB feature-
    matching attempt (see _match_orb_features's own docstring for what
    this technique actually is and why it's more robust to partial
    occlusion/minor redraws than NCC) is tried as a genuine last
    resort, using its own inlier-ratio score against the SAME
    `confidence` threshold. Deliberately bounded to exactly once per
    call, regardless of how long timeout_ms is -- ORB is meaningfully
    more expensive per attempt than one NCC pass, so running it on
    every poll the way NCC itself does would multiply this whole
    search's cost for a technique that's specifically meant to help
    with the UNCOMMON case (partial occlusion, a stubborn redraw
    difference), not be the everyday path.

    try_edge_matching_fallback (False, the default): same "one bounded
    extra attempt, only as a genuine last resort" shape as
    try_feature_matching_fallback above, but for Canny edge matching
    instead of ORB features -- see _match_template_edges's own
    docstring for what this technique is and why it targets a
    DIFFERENT failure mode (a theme/dark-mode color swap) than ORB's
    own (partial occlusion). If both this and
    try_feature_matching_fallback are enabled, BOTH are tried (still
    at most once each) and whichever scores higher is used -- they're
    independent techniques for independent failure modes, not
    alternatives to choose between."""
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        template_img = Image.open(template_path)
    except Exception:
        return None
    scales = _effective_ir_match_scales(try_wide_dpi_range)
    rotation_angles = _effective_ir_rotation_angles(try_rotation_tolerance)

    elapsed = 0
    best = None  # (abs_x, abs_y, w, h, score) -- best seen so far, regardless of confidence
    while elapsed < timeout_ms:
        if stop_event is not None and stop_event.is_set():
            return None
        capture = _capture_live_desktop()
        if capture is not None:
            screen_img, offset_x, offset_y = capture
            match = _match_template_multiscale(screen_img, template_img, scales,
                                                early_exit_confidence=confidence, grayscale=grayscale,
                                                rotation_angles=rotation_angles)
            if match is not None:
                tl_x, tl_y, w, h, score = match
                if best is None or score > best[4]:
                    best = (tl_x + offset_x, tl_y + offset_y, w, h, score)
                if score >= confidence:
                    return best
        poll_s = max(0.02, poll_interval_ms / 1000.0)
        if _interruptible_sleep(poll_s, stop_event):
            return None
        elapsed += poll_interval_ms

    if best is not None and best[4] >= confidence:
        return best
    if best is not None and relaxed_confidence_delta > 0 and best[4] >= confidence - relaxed_confidence_delta:
        return best
    if try_feature_matching_fallback or try_edge_matching_fallback:
        if stop_event is not None and stop_event.is_set():
            return None
        capture = _capture_live_desktop()
        if capture is not None:
            screen_img, offset_x, offset_y = capture
            fallback_best = None  # (tl_x, tl_y, w, h, score) -- best of whichever fallback(s) ran
            if try_feature_matching_fallback:
                orb_match = _match_orb_features(screen_img, template_img, grayscale=grayscale)
                if orb_match is not None and (fallback_best is None or orb_match[4] > fallback_best[4]):
                    fallback_best = orb_match
            if try_edge_matching_fallback:
                edge_match = _match_template_edges(screen_img, template_img, scales,
                                                    rotation_angles=rotation_angles)
                if edge_match is not None and (fallback_best is None or edge_match[4] > fallback_best[4]):
                    fallback_best = edge_match
            if fallback_best is not None and fallback_best[4] >= confidence:
                tl_x, tl_y, w, h, score = fallback_best
                return (tl_x + offset_x, tl_y + offset_y, w, h, score)
    return None


def _find_image_recognition_match_multi_template(template_paths: List, confidence: float, timeout_ms: int,
                                                   poll_interval_ms: int, stop_event,
                                                   relaxed_confidence_delta: float = 0.0,
                                                   grayscale: bool = False,
                                                   try_wide_dpi_range: bool = False,
                                                   try_rotation_tolerance: bool = False) -> Optional[tuple]:
    """Like _find_image_recognition_match above, but for the "try
    image A, then B, then C..." fallback-through-alternates feature --
    see events.py's own extra_templates docstring for the full
    feature and the "why one shared timeout, not each template getting
    its own" reasoning.

    template_paths is [evt.template] + evt.extra_templates -- the
    primary template FIRST, so it's always tried before any
    alternates, same order a person would naturally expect ("try my
    main image, then the backups") and the same order
    _run_image_recognition_event's own caller builds this list in.

    Every poll tick tries EVERY path in template_paths, in order,
    against that SAME live capture, returning the instant any one of
    them clears confidence -- so a poll tick where the primary
    template already matches never even bothers checking the
    alternates, the common, cheap case stays cheap. best tracks the
    single highest score seen across BOTH every template AND every
    tick, for the same post-timeout best-effort/relaxed-confidence
    fallback _find_image_recognition_match's own identical parameters
    already provide.

    Unreadable template files are silently skipped (not a fatal
    error) -- one bad path among several shouldn't sink a search that
    could still succeed on the others; returns None outright only if
    NONE of template_paths could actually be opened as an image."""
    try:
        from PIL import Image
    except Exception:
        return None
    template_imgs = []
    for p in template_paths:
        try:
            template_imgs.append(Image.open(p))
        except Exception:
            continue
    if not template_imgs:
        return None
    scales = _effective_ir_match_scales(try_wide_dpi_range)
    rotation_angles = _effective_ir_rotation_angles(try_rotation_tolerance)

    elapsed = 0
    best = None  # (abs_x, abs_y, w, h, score) -- best seen so far, across every template and tick
    while elapsed < timeout_ms:
        if stop_event is not None and stop_event.is_set():
            return None
        capture = _capture_live_desktop()
        if capture is not None:
            screen_img, offset_x, offset_y = capture
            for template_img in template_imgs:
                match = _match_template_multiscale(screen_img, template_img, scales,
                                                    early_exit_confidence=confidence, grayscale=grayscale,
                                                    rotation_angles=rotation_angles)
                if match is not None:
                    tl_x, tl_y, w, h, score = match
                    if best is None or score > best[4]:
                        best = (tl_x + offset_x, tl_y + offset_y, w, h, score)
                    if score >= confidence:
                        return best
        poll_s = max(0.02, poll_interval_ms / 1000.0)
        if _interruptible_sleep(poll_s, stop_event):
            return None
        elapsed += poll_interval_ms

    if best is not None and best[4] >= confidence:
        return best
    if best is not None and relaxed_confidence_delta > 0 and best[4] >= confidence - relaxed_confidence_delta:
        return best
    return None


# How far past the known/remembered rectangle's own edges to still
# search, in every direction -- see
# _find_image_recognition_match_near_region's own docstring. Large
# enough to tolerate a window nudged slightly, or a sidebar toggled
# that shifts everything over a bit; small enough that the whole
# cropped search area stays meaningfully cheaper than the full
# desktop even after doubling this margin on both the width and
# height.
_IR_KNOWN_LOCATION_MARGIN_PX = 80

# Upper bound on how long the narrowed, known-location search phase
# itself is allowed to take, regardless of the step's own configured
# timeout_ms -- see _run_image_recognition_event's own use of this.
# Keeps the "fast path stays fast" promise real: a step configured
# with a long timeout (to tolerate a genuinely slow-loading page on
# the FULL-screen fallback search) shouldn't ALSO spend that same
# long budget on the narrow search first, when the whole point of
# trying there first is that it's supposed to be quick.
_IR_KNOWN_LOCATION_SEARCH_TIMEOUT_MS = 1500


def _find_image_recognition_match_near_region(template_paths: List, region, confidence: float,
                                                timeout_ms: int, poll_interval_ms: int, stop_event,
                                                margin: int = _IR_KNOWN_LOCATION_MARGIN_PX,
                                                grayscale: bool = False,
                                                try_wide_dpi_range: bool = False,
                                                try_rotation_tolerance: bool = False) -> Optional[tuple]:
    """The "remember_location" feature's own search phase (see
    ImageRecognitionEvent.remember_location's own docstring for the
    full feature) -- searches ONLY a cropped region of the live
    screen, built by expanding `region` ([x, y, width, height], same
    absolute virtual-desktop coordinate space as
    ImageRecognitionEvent.region/known_location) by `margin` pixels on
    every side, rather than the whole desktop
    _find_image_recognition_match/_find_image_recognition_match_multi_
    template above always scan. Meaningfully cheaper per poll tick
    (matching a small crop instead of the full screen), which is the
    entire point -- this is a FAST first attempt, not a replacement
    for the real, full-screen search a caller still falls back to on
    a miss here.

    template_paths: same shape as
    _find_image_recognition_match_multi_template's own -- [template]
    + extra_templates, primary first. Works identically whether
    that's a list of one path or several; there's nothing about the
    known-location optimization that's specific to how many candidate
    images are being tried.

    Same return shape as every other matcher in this module --
    (abs_x, abs_y, width, height, score) in absolute virtual-desktop
    coordinates (the crop's own offset is already added back in),
    or None if nothing cleared confidence within timeout_ms. No
    relaxed-confidence best-effort fallback here (unlike
    _find_image_recognition_match's own timeout-elapsed behavior) --
    a near-miss on the FAST path should fall through to a real,
    full-screen search rather than settle for a shakier match just to
    avoid one; the full-screen search below still gets its own
    ordinary relaxed-confidence treatment if it comes to that."""
    try:
        from PIL import Image
    except Exception:
        return None
    template_imgs = []
    for p in template_paths:
        try:
            template_imgs.append(Image.open(p))
        except Exception:
            continue
    if not template_imgs:
        return None

    scales = _effective_ir_match_scales(try_wide_dpi_range)
    rotation_angles = _effective_ir_rotation_angles(try_rotation_tolerance)
    region_x, region_y, region_w, region_h = region

    elapsed = 0
    best = None  # (abs_x, abs_y, w, h, score) -- best seen so far, across every template and tick
    while elapsed < timeout_ms:
        if stop_event is not None and stop_event.is_set():
            return None
        capture = _capture_live_desktop()
        if capture is not None:
            screen_img, offset_x, offset_y = capture
            # Absolute -> screen_img-local, then clamped to the
            # capture's own actual bounds -- a region near a screen
            # edge must not crop into negative/out-of-bounds
            # coordinates (PIL pads those with black rather than
            # erroring, which would silently searches against a
            # partly-blank crop instead of a real error).
            crop_x0 = max(0, (region_x - margin) - offset_x)
            crop_y0 = max(0, (region_y - margin) - offset_y)
            crop_x1 = min(screen_img.width, (region_x + region_w + margin) - offset_x)
            crop_y1 = min(screen_img.height, (region_y + region_h + margin) - offset_y)
            if crop_x1 > crop_x0 and crop_y1 > crop_y0:
                cropped_img = screen_img.crop((crop_x0, crop_y0, crop_x1, crop_y1))
                for template_img in template_imgs:
                    match = _match_template_multiscale(cropped_img, template_img, scales,
                                                        early_exit_confidence=confidence,
                                                        grayscale=grayscale,
                                                        rotation_angles=rotation_angles)
                    if match is not None:
                        local_x, local_y, w, h, score = match
                        # crop-local -> screen_img-local -> absolute,
                        # in that order -- see this function's own
                        # docstring for the coordinate spaces
                        # involved.
                        abs_x = crop_x0 + local_x + offset_x
                        abs_y = crop_y0 + local_y + offset_y
                        if best is None or score > best[4]:
                            best = (abs_x, abs_y, w, h, score)
                        if score >= confidence:
                            return best
        poll_s = max(0.02, poll_interval_ms / 1000.0)
        if _interruptible_sleep(poll_s, stop_event):
            return None
        elapsed += poll_interval_ms

    if best is not None and best[4] >= confidence:
        return best
    return None


def _find_ocr_text_match(target_text: str, confidence: float, timeout_ms: int,
                          poll_interval_ms: int, stop_event,
                          relaxed_confidence_delta: float = 0.0,
                          optimize_for_ui_text: bool = True,
                          on_match_capture=None) -> Optional[tuple]:
    """Polls the live screen for `target_text` (an OcrTextEvent's own
    recorded target string) until a fuzzy text match scores at or
    above `confidence`, or timeout_ms elapses -- same polling shape as
    _find_image_recognition_match above (best-seen-so-far tracking,
    early return the moment confidence clears, stop_event-interruptible
    throughout), just reading text via ocr.py's own tesseract wrapper
    instead of correlating pixels via cv2. Returns
    (abs_x, abs_y, width, height, score) in absolute virtual-desktop
    coordinates for whichever match scored highest overall, but ONLY
    if that best score actually cleared `confidence` -- a near-miss
    below threshold still returns None, never a "confidently wrong"
    fallback location.

    relaxed_confidence_delta -- same "one more, gentler try before
    giving up" feature as _find_image_recognition_match's own
    identical parameter; see that function's own docstring.

    Silently returns None (not an exception) if tesseract itself isn't
    installed -- the caller (_run_ocr_text_event) is what surfaces
    that as an actual, visible error instead of a step that just
    always falls back with no explanation; this function's own job is
    only "is the text there or not", the same narrow scope
    _find_image_recognition_match keeps for the image case.

    on_match_capture: same "hand back the EXACT capture that produced
    this match" hook as _build_scroll_search_image_check_fn's own
    identically-named parameter (see that function's docstring for the
    full "why" -- avoiding a later, separately-recaptured frame that
    can visibly drift from what was actually scored). Only ever fires
    on the one poll whose score actually clears `confidence` inside
    the loop below -- the only path a real caller (overlay.py's own
    scroll-search Test Now, via its OCR check_fn closure) can reach in
    practice, since a scroll-search check_fn is always called with
    timeout_ms=1, poll_interval_ms=1 (a single, immediate poll), so
    the post-loop best-effort fallback paths below -- unreachable from
    that single-poll shape, and not meaningfully attributable to one
    specific capture even if they were reached from some other caller
    -- deliberately do NOT invoke it. None (the default) reproduces
    this function's original behavior exactly."""
    tesseract_path = _ocr.find_tesseract()
    if tesseract_path is None:
        return None

    elapsed = 0
    best = None  # (abs_x, abs_y, w, h, score) -- best seen so far, regardless of confidence
    while elapsed < timeout_ms:
        if stop_event is not None and stop_event.is_set():
            return None
        capture = _capture_live_desktop()
        if capture is not None:
            screen_img, offset_x, offset_y = capture
            match = _ocr.find_text_on_image(screen_img, target_text, tesseract_path,
                                             optimize_for_ui_text=optimize_for_ui_text)
            if match is not None:
                x, y, w, h, score = match
                if best is None or score > best[4]:
                    best = (x + offset_x, y + offset_y, w, h, score)
                if score >= confidence:
                    if on_match_capture is not None:
                        on_match_capture(screen_img, offset_x, offset_y)
                    return best
        poll_s = max(0.02, poll_interval_ms / 1000.0)
        if _interruptible_sleep(poll_s, stop_event):
            return None
        elapsed += poll_interval_ms

    if best is not None and best[4] >= confidence:
        return best
    if best is not None and relaxed_confidence_delta > 0 and best[4] >= confidence - relaxed_confidence_delta:
        return best
    return None


def _find_image_recognition_matches(template_path, confidence: float, timeout_ms: int,
                                     poll_interval_ms: int, stop_event,
                                     grayscale: bool = False,
                                     try_wide_dpi_range: bool = False,
                                     try_rotation_tolerance: bool = False) -> List[tuple]:
    """The "which occurrence" feature's own search primitive for image
    mode (see events.py's own match_mode docstring) -- polls the live
    screen the same way _find_image_recognition_match does, but returns
    EVERY occurrence found via _match_template_multiscale_all, not just
    the single best. Stops polling and returns the first non-empty
    result it sees (an empty poll just means "nothing visible on THIS
    particular frame", not "there's nothing to find" -- transient
    render glitches, a frame caught mid-animation, are common enough
    that treating one blank poll as final would be its own source of
    false negatives). Returns [] if nothing was ever found before
    timeout_ms elapsed, or if stop_event fires first.

    Deliberately simpler than _find_image_recognition_match's own
    "best score seen so far, even below confidence, for a graceful
    fallback" tracking -- there is no equivalent graceful degradation
    for "find several things and act on each": a caller either got a
    real list of occurrences or it didn't, so there's nothing
    meaningful to return short of an actual, confidence-clearing
    match.

    grayscale -- same feature as _match_template_multiscale's own
    identical parameter; see events.py's own
    ImageRecognitionEvent.grayscale docstring."""
    try:
        from PIL import Image
    except Exception:
        return []
    try:
        template_img = Image.open(template_path)
    except Exception:
        return []
    scales = _effective_ir_match_scales(try_wide_dpi_range)
    rotation_angles = _effective_ir_rotation_angles(try_rotation_tolerance)

    elapsed = 0
    while elapsed < timeout_ms:
        if stop_event is not None and stop_event.is_set():
            return []
        capture = _capture_live_desktop()
        if capture is not None:
            screen_img, offset_x, offset_y = capture
            matches = _match_template_multiscale_all(screen_img, template_img, scales, confidence,
                                                       grayscale=grayscale, rotation_angles=rotation_angles)
            if matches:
                return [(x + offset_x, y + offset_y, w, h, score) for x, y, w, h, score in matches]
        poll_s = max(0.02, poll_interval_ms / 1000.0)
        if _interruptible_sleep(poll_s, stop_event):
            return []
        elapsed += poll_interval_ms
    return []


def _find_ocr_text_matches(target_text: str, confidence: float, timeout_ms: int,
                            poll_interval_ms: int, stop_event,
                            optimize_for_ui_text: bool = True) -> List[tuple]:
    """OCR-mode counterpart to _find_image_recognition_matches above --
    see that function's own docstring for the full "why" (same feature,
    same polling/return shape, same reasoning for skipping the
    best-effort-below-confidence tracking the single-match search
    keeps)."""
    tesseract_path = _ocr.find_tesseract()
    if tesseract_path is None:
        return []

    elapsed = 0
    while elapsed < timeout_ms:
        if stop_event is not None and stop_event.is_set():
            return []
        capture = _capture_live_desktop()
        if capture is not None:
            screen_img, offset_x, offset_y = capture
            try:
                words = _ocr.extract_word_boxes(screen_img, tesseract_path,
                                                 optimize_for_ui_text=optimize_for_ui_text)
                matches = _ocr.find_all_text_matches(words, target_text, confidence)
            except Exception:
                matches = []
            if matches:
                return [(x + offset_x, y + offset_y, w, h, score) for x, y, w, h, score in matches]
        poll_s = max(0.02, poll_interval_ms / 1000.0)
        if _interruptible_sleep(poll_s, stop_event):
            return []
        elapsed += poll_interval_ms
    return []


def _capture_region_text(region, optimize_for_ui_text: bool = True) -> Optional[str]:
    """Reads whatever text is CURRENTLY on screen within `region`
    (absolute virtual-desktop coordinates: [x1, y1, x2, y2]) -- no
    matching/waiting/polling involved, just "what's there right now",
    joined in natural reading order. Used by CaptureTextEvent (see
    events.py) to read a value straight off the screen into a
    variable -- a fundamentally different job from
    _find_ocr_text_match's own "search for a specific known string"
    above: there's nothing to search FOR here, just something to
    transcribe.

    Words are grouped by tesseract's own line_key (same grouping
    _ocr.find_best_text_match already trusts -- only words tesseract
    itself considers part of one line get joined with a space;
    different lines join with a newline), sorted left-to-right within
    a line and top-to-bottom across lines, so multi-line text in the
    region comes back in the order a person would actually read it.

    Returns None if tesseract isn't installed, the region couldn't be
    captured/cropped, or genuinely no text was found there -- never
    raises. The caller (_run_capture_text_event) is what turns a None
    here into the variable's own empty-string value, same "still
    finish the run rather than crash over one missing piece"
    philosophy as everything else in this module."""
    tesseract_path = _ocr.find_tesseract()
    if tesseract_path is None:
        return None
    capture = _capture_live_desktop()
    if capture is None:
        return None
    screen_img, offset_x, offset_y = capture
    try:
        x1, y1, x2, y2 = region
        crop_box = (x1 - offset_x, y1 - offset_y, x2 - offset_x, y2 - offset_y)
        cropped = screen_img.crop(crop_box)
    except Exception:
        return None
    try:
        words = _ocr.extract_word_boxes(cropped, tesseract_path,
                                         optimize_for_ui_text=optimize_for_ui_text)
    except Exception:
        return None
    if not words:
        return None

    lines: Dict[tuple, list] = {}
    for w in words:
        lines.setdefault(w["line_key"], []).append(w)
    line_texts = []
    for key in sorted(lines.keys()):
        line_words = sorted(lines[key], key=lambda w: w["left"])
        line_texts.append(" ".join(w["text"] for w in line_words))
    return "\n".join(line_texts)


# {{variable_name}} -- how a TypedTextEvent's own recorded text
# references a value captured earlier in the SAME play() run by a
# CaptureTextEvent (see events.py's own docstring for both classes).
# \w matches letters/digits/underscore -- deliberately narrow (no
# spaces, punctuation, or braces themselves inside the name), so a
# person's own literal, unrelated "{{" in typed text (rare, but not
# impossible -- typing about code or templating syntax, say) that
# doesn't look like a real identifier just passes through unchanged
# rather than being misidentified as a placeholder.
_VARIABLE_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")


def _substitute_variables(text: str, variables: Dict[str, str]) -> str:
    """Replaces every {{name}} placeholder in `text` with that
    variable's own captured value, reading from `variables` -- the
    CURRENT play() call's own dict, built up as CaptureTextEvent steps
    run earlier in the SAME run (see events.py's own CaptureTextEvent
    docstring). A referenced name that was never actually set (its own
    CaptureTextEvent step never ran, ran but found no text, or simply
    doesn't exist in this task at all) substitutes to an empty string
    rather than leaving the literal "{{name}}" behind or raising --
    the same "still do something useful, don't crash the whole run
    over one missing piece" philosophy every other graceful-
    degradation path in this module already follows.

    A plain string with no "{{" at all (the vast majority of
    TypedTextEvent steps, which have never used this feature) returns
    completely unchanged -- checked cheaply up front so ordinary typed
    text never pays the cost of a regex substitution pass for
    something it was never going to match anyway."""
    if "{{" not in text:
        return text
    return _VARIABLE_PLACEHOLDER_RE.sub(lambda m: variables.get(m.group(1), ""), text)


def _try_parse_number(s) -> Optional[float]:
    """Parses a captured value as a number for the four numeric
    comparison operators (see _evaluate_condition below) -- strips
    common surrounding characters a real OCR capture is likely to
    include (currency symbols, thousands separators, a trailing "%",
    surrounding whitespace) before trying, since a captured "$1,234.56"
    should compare numerically the same as a plain "1234.56" would --
    this is exactly the kind of value CaptureTextEvent's own natural
    use case (reading a price, a percentage, a quantity off screen)
    produces, so treating it as "not a number" just because of its own
    formatting would defeat the whole point of a numeric comparison.
    Returns None (not 0) for anything that still isn't parseable after
    that, so the caller can tell "genuinely zero" apart from "not a
    number at all" -- see _evaluate_condition's own handling of that
    distinction (a non-numeric comparison evaluates to False, not an
    exception)."""
    if s is None:
        return None
    cleaned = s.strip()
    for ch in (",", "$", "\u20ac", "\u00a3", "%"):
        cleaned = cleaned.replace(ch, "")
    cleaned = cleaned.strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except (ValueError, TypeError):
        return None


def _evaluate_condition(condition, variables: Dict[str, str], last_search_found: Optional[bool]) -> bool:
    """Evaluates one Condition (see events.py's own Condition
    docstring for the full feature and every kind/operator's own exact
    semantics) against the CURRENT play() run's own state. Returns a
    plain bool -- never raises, matching every other graceful-
    degradation path in this module: a malformed condition, or a non-
    numeric comparison attempted with a numeric operator, evaluates to
    False rather than crashing the whole run over one bad branch."""
    if condition.kind == "last_search_found":
        return last_search_found is True
    if condition.kind == "last_search_not_found":
        return last_search_found is False
    # "variable_compare" -- see events.py's own Condition docstring
    # for why an unset variable reads as "" rather than being treated
    # as a distinct "missing" state (same convention
    # _substitute_variables already uses).
    left = variables.get(condition.left_variable, "")
    right = (variables.get(condition.right_value, "")
             if condition.right_type == "variable" else condition.right_value)
    op = condition.operator
    if op == "equals":
        return left == right
    if op == "not_equals":
        return left != right
    if op == "contains":
        return right in left
    if op == "not_contains":
        return right not in left
    if op in ("greater_than", "less_than", "greater_or_equal", "less_or_equal"):
        left_num = _try_parse_number(left)
        right_num = _try_parse_number(right)
        if left_num is None or right_num is None:
            return False
        if op == "greater_than":
            return left_num > right_num
        if op == "less_than":
            return left_num < right_num
        if op == "greater_or_equal":
            return left_num >= right_num
        return left_num <= right_num  # less_or_equal
    return False  # unknown/malformed operator -- defensive, shouldn't happen through normal use


def _resolve_if_chain_jump(events, start_index: int, variables: Dict[str, str],
                            last_search_found: Optional[bool]) -> int:
    """Called when the IfEvent at start_index evaluates false -- scans
    FORWARD through the rest of THIS EXACT if/else-if/else chain, at
    the SAME nesting depth (correctly skipping over any NESTED chain
    entirely, via depth tracking -- see events.py's own IfEvent
    docstring for the "flat list, depth tracked at scan time" design),
    evaluating each ElseIfEvent's own condition in turn as it's
    reached. Returns the index execution should jump to:
    - the index right AFTER an ElseIfEvent whose own condition is true
      (so that branch's own body runs next)
    - the index right AFTER an ElseEvent (unconditional -- always
      taken once reached this way)
    - the index of the matching EndIfEvent itself, if the whole chain
      runs out with nothing matching (nothing in this chain runs at
      all)
    - len(events), if the chain is malformed (no matching EndIfEvent
      at all -- never something this app's own insertion logic
      produces, but a hand-edited task file could) -- runs off the end
      of the task rather than looping or raising."""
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
        elif depth == 0 and isinstance(e, ElseIfEvent):
            if _evaluate_condition(e.condition, variables, last_search_found):
                return j + 1
        elif depth == 0 and isinstance(e, ElseEvent):
            return j + 1
        j += 1
    return len(events)


def _find_matching_end_if(events, start_index: int) -> int:
    """Given the index of an ElseIfEvent/ElseEvent reached via NATURAL
    fall-through (its own PRECEDING branch's body just finished
    running successfully -- only one branch of an if/else-if/else
    chain ever runs), returns the index of the matching EndIfEvent,
    correctly skipping over any NESTED chain along the way (same depth
    tracking as _resolve_if_chain_jump above). Same len(events)
    fallback as that function for a malformed/missing EndIfEvent."""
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
        j += 1
    return len(events)


def _find_matching_loop_end(events, start_index: int) -> int:
    """Given the index of a LoopStartEvent, scans FORWARD for its own
    matching LoopEndEvent, tracked completely independently from
    IfEvent/EndIfEvent nesting depth (see LoopStartEvent's own
    docstring for why: a loop can freely contain -- or be contained
    inside -- an if/else-if/else block, and each of this module's own
    scanning helpers only ever looks at its own marker type, so the
    two kinds of nesting never interfere with each other). Same
    len(events) fallback as _find_matching_end_if for a malformed/
    missing LoopEndEvent."""
    depth = 0
    j = start_index + 1
    while j < len(events):
        e = events[j]
        if isinstance(e, LoopStartEvent):
            depth += 1
        elif isinstance(e, LoopEndEvent):
            if depth == 0:
                return j
            depth -= 1
        j += 1
    return len(events)


def _find_matching_loop_start(events, end_index: int) -> Optional[int]:
    """Given the index of a LoopEndEvent, scans BACKWARD for its own
    matching LoopStartEvent -- the mirror of _find_matching_loop_end
    above, same independent-of-IfEvent/EndIfEvent depth tracking.
    Returns None if malformed (a LoopEndEvent with no matching
    LoopStartEvent at all -- never something this app's own insertion
    logic produces)."""
    depth = 0
    j = end_index - 1
    while j >= 0:
        e = events[j]
        if isinstance(e, LoopEndEvent):
            depth += 1
        elif isinstance(e, LoopStartEvent):
            if depth == 0:
                return j
            depth -= 1
        j -= 1
    return None


# Maps a ScrollDirectionConfig's own direction string to (dx, dy) UNIT
# vectors for mouse.scroll(dx, dy) -- confirmed directly against
# pynput's own Windows backend (pynput/mouse/_win32.py's own _scroll,
# which passes dy/dx straight through to MOUSEEVENTF_WHEEL/HWHEEL's
# own mouseData): positive dy scrolls UP, positive dx scrolls RIGHT --
# the same convention this app's own ScrollEvent replay already relies
# on for ordinary recorded scroll ticks, not something new invented
# for this feature specifically.
_SCROLL_DIRECTION_DXY = {
    "up": (0, 1),
    "down": (0, -1),
    "left": (-1, 0),
    "right": (1, 0),
}

# HISTORICAL NOTE, kept here because the reasoning below is still
# directly relevant to _run_scroll_search's own current design, even
# though the throttle it describes no longer exists: an earlier
# version of this function rate-limited check_fn() to at most once
# every 0.2s, REGARDLESS of how fast a direction's own interval_ms
# was, because check_fn was expensive (a full desktop capture plus up
# to seven scaled template-match attempts) and calling it on every
# scroll tick at a fast interval_ms sustained CPU load severe enough
# to make the whole app appear unresponsive -- reported directly by
# an actual person testing this feature, not a theoretical concern.
#
# That throttle is GONE, not just relaxed -- confirmed as its own
# real, separate bug: throttling WHEN check_fn runs, rather than WHAT
# check_fn actually costs, meant a target that became genuinely
# matchable and then scrolled back out of view entirely within one
# ~200ms gap between checks was never seen at all, with nothing here
# ever revisiting that missed window. The actual fix sits on the
# OTHER side of this trade-off: check_fn now runs on every single
# tick again (see _run_scroll_search's own loop below), but what
# "every tick" now costs has been cut down instead, via the two-tier
# quick/full design described in that function's own docstring (see
# also _quick_prescreen_match and _SCROLL_SEARCH_QUICK_CHECK_
# CONFIDENCE_DELTA/_DOWNSCALE just above _find_image_recognition_
# match) -- the expensive multiscale pass this comment used to guard
# against still only runs when there's real reason to think it's
# needed, it's just gated per-tick now instead of per-0.2s-window.

# How much of a just-exhausted direction's own forward scroll distance
# to reverse before giving up on that direction entirely -- see
# _run_scroll_search's own docstring for the full "why a backtrack
# step exists at all" reasoning (a defense-in-depth backstop for the
# rare case a target was scrolled past without ever being caught,
# NOT a replacement for the tick/check cadence fix above). Reversing
# HALF the distance just covered, not all of it, is a deliberate
# middle ground: a target missed near the END of this direction's own
# run (the likeliest case, precisely because check_fn already ran --
# and looked -- at every earlier tick along the way) is brought back
# into view, without walking all the way back to this direction's own
# starting point and re-covering ground this same search already,
# provably, found nothing at. Backtracking happens at the SAME
# interval_ms/amount cadence as the forward scroll that preceded it
# (simple reuse of an already-tuned cadence, not a second one
# invented from scratch) and is followed by exactly ONE check_fn()
# call, not a second per-tick loop of its own -- a bounded, single
# extra look, not another full search.
_SCROLL_SEARCH_BACKTRACK_FRACTION = 0.5

# Confirmed real bug (reported: "that issue is only occurring when
# there is scroll to find... after scrolling and finding the exact
# match, it should click exactly on the same place on the image found
# as when recorded" -- reported as STILL happening even after the
# match-scale correction above was already fixed and verified correct
# for the scroll-search path specifically, which is what pointed this
# at a completely different mechanism from that first bug).
#
# The scale-correction fix handles a live match legitimately being
# found at a different SIZE than the template's own native size. It
# does nothing for a live match being found at the wrong MOMENT --
# and scroll-search is the one search mode that actively disturbs the
# screen while it's searching. `mouse.scroll()` is a single, discrete
# wheel-tick input, but plenty of real UIs (a browser with CSS
# `scroll-behavior: smooth`, a Windows/macOS "smooth scrolling" mouse
# setting, a native app with its own momentum/animated scroll) turn
# that one tick into a 200-500ms animated glide rather than an
# instant jump. _run_scroll_search's own check_fn() runs on every
# tick (see that function's own docstring for why that's correct and
# not throttled), so it's entirely possible to catch the target
# mid-glide: it's genuinely on screen, sharp enough to match
# confidently at ITS CURRENT, STILL-MOVING position, and
# _run_scroll_search returns that match and clicks near-instantly
# after -- but by the time the click physically lands, the same
# animation that was already in flight when the screenshot was taken
# has continued settling the target a few pixels further, so the
# click lands on empty space next to it instead of on it. This is
# NOT a template-matching accuracy problem (raising `confidence`
# wouldn't help -- the match IS genuinely correct for the frame it was
# taken from) and it's specific to scroll-search: an ordinary,
# non-scrolling search starts against an already-static screen with
# no self-induced animation of its own to race against, exactly
# matching why the user only ever saw this with "scroll to find".
#
# The fix (_settle_scroll_search_match below): once ANY tick's
# check_fn() succeeds, don't trust that position immediately -- give
# residual animation a bit more time to finish, then look again, up
# to a few times, stopping the moment two consecutive looks agree the
# target has stopped moving. A short, bounded delay on the rare
# "found it" path, never on the common "still searching" per-tick
# path, so this doesn't reintroduce the CPU-load-from-slow-check_fn
# problem the HISTORICAL NOTE above already fixed for the ordinary
# tick cadence.
_SCROLL_SEARCH_SETTLE_INTERVAL_MS = 120

# Re-checked positions within this many pixels of each other (in
# either axis) count as "stopped moving" -- small enough that it
# would never mask the kind of drift that actually produces a missed
# click (which is on the order of tens of pixels for a target still
# visibly gliding), generous enough to tolerate the ordinary +/-1px
# jitter antialiasing/subpixel rendering can introduce between two
# otherwise-identical captures of a genuinely settled target.
_SCROLL_SEARCH_SETTLE_STABLE_TOLERANCE_PX = 2

# How many extra looks _settle_scroll_search_match takes at most
# (beyond the one that first found it) before giving up on ever
# seeing two consecutive looks agree and just going with the last
# position it saw -- 3 * 120ms = 360ms worst-case added latency ONLY
# on the "found it" path, comfortably covering the 200-500ms animated-
# scroll settle times described above without adding an unbounded
# wait for a target that (for whatever reason -- a live-updating page,
# a still-loading image) never fully stops moving on its own.
_SCROLL_SEARCH_SETTLE_MAX_EXTRA_CHECKS = 3


def _settle_scroll_search_match(match: tuple, check_fn, stop_event) -> tuple:
    """Called by _run_scroll_search the INSTANT check_fn() first
    succeeds mid-scroll -- see _SCROLL_SEARCH_SETTLE_INTERVAL_MS's own
    docstring just above for the full "why" (residual scroll-inertia/
    animation can still be settling the target when it was first
    photographed and matched, so trusting that exact position for a
    click immediately after is what actually produced the reported
    "it clicks in the wrong place, only when scrolling to find" bug).

    Waits _SCROLL_SEARCH_SETTLE_INTERVAL_MS, then calls check_fn()
    again for a fresh look; if that fresh look lands within
    _SCROLL_SEARCH_SETTLE_STABLE_TOLERANCE_PX of the position just
    before it, the target has stopped moving and that position is
    returned. Otherwise repeats, up to
    _SCROLL_SEARCH_SETTLE_MAX_EXTRA_CHECKS times total, returning
    whatever the LAST successful look saw (closer to the real resting
    position than the very first look, even if it never technically
    "stabilized" within the budget here) rather than the original,
    least-settled position.

    If a re-check ever comes back None (the target genuinely
    disappeared again -- scrolled back out of view, a tooltip closed,
    ...) this stops immediately and returns the last position that WAS
    successfully confirmed, rather than either discarding a real find
    or waiting out the rest of the budget on a target that's no longer
    there at all.

    stop_event: checked the same way every other wait in this file is
    -- a cancellation mid-settle returns whatever position was already
    confirmed rather than losing the find entirely."""
    best = match
    for _ in range(_SCROLL_SEARCH_SETTLE_MAX_EXTRA_CHECKS):
        if stop_event is not None and stop_event.is_set():
            return best
        if _interruptible_sleep(_SCROLL_SEARCH_SETTLE_INTERVAL_MS / 1000.0, stop_event):
            return best
        refreshed = check_fn()
        if refreshed is None:
            return best
        if (abs(refreshed[0] - best[0]) <= _SCROLL_SEARCH_SETTLE_STABLE_TOLERANCE_PX
                and abs(refreshed[1] - best[1]) <= _SCROLL_SEARCH_SETTLE_STABLE_TOLERANCE_PX):
            return refreshed
        best = refreshed
    return best


# See ImageRecognitionAction.realistic_typing's own docstring -- the
# per-character delay used when a "type" action opts into simulated
# realistic-pace typing instead of this app's own default, instant
# (pynput's own keyboard.type(), one call for the whole string) typing.
_REALISTIC_TYPING_DELAY_S = 0.04

# See _run_primary_actions_on_every_occurrence's own docstring -- the
# safety net for match_mode == "all" when an action doesn't actually
# change what was just matched (so the exact same first occurrence
# would otherwise be found and acted on forever).
_MAX_ALL_OCCURRENCES_ITERATIONS = 50


def _build_scroll_search_image_check_fn(template_path, confidence: float, stop_event,
                                         grayscale: bool = False,
                                         try_wide_dpi_range: bool = False,
                                         try_rotation_tolerance: bool = False,
                                         try_edge_matching_fallback: bool = False,
                                         on_match_capture=None):
    """Builds the zero-argument check_fn _run_scroll_search's own
    image-recognition caller (_run_image_recognition_event) passes in
    for its scroll-search branch -- implements the two-tier quick/
    full check described in _run_scroll_search's own docstring,
    sharing exactly ONE live screen capture per tick between both
    tiers, rather than the two separate captures a naive "call
    _find_image_recognition_match with timeout_ms=1 behind a quick
    pre-check" composition would cost.

    Tier 1 (every tick): _quick_prescreen_match against THIS
    capture -- cheap, single-scale, downscaled, permissive-threshold
    NCC (see that function's own docstring). If it says "no", this
    returns None immediately without ever calling the tier-2 matcher
    below.

    Tier 2 (only when tier 1 says "maybe"): the real, accurate check
    -- _match_template_multiscale at every scale/rotation this event
    actually opted into (_IR_MATCH_SCALES/_IR_MATCH_ROTATION_ANGLES_
    DEG, widened by try_wide_dpi_range/try_rotation_tolerance exactly
    as the ordinary non-scroll search widens them), at the step's own
    real `confidence` threshold. If THAT doesn't clear confidence
    either, the ORB-based occlusion-tolerant fallback
    (_match_orb_features) is tried next, UNCONDITIONALLY -- turned on
    by default specifically for scroll-search, regardless of this
    event's own try_feature_matching_fallback setting, since a target
    caught mid-scroll (potentially clipped at a screen edge by
    whatever scrolled it partially into view) is exactly the scenario
    that fallback was built for; see _match_orb_features's own
    docstring for why partial occlusion/edge-clipping specifically
    defeats plain NCC. try_edge_matching_fallback is NOT forced on the
    same way -- unlike ORB's occlusion/edge-clipping angle, edge
    matching targets a completely different failure mode (a theme/
    dark-mode color swap) that scrolling itself has no special
    tendency to cause, so it stays an explicit, per-event opt-in here
    too, same as the ordinary non-scroll search.

    Returns (abs_x, abs_y, w, h, score) in absolute virtual-desktop
    coordinates for whichever of tier 2's own attempts scored highest
    overall, or None if nothing did (including a capture failure, or
    tier 1 saying "no") -- same result shape as
    _find_image_recognition_match's own, so _run_scroll_search itself
    never has to know or care which shape of check_fn it was handed.

    on_match_capture: optional callback(screen_img, offset_x, offset_y),
    invoked exactly once, right when (and only when) this tick's check
    is about to return a successful match -- with the EXACT same
    capture (screen_img/offset_x/offset_y) that produced that match's
    own score, not a fresh, later recapture. Exists purely for
    overlay.py's own Test Now feature (see test_scroll_search_now),
    which needs to show the person "what's on screen right now, at the
    spot it was actually found" -- taking a brand-new capture AFTER
    _run_scroll_search already returned was confirmed as a real bug:
    the multiscale/ORB matching this function does is not free, and
    any further on-screen movement during that compute time (residual
    scroll-inertia settling, a live-updating page, ...) meant the
    picture shown to the person could genuinely be a different frame
    than the one actually scored -- text saying "very close match"
    next to a visibly different, partially-scrolled picture. Reusing
    this exact capture removes that gap entirely rather than shrinking
    it. None (the default) reproduces this function's original
    behavior exactly -- every real-playback call site leaves this
    unset and is completely unaffected."""
    try:
        from PIL import Image
    except Exception:
        return lambda: None
    try:
        template_img = Image.open(template_path)
    except Exception:
        return lambda: None
    scales = _effective_ir_match_scales(try_wide_dpi_range)
    rotation_angles = _effective_ir_rotation_angles(try_rotation_tolerance)
    quick_confidence = confidence - _SCROLL_SEARCH_QUICK_CHECK_CONFIDENCE_DELTA

    def check():
        if stop_event is not None and stop_event.is_set():
            return None
        capture = _capture_live_desktop()
        if capture is None:
            return None
        screen_img, offset_x, offset_y = capture

        if not _quick_prescreen_match(screen_img, template_img, quick_confidence, grayscale=grayscale):
            return None  # tier 1 says "no" -- skip the expensive tier-2 pass entirely this tick

        result = None
        match = _match_template_multiscale(screen_img, template_img, scales,
                                            early_exit_confidence=confidence, grayscale=grayscale,
                                            rotation_angles=rotation_angles)
        if match is not None:
            tl_x, tl_y, w, h, score = match
            if score >= confidence:
                result = (tl_x + offset_x, tl_y + offset_y, w, h, score)

        if result is None:
            # NCC (both tiers) missed -- the occlusion-tolerant ORB
            # fallback, always on for scroll-search (see this
            # function's own docstring for why), then edge matching
            # too if this event specifically opted into it.
            fallback_best = None
            orb_match = _match_orb_features(screen_img, template_img, grayscale=grayscale)
            if orb_match is not None and (fallback_best is None or orb_match[4] > fallback_best[4]):
                fallback_best = orb_match
            if try_edge_matching_fallback:
                edge_match = _match_template_edges(screen_img, template_img, scales,
                                                    rotation_angles=rotation_angles)
                if edge_match is not None and (fallback_best is None or edge_match[4] > fallback_best[4]):
                    fallback_best = edge_match
            if fallback_best is not None and fallback_best[4] >= confidence:
                tl_x, tl_y, w, h, score = fallback_best
                result = (tl_x + offset_x, tl_y + offset_y, w, h, score)

        # Exactly ONE capture (screen_img, taken at the very top of
        # this tick) ever backs this tick's own result -- see this
        # function's own on_match_capture docstring for why handing
        # that SAME capture back here (rather than letting the caller
        # take its own, later, separate one) is the actual fix, not
        # just a convenience.
        if result is not None and on_match_capture is not None:
            on_match_capture(screen_img, offset_x, offset_y)
        return result

    return check


def _run_scroll_search(scroll_point, scroll_directions, mouse, check_fn, stop_event) -> Optional[tuple]:
    """The "scroll x/y until found" feature's own core loop -- see
    events.py's own ImageRecognitionEvent.scroll_point/
    scroll_directions docstrings for the full "why" and the exact
    semantics this implements. Moves the cursor to scroll_point ONCE
    (scroll-wheel input always targets whatever's under the cursor,
    not wherever a click last happened), then works through
    scroll_directions IN THEIR OWN LIST ORDER (list order IS priority
    order -- see ScrollDirectionConfig's own docstring), scrolling at
    each direction's own interval_ms cadence for up to its own
    duration_s before giving up and moving to the next direction.

    check_fn is a zero-argument callable returning a match tuple or
    None, so this function stays agnostic to WHAT'S being searched for
    (an image template vs. OCR text -- see this function's own two
    callers, _run_image_recognition_event and _run_ocr_text_event,
    which each pass a check_fn closing over whichever kind of match
    actually applies to that event type). The INSTANT any check
    succeeds, in any direction, this returns immediately -- duration_s
    is a per-direction GIVE-UP point, never a mandatory full run.

    check_fn IS called on every single scroll tick, with no throttle
    -- see the HISTORICAL NOTE just above _SCROLL_SEARCH_BACKTRACK_
    FRACTION for why an earlier version of this function throttled
    check_fn to at most once every 0.2s, and why that throttle was a
    real, separate bug in its own right, not a harmless optimization:
    a target that became genuinely matchable and then scrolled back
    out of view entirely within one throttle gap was never seen at
    all. What makes checking every tick SAFE (rather than
    reintroducing the original CPU-load bug that throttle was added
    to fix) is that check_fn itself is expected to be cheap on the
    common case where nothing has appeared yet -- for the image-
    recognition caller, this means building check_fn as a two-tier
    closure: a fast _quick_prescreen_match pre-check (single-scale,
    downscaled NCC against a deliberately permissive bar -- see that
    function's own docstring) gates whether the real, accurate
    multiscale match (_match_template_multiscale, at the step's own
    real `confidence` threshold, plus the ORB occlusion-tolerant
    fallback -- see _run_image_recognition_event's own scroll-search
    branch) is even attempted THIS tick. When the quick pass says
    "no", the expensive full pass is skipped entirely for that tick;
    it only runs when the quick pass says "maybe" (or when a caller,
    like the OCR one, has no cheaper pre-check of its own to offer and
    simply passes its one real check straight through as check_fn).
    This function itself doesn't know or care which shape a given
    check_fn takes -- it just calls check_fn() once per tick, exactly
    as it always did syntactically; the cost-control now lives inside
    check_fn's own construction at each call site, not in this loop's
    own cadence.

    Once a direction's own duration_s is exhausted with NO match
    found, one bounded backtrack step runs before moving on to the
    next configured direction (or returning None, if this was the
    last one): scroll back _SCROLL_SEARCH_BACKTRACK_FRACTION of the
    distance just covered in this direction, then make exactly ONE
    more check_fn() call -- see _SCROLL_SEARCH_BACKTRACK_FRACTION's
    own docstring for the full reasoning. This is a defense-in-depth
    backstop for the rare miss that survives even the "check every
    tick" fix above (an exceptionally slow check_fn, a stop_event
    racing the final tick, ...), not a replacement for that fix, and
    not run at all if this direction never actually scrolled (e.g. a
    duration_s of 0).

    Returns None if scroll_directions is empty (nothing to actually
    try) or if every direction's own duration_s -- including its own
    backtrack step -- was exhausted with no match -- either way, the
    caller's own on_not_found handling takes over from there, exactly
    as it already does for an ordinary, non-scrolling step that simply
    never found its target.

    Every match this returns has already been through
    _settle_scroll_search_match -- see that function's own docstring
    for why a raw, first-tick match can't just be trusted as-is:
    scroll-search is the one search mode that actively disturbs the
    screen (residual scroll-inertia/animation) while it's still
    searching, which a plain, static, non-scrolling search never has
    to account for."""
    if not scroll_directions:
        return None
    sx, sy = scroll_point
    _move_mouse(mouse, int(sx), int(sy))

    for cfg in scroll_directions:
        dx_unit, dy_unit = _SCROLL_DIRECTION_DXY.get(cfg.direction, (0, 0))
        if dx_unit == 0 and dy_unit == 0:
            continue  # an unrecognized direction string -- skip rather than scroll nowhere in a tight loop
        deadline = time.monotonic() + max(0.0, cfg.duration_s)
        ticks = 0
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                return None
            try:
                mouse.scroll(dx_unit * cfg.amount, dy_unit * cfg.amount)
            except Exception:
                pass  # a single failed scroll tick shouldn't abort the whole search
            ticks += 1
            if _interruptible_sleep(max(0.0, cfg.interval_ms / 1000.0), stop_event):
                return None
            match = check_fn()
            if match is not None:
                return _settle_scroll_search_match(match, check_fn, stop_event)

        # This direction's own forward budget is exhausted with no
        # match -- one bounded backtrack step (see
        # _SCROLL_SEARCH_BACKTRACK_FRACTION's own docstring) before
        # moving on to whatever direction comes next.
        if ticks > 0:
            backtrack_ticks = max(1, int(round(ticks * _SCROLL_SEARCH_BACKTRACK_FRACTION)))
            for _ in range(backtrack_ticks):
                if stop_event is not None and stop_event.is_set():
                    return None
                try:
                    mouse.scroll(-dx_unit * cfg.amount, -dy_unit * cfg.amount)
                except Exception:
                    pass
                if _interruptible_sleep(max(0.0, cfg.interval_ms / 1000.0), stop_event):
                    return None
            match = check_fn()
            if match is not None:
                return _settle_scroll_search_match(match, check_fn, stop_event)
    return None


class _StopPlaybackSignal(Exception):
    """Raised from _run_image_recognition_event/_run_ocr_text_event
    when that step's own on_found/on_not_found choice (see events.py's
    OUTCOME_CHOICES) resolves to "stop_fail" or "stop_success" --
    caught by play()'s own main loop to end the run cleanly at this
    exact step, distinct from every other exception that loop's own
    per-event try/except treats as a genuine playback FAILURE. Not a
    subclass of anything play() already catches for that reason --
    a deliberate, configured stop must never be misreported as an
    error the same way a real click/type failure would be."""
    def __init__(self, success: bool, message: str):
        super().__init__(message)
        self.success = success
        self.message = message


def _template_native_width(template_path) -> Optional[int]:
    """The template PNG's own, ORIGINAL width in pixels -- what
    ImageRecognitionAction's own primary_actions x/y (and move `path`
    points) were actually recorded relative to (see
    Player._run_image_recognition_action's own docstring) -- as
    opposed to whatever width the live match actually came back at,
    which can legitimately differ (see _match_scale_factor below for
    the full "why this matters"). None on any failure to read it
    (missing file, corrupt image, etc.) -- callers treat that the same
    as "couldn't determine a scale", i.e. no correction applied, which
    is exactly the unscaled behavior this whole fix is layered on top
    of, so a template read failure degrades to the OLD behavior rather
    than blocking playback outright."""
    try:
        from PIL import Image
        with Image.open(template_path) as img:
            return img.width
    except Exception:
        return None


def _ocr_region_reference_width(evt) -> Optional[int]:
    """The OCR-mode counterpart to _template_native_width above -- OCR
    has no template file of its own to measure, but evt.region ([x1,
    y1, x2, y2], absolute virtual-desktop pixels at record time -- see
    OcrTextEvent's own docstring) is the same kind of "size
    primary_actions' own x/y were originally recorded against"
    reference: the box the person selected around the target text when
    this step was recorded. None if evt.region is missing/malformed
    (e.g. the all-zero default an event predating this field would
    still have), same "no correction, fall back to the old behavior"
    convention _match_scale_factor's other caller relies on."""
    region = getattr(evt, "region", None)
    if not region or len(region) != 4:
        return None
    width = region[2] - region[0]
    return width if width > 0 else None


def _match_scale_factor(matched_width, reference_width: Optional[int]) -> float:
    """matched_width / reference_width -- how much bigger/smaller the
    live match actually came back than whatever primary_actions' own
    x/y (and move `path` points) were originally recorded against (a
    template's native width for image-mode matching, or the recorded
    region's own width for OCR -- see _template_native_width/
    _ocr_region_reference_width above). 1.0 (a pure no-op, identical to
    this whole correction never having existed) whenever it can't be
    meaningfully computed: reference_width is None/non-positive, or
    matched_width itself is falsy/non-positive (a defensive guard, not
    a case any real caller is expected to hit -- every real match
    tuple's own width is a genuine, positive measured value).

    This exists because of a real, confirmed bug (reported: "it clicks
    different places... which is why sometimes actions were not being
    performed"): image-mode matching (_match_template_multiscale, and
    the ORB/edge fallbacks) deliberately searches multiple SCALES, not
    just positions, specifically because the real, live element can
    legitimately be rendered at a different pixel size now than it was
    when its template was captured (a resized window, a display DPI or
    browser-zoom change) -- and OCR-detected text can just as
    legitimately come back a different size for the same underlying
    reasons, even with no "scale search" of its own. Without this
    correction, Player._run_image_recognition_action applied a
    recorded action's own template/region-relative x/y as a PURE
    translation (offset_x/offset_y added, nothing else) -- correct
    only when the live match happens to be at exactly the original
    size, and increasingly wrong the further a recorded click sits from
    the match's own top-left, in proportion to how different the live
    scale actually is. A click near the far edge of a target that's
    now rendered smaller than it was at record time would land PAST
    the target's real edge -- exactly the "usually fine, sometimes
    clearly missing" symptom that was reported, rather than a
    consistent, easy-to-notice failure every single time."""
    if not reference_width or reference_width <= 0 or not matched_width or matched_width <= 0:
        return 1.0
    return matched_width / reference_width


def _resolve_outcome_action(evt, matched: bool) -> str:
    """Turns evt.on_found/evt.on_not_found (whichever applies, per
    `matched`) into one of "run_primary" / "run_fallback" / "skip" --
    or raises _StopPlaybackSignal directly for the two stop choices,
    so every caller automatically gets the "the whole run ends here"
    behavior without having to check for it separately. Shared
    identically by ImageRecognitionEvent and OcrTextEvent's own
    playback methods, since both resolve to the exact same choice enum
    (see events.py's OUTCOME_CHOICES for the full menu and the
    reasoning behind each value) -- this function doesn't know or care
    which event type it was called for.

    An unrecognized choice string (e.g. a task.json hand-edited to
    something invalid, or a future version's own new choice loaded by
    an older player) falls back to the same behavior "continue" would
    produce -- never a crash over a bad string, and never silently
    stops a task the person never actually configured to stop."""
    choice = evt.on_found if matched else evt.on_not_found
    if choice == "click_static":
        return "run_fallback"
    elif choice == "skip":
        return "skip"
    elif choice == "stop_fail":
        outcome = "found" if matched else "not found"
        raise _StopPlaybackSignal(
            False, f"Task stopped: configured to stop (failed) when the target was {outcome}.")
    elif choice == "stop_success":
        outcome = "found" if matched else "not found"
        raise _StopPlaybackSignal(
            True, f"Task stopped: configured to stop (done) when the target was {outcome}.")
    # "continue", or anything unrecognized -- the original behavior.
    return "run_primary" if matched else "run_fallback"


def _find_element_position(ctx: ElementContext) -> Optional[tuple]:
    """Best-effort: re-locate an element by name/role and return its
    click point (center of bounding box). Returns None if not found or
    the accessibility layer isn't available -- caller must fall back to
    raw coordinates in that case."""
    if ctx is None or ctx.is_empty():
        return None
    try:
        import platform
        system = platform.system()
        if system == "Windows":
            import uiautomation as auto  # type: ignore
            control = None
            if ctx.automation_id:
                control = auto.ControlFromHandle(0) and auto.WindowControl(
                    searchDepth=10, AutomationId=ctx.automation_id
                )
            if control is None and ctx.element_name:
                control = auto.Control(searchDepth=10, Name=ctx.element_name)
            if control and control.Exists(0.5):
                rect = control.BoundingRectangle
                return ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
        # macOS / Linux: left as a documented extension point. Real
        # implementations would search the AX tree / AT-SPI tree for a
        # matching element the same way _find on Windows does above.
    except Exception:
        return None
    return None


def _get_foreground_window_title() -> Optional[str]:
    """Best-effort cross-platform lookup of the title of whichever
    window currently has OS input focus. Returns None -- never raises
    -- whenever this can't be determined: an unsupported platform, a
    missing optional dependency/CLI tool, or any other failure. That
    None is meaningful to every caller: it means "unknown", not "no
    window is focused", and the window-focus check below treats it as
    a reason to skip checking rather than a reason to block playback
    on something this function was never able to answer.

    Windows: GetForegroundWindow/GetWindowTextW via ctypes -- no extra
    dependency beyond what's already on every Windows install.
    macOS: NSWorkspace's frontmostApplication -- pyobjc's AppKit,
    already a transitive pywebview dependency on macOS.
    Linux: shells out to `xdotool`, matching the rest of this
    codebase's existing pattern of using small, external CLI tools
    for desktop-environment queries (see special_actions.py for
    pactl/brightnessctl used the same way) rather than a Python
    binding -- xdotool is a common, small package and there's no
    single accessibility API that works the same way across every
    Linux desktop environment the way UIAutomation/AppKit do on their
    platforms."""
    try:
        import platform
        system = platform.system()
        if system == "Windows":
            import ctypes
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return None
            buf = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value or None
        if system == "Darwin":
            from AppKit import NSWorkspace  # type: ignore
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            return app.localizedName() if app else None
        if system == "Linux":
            import subprocess
            proc = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowname"],
                capture_output=True, text=True, timeout=1,
            )
            if proc.returncode == 0:
                title = proc.stdout.strip()
                return title or None
    except Exception:
        return None
    return None


# How long to pause both before and after each REPEATED click OR key
# press (see ClickEvent.repeat_count/KeyEvent.repeat_count's own
# identical docstrings for the full feature) -- long enough that
# consecutive presses read as genuinely separate single ones to
# whatever's on the receiving end, not a risk of the OS itself
# coalescing two back-to-back clicks with no gap between them into a
# double-click the app never intended. Short enough that repeating a
# click or key several times still feels like ONE quick action, not
# an obviously paced-out sequence. Kept as one shared constant (not a
# separate one per event type) since the exact same timing concern and
# the exact same tuning applies equally to both.
_CLICK_REPEAT_PAUSE_S = 0.08


class Player:
    def __init__(self, speed: float = 1.0, prefer_semantic_target: bool = True,
                 on_step: Optional[Callable[[int, AnyEvent], None]] = None,
                 move_settle_seconds: float = 0.03,
                 min_path_step_seconds: float = 0.004,
                 verify_focus: bool = False,
                 on_focus_mismatch: Optional[Callable[[Optional[str]], None]] = None,
                 focus_poll_seconds: float = 0.5,
                 restore_window_state: bool = False,
                 on_window_drift: Optional[Callable[[int, "ElementContext", "WindowState",
                                                       Optional["WindowState"]], None]] = None):
        """
        speed: playback speed multiplier. 1.0 = original timing,
               2.0 = twice as fast, 0.5 = half speed.
        prefer_semantic_target: try element re-location before falling
               back to raw coordinates.
        on_step: optional callback fired before each event is played,
               useful for progress UIs or logging.
        move_settle_seconds: short pause after moving the mouse and
               before pressing/releasing a button. Some apps (especially
               web pages listening for mousemove/hover before allowing a
               click) don't register a click that follows a cursor warp
               too quickly. Set to 0 to disable.
        min_path_step_seconds: floor on the delay between consecutive
               points when replaying a recorded drag/movement path,
               regardless of how small the originally recorded gap was.
               Recordings can contain samples only a fraction of a
               millisecond apart (a high-poll-rate mouse, or a touchpad),
               and moving the cursor via consecutive position updates
               that fast can get coalesced by the OS before the target
               app's message loop ever sees each one as a distinct
               movement -- which is what caused drag-selected text ranges
               to sometimes not match what was originally selected. This
               floor gives each point a real chance to be processed. Set
               to 0 to disable (fastest possible replay, at the risk of
               the coalescing behavior above).
        verify_focus: before a click/drag whose recorded context
               includes a window title, confirm that window is actually
               the OS foreground window before acting on it. If it
               isn't, playback pauses (still watching stop_event, so
               Stop always works) and polls until either that window
               regains focus or Stop is requested -- rather than
               blindly clicking into whatever happens to be focused
               instead, which is how a task can end up interacting
               with the wrong application entirely if focus quietly
               moved since recording. A best-effort check: silently
               skipped for any event with no recorded window title
               (older recordings), and skipped rather than blocking
               forever if the current foreground window can't be
               determined at all on this platform (see
               _get_foreground_window_title). Off by default -- this
               changes playback's default behavior for existing users
               only if they explicitly turn it on.
        on_focus_mismatch: optional callback, called with the expected
               window title (a string) the moment a mismatch is first
               noticed (for driving a "Paused -- waiting for X" status
               in a UI), and called again with None the moment focus
               returns to the right window and playback is about to
               resume. Never called at all if verify_focus is off.
        focus_poll_seconds: how often to re-check the foreground window
               while paused waiting for it to match. Deliberately much
               coarser than _STOP_POLL_SECONDS (Stop itself still reacts
               within that finer interval -- see _wait_for_focus below)
               since re-querying the OS's foreground window is real,
               if small, system work best not done many times a second.
        restore_window_state: before the FIRST click/drag touching a
               given window in this replay, attempt to move/resize it
               and restore its minimized/maximized/normal state to
               match what was recorded (see win32_input.py/
               linux_input.py's own set_window_state) -- once per
               window per play() call, not once per event, since a
               window's state doesn't need re-fixing every time the
               same already-restored window is touched again later in
               the same task. Off by default, same reasoning as
               verify_focus above: this changes playback's default
               behavior for existing users only if they explicitly
               turn it on. Why this matters beyond just "look right":
               many apps (especially anything web-based/responsive)
               render a genuinely different layout at a different
               window size, not just a scaled one -- getting the
               window back to its recorded shape makes BOTH raw-
               coordinate replay and semantic element re-location more
               reliable, not just cosmetically closer to the original.
        on_window_drift: optional callback, called once per window the
               first time it's touched in this replay (regardless of
               whether restore_window_state is on) with
               (event_index, context, expected_state, actual_state) --
               actual_state is None if the window couldn't be found at
               all (the app may not even be running), otherwise the
               real WindowState read back *after* any restoration
               attempt, so a caller can tell "restoration fixed it"
               (actual now matches expected) from "restoration
               couldn't fully fix it" (e.g. the recorded monitor
               doesn't exist on this machine) from "nothing to
               restore, and it doesn't match" (restore_window_state is
               off). Only called when the recorded context actually
               carries a window_state (older recordings won't) AND the
               current state doesn't match closely enough (see
               _window_state_differs) -- never called for a window
               that's already correctly placed, so a long task with
               everything in order produces zero drift callbacks, not
               one per window touched.
        """
        self.speed = speed
        self.prefer_semantic_target = prefer_semantic_target
        self.on_step = on_step
        self.move_settle_seconds = move_settle_seconds
        self.min_path_step_seconds = min_path_step_seconds
        self.verify_focus = verify_focus
        self.on_focus_mismatch = on_focus_mismatch
        self.focus_poll_seconds = focus_poll_seconds
        self.restore_window_state = restore_window_state
        self.on_window_drift = on_window_drift

    def _wait_for_focus(self, ctx: Optional[ElementContext], stop_event) -> bool:
        """Returns True if playback should stop (Stop was requested
        while waiting for the right window to regain focus). A no-op
        (returns False immediately, no polling) unless verify_focus is
        on, this event actually recorded a window title to check
        against, and the foreground window can currently be
        determined at all -- see verify_focus's own docstring above
        for why each of those is a deliberate escape hatch rather than
        something to block on."""
        if not self.verify_focus or ctx is None or not ctx.window_title:
            return False
        expected = ctx.window_title.strip().lower()
        if not expected:
            return False
        mismatched = False
        while True:
            if stop_event is not None and stop_event.is_set():
                return True
            actual = _get_foreground_window_title()
            if actual is None:
                return False  # can't tell -- never block on an unknown
            actual_norm = actual.strip().lower()
            # Substring match, not exact equality: a recorded title
            # like "Untitled - Notepad" and a live one like
            # "Document1 - Notepad" should count as the same window
            # (only the document name changed), and browser tabs
            # constantly append/prepend loading indicators, unread
            # counts, etc. to an otherwise-unchanged title.
            if expected in actual_norm or actual_norm in expected:
                if mismatched and self.on_focus_mismatch:
                    self.on_focus_mismatch(None)
                return False
            if not mismatched and self.on_focus_mismatch:
                self.on_focus_mismatch(ctx.window_title)
            mismatched = True
            if _interruptible_sleep(self.focus_poll_seconds, stop_event):
                return True

    def _restore_and_check_window(self, ctx: Optional["ElementContext"], x: int, y: int,
                                   event_index: int, touched_windows: set, stop_event=None) -> None:
        """Called once per event that carries window context, before
        that event executes -- restores the target window's recorded
        position/size/state (if restore_window_state is on, and only
        the FIRST time this particular window is touched in this
        replay -- see touched_windows, a set local to this play() call,
        not persisted on self), then reports drift via
        on_window_drift if the window still doesn't match afterward.
        A complete no-op if ctx has no window_state at all (older
        recordings, or a platform/window this couldn't be determined
        for at record time) -- never fabricates an expectation that
        wasn't actually recorded.

        Confirmed necessary by a real end-to-end run: a window manager
        doesn't apply a move/resize/maximize request synchronously --
        reading state back immediately after requesting a change can
        catch the window still mid-transition, reporting drift even
        though the restoration request was correct and would have
        succeeded a moment later. Same "give it a moment to actually
        process" reasoning as _WINDOW_ACTIVATION_SETTLE_SECONDS
        elsewhere in this file, just for a different kind of window-
        manager request -- only paid when a real restore attempt
        actually reported a change (never when restore_window_state is
        off, or when the window was already correct).

        A second, more fundamental issue that same real run also
        caught: the verification check must NOT reuse the same (x, y)
        the restoration request itself used. If restoration actually
        moved the window, (x, y) -- valid for finding it at its OLD
        position -- now very possibly lands outside the window
        entirely (it just moved out from under that exact point),
        making the follow-up lookup fail and wrongly report "window
        not found" even though restoration fully succeeded. Once a
        real move/resize was requested, the verification point instead
        needs to be somewhere safely inside the window's NEW (recorded)
        bounds -- see _point_inside_window_state below -- since that's
        where the window should actually be by the time this checks.
        (x, y) remains correct for the check in every OTHER case
        (restoration off, or nothing needed changing), since then the
        window genuinely hasn't moved from wherever (x, y) already
        found it."""
        if ctx is None or ctx.window_state is None:
            return
        window_key = (ctx.app_name, ctx.window_title)
        if window_key in touched_windows:
            return
        touched_windows.add(window_key)

        check_x, check_y = x, y
        if self.restore_window_state:
            changed = _set_window_state_multiplatform(x, y, ctx.window_state)
            if changed:
                _interruptible_sleep(_WINDOW_ACTIVATION_SETTLE_SECONDS, stop_event)
                inside = _point_inside_window_state(ctx.window_state)
                if inside is not None:
                    check_x, check_y = inside

        if self.on_window_drift is None:
            return
        actual = _get_window_state_multiplatform(check_x, check_y)
        if _window_state_differs(ctx.window_state, actual):
            self.on_window_drift(event_index, ctx, ctx.window_state, actual)

    def play(self, events: List[AnyEvent], stop_event=None, pause_event=None,
              task_name: Optional[str] = None, dry_run: bool = False,
              step_event=None, task_dir=None,
              initial_variables: Optional[Dict[str, str]] = None,
              initial_list_variables: Optional[Dict[str, List[str]]] = None) -> ReplayResult:
        """stop_event: optional threading.Event. Checked before each
        event; if set, playback stops cleanly at that point (still
        running the force-release safety net below) instead of playing
        the remaining events. Used by the GUI's mid-play Stop button.

        pause_event: optional threading.Event, checked at the same
        per-event checkpoint as stop_event. While set, playback blocks
        *before* the next event starts (never mid-event -- pausing
        exactly mid-drag or mid-keystroke would be far more fragile to
        get right, and finishing whatever's already in flight before
        holding is a perfectly natural place to pause). stop_event is
        still honored while paused, so Stop can interrupt a paused
        session without needing to resume it first.

        task_name: optional, used only to name the output file if this
        task includes a screen_recording_start/stop special action
        pair (see _ScreenRecorder handling below) -- purely cosmetic,
        playback works identically without it (falls back to
        "untitled_task").

        dry_run: when True, this is a Preview session -- every event
        still fires on_step (so a progress UI can highlight "step 5 of
        20" exactly like a real run) and matched_by_element/
        matched_by_coordinates/position_mismatches are still recorded
        (a Preview is also useful for confirming semantic targets
        still resolve), but no real mouse/keyboard action is ever
        issued: no cursor movement, no click, no keystroke, nothing
        pressed or released. Recorded timing gaps are skipped entirely
        in favor of step_event below, so Preview never blocks waiting
        out a multi-second recorded pause the way a real run would.

        step_event: optional threading.Event, meaningful only when
        dry_run is True. If provided, playback waits at each step for
        the caller to set() it (typically a "Next step" button) before
        continuing -- self-clearing it immediately once seen, so the
        caller only ever has to set() it once per click. If dry_run is
        True and step_event is None, Preview instead free-runs through
        every step back-to-back with no waiting at all, useful for a
        quick "does this still make sense end-to-end" skim rather than
        a manual walkthrough. stop_event is still honored while
        waiting on step_event, same as every other wait in this
        method.

        initial_variables: optional dict of {{name}} placeholder
        values (see events.py's own CaptureTextEvent docstring for the
        feature this feeds into) to seed BEFORE playback starts --
        e.g. a value passed in from the command line (see cli.py's own
        --var flag). Copied, not mutated in place -- the caller's own
        dict is never touched, even though the local variables dict
        THIS run builds from it is freely read/written throughout
        playback exactly like any variable captured live via
        CaptureTextEvent. A seeded name is completely indistinguishable
        from a captured one once playback is under way: both are just
        entries in the same dict, and both are equally visible in the
        returned ReplayResult's own `variables` field afterward (see
        that field's own docstring) -- there's no special "this one
        came from outside" marking preserved anywhere.

        initial_list_variables: optional dict of {name: [values]} --
        the LIST-typed counterpart to initial_variables above, feeding
        a "for_each" LoopStartEvent (see that class' own docstring):
        for_each_list_variable_name names one of these keys, and the
        loop's own body runs once per element in order, with
        item_variable_name set to that element for the duration of
        each pass. Same copy-not-mutate convention as
        initial_variables. Nothing in this app currently BUILDS a list
        live during playback (there's no "append to list" step) --
        every list a run ever sees comes in through here, seeded from
        outside (see cli.py's own --var-list flag).

        task_dir: the loaded task's own folder (Path or None) --
        needed to resolve an ImageRecognitionEvent's `template` field
        (stored relative to the task folder, e.g.
        "image_recognition/step_0007.png" -- see that event's own
        docstring in events.py) into a real file to load and match
        against. None is a graceful degradation, not an error: a task
        loaded from somewhere this isn't known (or an older call site
        not yet updated to pass it) simply can't attempt image
        matching for such a step and falls straight through to that
        step's own fallback_actions instead, at their raw absolute
        coordinates -- exactly the same "still do something useful
        rather than nothing" fallback behavior a low match score
        during a real search produces."""
        try:
            from pynput.mouse import Controller as MouseController, Button
            from pynput.keyboard import Controller as KeyboardController, Key
        except ImportError as e:
            raise ImportError(
                "pynput is required for playback. Install with: pip install pynput"
            ) from e

        ensure_dpi_awareness()

        mouse = MouseController()
        keyboard = KeyboardController()

        result = ReplayResult(total_events=len(events), matched_by_element=0,
                               matched_by_coordinates=0, failed=0, errors=[])

        # Scoped to THIS play() call only, never an instance attribute
        # -- a single Player object is reused across multiple separate
        # play() calls (Queue running several tasks back to back,
        # repeated single-task Play, ...), and a captured variable from
        # one run has no business leaking into a later, unrelated one.
        # Written by CaptureTextEvent's own dispatch below, read by
        # TypedTextEvent's own {{name}} substitution just below that --
        # see events.py's own CaptureTextEvent docstring and this
        # module's own _substitute_variables for the full feature.
        # dict(...) -- a real COPY of initial_variables (see this
        # method's own docstring), never the caller's own dict object
        # itself -- this run freely reads/writes it throughout
        # playback, and the caller's own dict must stay exactly what
        # it was, for their own later use (e.g. reusing the same seed
        # dict across several separate play() calls).
        variables: Dict[str, str] = dict(initial_variables) if initial_variables else {}

        # Same per-call scoping/copy-not-mutate reasoning as variables
        # above -- the LIST-typed counterpart, feeding a "for_each"
        # LoopStartEvent (see that class' own docstring). A DEEP copy
        # (dict of NEW lists, not just a new outer dict wrapping the
        # SAME inner list objects) -- see this method's own docstring
        # for initial_list_variables: nothing in this app appends to a
        # list live during playback today, but a shallow copy would
        # still leave the caller's own inner lists exposed to
        # mutation by anything that ever does, in the future, without
        # anyone having to remember to fix this copy to go deeper
        # then.
        list_variables: Dict[str, List[str]] = (
            {k: list(v) for k, v in initial_list_variables.items()}
            if initial_list_variables else {})

        # Same per-call scoping as variables above, for the same
        # reason -- also read by IfEvent/ElseIfEvent's own
        # "last_search_found"/"last_search_not_found" Condition kinds
        # (see events.py's own Condition docstring). None until the
        # FIRST ImageRecognitionEvent/OcrTextEvent in this run actually
        # executes -- a condition checking this before any search has
        # happened evaluates to False for BOTH "found" and "not found"
        # (see _evaluate_condition's own handling), not an error, since
        # neither is really true yet. Updated right after each such
        # step's own dispatch below, reading the SAME found/fallback
        # outcome ReplayResult.image_recognition_outcomes/
        # ocr_text_outcomes already track per-event-index for the UI
        # (see those fields' own docstrings) -- no separate/duplicate
        # tracking invented for this.
        last_search_found: Optional[bool] = None

        # Same per-call scoping as variables/last_search_found above,
        # for the same reason. Keys are a LoopStartEvent's own event
        # index (i in the loop below) -- present in this dict means
        # "this loop is currently active, with this many iterations
        # completed so far"; ABSENT means "not currently active"
        # (either never entered yet, or just exited). Deliberately
        # deleted (see this dict's own use below) the moment a loop
        # exits, not just left at some final count -- an OUTER loop
        # repeating this SAME LoopStartEvent again later must start a
        # completely fresh count, not resume from wherever the
        # PREVIOUS pass through it left off.
        loop_iteration_counts: Dict[int, int] = {}

        # Safety net: every key/button this call presses is tracked here
        # and removed when its matching release is played. Whatever is
        # still outstanding when the loop ends -- however that happens,
        # including an exception or the recording simply being missing a
        # release event -- gets force-released in the finally block
        # below, so playback can never leave a real key or mouse button
        # physically stuck down. This was a real, reported bug: an older
        # recording (saved before a fix to the recording side) that had
        # a dangling, release-less Ctrl/Alt press at its tail left those
        # modifiers stuck held after playback finished, corrupting
        # whatever the user typed afterward.
        pressed_keys = set()
        pressed_buttons = set()

        # Only ever holds a recorder between a screen_recording_start
        # and its matching stop -- see the SpecialActionEvent branch
        # below. save_edit_task's validate_special_action_sequence
        # check guarantees a well-formed task has starts/stops paired
        # up, but playback doesn't re-trust that blindly: the finally
        # block below force-stops (and keeps, rather than discards) any
        # recording still active when the loop ends for *any* reason
        # (Stop button, an exception, or a malformed/hand-edited task
        # file) -- same "never leave real state stuck" principle as
        # pressed_keys/pressed_buttons above, just for a recording
        # process instead of a physical key.
        active_screen_recorder: Optional[_ScreenRecorder] = None

        # Tracks the position the cursor was last deliberately parked
        # and *settled* at (see move_settle_seconds above). A plain
        # click is recorded as two separate ClickEvents -- press, then
        # release, both at the same (x, y) -- and previously each one
        # re-ran the full settle sleep independently, so every single
        # click paid the settle cost twice (once before the press,
        # again before the release) for a cursor that never actually
        # moved in between. That's pure, cumulative added latency with
        # no benefit -- the whole point of settling is to give a page
        # time to notice the cursor *arrived* somewhere new, which
        # isn't in question for the release half of a click that's
        # already sitting there. Skipping the sleep when the target
        # position matches this tracker removes exactly that redundant
        # wait while still fully honoring it whenever the cursor is
        # actually moving somewhere new.
        last_settled_pos: Optional[tuple] = None

        def _settle_if_needed(pos: tuple):
            nonlocal last_settled_pos
            if self.move_settle_seconds > 0 and pos != last_settled_pos:
                _interruptible_sleep(self.move_settle_seconds, stop_event)
            last_settled_pos = pos

        # Which (app_name, window_title) pairs have already had their
        # window state restored/checked this play() call -- see
        # _restore_and_check_window's own docstring for why this is
        # per-call, function-local state, not persisted on self (a
        # window only needs fixing/checking the first time it's
        # touched in a given replay, not once per event that touches
        # it again later).
        touched_windows: set = set()

        last_t = 0.0
        try:
            i = 0
            while i < len(events):
                evt = events[i]
                # Default: advance by one, exactly like the old `for
                # i, evt in enumerate(events):` loop this replaced did
                # for every event that isn't an IF-family marker.
                # Overridden below (before dry_run's own early-continue
                # and the natural end of this loop body) when evt is
                # an IfEvent whose own condition is false, or an
                # ElseIfEvent/ElseEvent reached via natural fall-
                # through -- see events.py's own IfEvent docstring and
                # this module's own _resolve_if_chain_jump/
                # _find_matching_end_if for the full control-flow
                # feature. This is what makes an index-based while loop
                # necessary here at all: a `for`/`enumerate` loop can't
                # be made to skip forward like this by changing its own
                # loop variable mid-iteration.
                next_i = i + 1
                if stop_event is not None and stop_event.is_set():
                    break
                while pause_event is not None and pause_event.is_set():
                    if stop_event is not None and stop_event.is_set():
                        break
                    time.sleep(0.05)
                if stop_event is not None and stop_event.is_set():
                    break
                if self.on_step:
                    # variables passed as a COPY -- see this dict's own
                    # comment above for why it's never handed out as
                    # the live object itself: a caller could otherwise
                    # mutate playback's own working state just by
                    # holding onto what looks like a read-only snapshot.
                    self.on_step(i, evt, dict(variables))

                if isinstance(evt, IfEvent):
                    if not _evaluate_condition(evt.condition, variables, last_search_found):
                        next_i = _resolve_if_chain_jump(events, i, variables, last_search_found)
                elif isinstance(evt, (ElseIfEvent, ElseEvent)):
                    # Only reached here via NATURAL fall-through -- see
                    # both classes' own docstrings for why: an earlier
                    # false IfEvent/ElseIfEvent in this SAME chain
                    # would already have jumped PAST this marker
                    # entirely via _resolve_if_chain_jump above, never
                    # landing execution on it directly the way this
                    # branch is reached.
                    next_i = _find_matching_end_if(events, i)
                # EndIfEvent: pure no-op marker, next_i already i + 1.

                elif isinstance(evt, LoopStartEvent):
                    # See LoopStartEvent's own docstring for the full
                    # feature (all three "kind"s, index_variable_name,
                    # and the max_iterations safety cap). A fresh
                    # entry into this SAME LoopStartEvent (not a jump-
                    # back from its own LoopEndEvent below) always
                    # starts counting from zero -- see
                    # loop_iteration_counts' own comment above for why
                    # an outer loop repeating this one again later
                    # must never resume a stale count.
                    loop_key = i
                    if loop_key not in loop_iteration_counts:
                        loop_iteration_counts[loop_key] = 0
                    iterations_so_far = loop_iteration_counts[loop_key]
                    safety_cap = max(1, evt.max_iterations)

                    if iterations_so_far >= safety_cap:
                        should_run_body = False
                    elif evt.kind == "count":
                        should_run_body = iterations_so_far < max(0, evt.count)
                    elif evt.kind == "for_each":
                        # A list variable that was never actually
                        # seeded (see this class' own docstring) reads
                        # as an empty list here -- zero passes, not an
                        # error, matching the same "presence, not
                        # truthiness" graceful-degradation convention
                        # every other variable-reading path in this
                        # module already follows.
                        the_list = list_variables.get(evt.for_each_list_variable_name, [])
                        should_run_body = iterations_so_far < len(the_list)
                        if should_run_body and evt.item_variable_name:
                            variables[evt.item_variable_name] = the_list[iterations_so_far]
                    else:  # "while"
                        should_run_body = _evaluate_condition(evt.condition, variables, last_search_found)

                    if should_run_body and evt.index_variable_name:
                        # 1-based -- "this is pass 1/2/3", not
                        # 0/1/2, matching how a person naturally
                        # counts passes rather than array offsets.
                        variables[evt.index_variable_name] = str(iterations_so_far + 1)

                    if not should_run_body:
                        del loop_iteration_counts[loop_key]
                        next_i = _find_matching_loop_end(events, i) + 1
                    # else: run the body normally -- next_i stays i + 1.

                elif isinstance(evt, LoopEndEvent):
                    # One more iteration of the body just finished --
                    # jump BACK to the matching LoopStartEvent to
                    # decide (via the dispatch above) whether another
                    # one should run.
                    start_index = _find_matching_loop_start(events, i)
                    if start_index is not None:
                        loop_iteration_counts[start_index] = loop_iteration_counts.get(start_index, 0) + 1
                        next_i = start_index
                    # else: malformed -- no matching LoopStartEvent at
                    # all (never something this app's own insertion
                    # logic produces) -- next_i stays i + 1, just
                    # stepping past this stray marker rather than
                    # looping forever or raising.

                elif isinstance(evt, CaptureTextEvent):
                    # Deliberately OUTSIDE the "if dry_run: skip real
                    # actions" block below, unlike every actual mouse/
                    # keyboard/Screen-IR action -- reading a screen
                    # region is purely read-only (no click, no
                    # keystroke, nothing that could have an unwanted
                    # side effect the way a REAL action might), so
                    # there's no reason for a Preview to skip it. This
                    # matters beyond just
                    # "showing an accurate captured value": if a LATER
                    # conditional block branches on this SAME variable
                    # (see events.py's own Condition docstring), a
                    # Preview that never actually captured it would
                    # silently take whatever branch an EMPTY string
                    # happens to satisfy, regardless of what's
                    # genuinely on screen -- a real, misleading
                    # divergence between what Preview shows and what
                    # a live run would actually do. No stop_event
                    # check needed -- unlike an ImageRecognitionEvent/
                    # OcrTextEvent search, this is a single, immediate
                    # read, not a polling loop, so there's nothing
                    # multi-second to interrupt mid-step the way those
                    # have. A read that finds nothing (region blank,
                    # tesseract missing, capture failed) is stored as
                    # an empty string, not skipped entirely -- so a
                    # LATER {{name}} reference to it still resolves to
                    # "" via _substitute_variables rather than leaving
                    # the variable undefined and the placeholder
                    # unexpanded.
                    if evt.variable_name:
                        value = _capture_region_text(
                            evt.region, optimize_for_ui_text=evt.optimize_for_ui_text)
                        variables[evt.variable_name] = value if value is not None else ""

                if dry_run:
                    # Preview: no real timing, no real OS action --
                    # see dry_run's own docstring above. Manual
                    # step-through when step_event is given, otherwise
                    # a fast, unthrottled skim through every step.
                    #
                    # This wait happens BEFORE dispatching to a search
                    # (ImageRecognitionEvent/OcrTextEvent) below --
                    # confirmed as a real, serious bug otherwise: the
                    # search used to run immediately, in the
                    # background, the INSTANT this step's own on_step
                    # callback reported "paused" -- meaning the debug
                    # session was already doing real, potentially
                    # multi-second work for a step the person hadn't
                    # actually asked to run yet, while the UI showed
                    # them sitting at a clean pause. Waiting HERE first
                    # means nothing for this step actually happens
                    # until the person genuinely steps/continues past
                    # it.
                    if step_event is not None:
                        while not step_event.is_set():
                            if stop_event is not None and stop_event.is_set():
                                break
                            time.sleep(0.05)
                        if stop_event is not None and stop_event.is_set():
                            break
                        step_event.clear()

                if isinstance(evt, ImageRecognitionEvent):
                    # Deliberately reachable for BOTH dry_run (after
                    # the step-wait above) and a real run -- same exact
                    # reasoning as CaptureTextEvent's own identical
                    # placement above: the SEARCH itself is read-only
                    # (see _run_image_recognition_event's own dry_run
                    # parameter docstring for the full "why", including
                    # the confirmed bug this fixes for conditional
                    # branching on last_search_found in a Preview/
                    # debugger session). Only the method's own INTERNAL
                    # logic distinguishes dry_run from a real run
                    # (skipping delays/history/actual mouse-keyboard
                    # actions) -- this call site itself is identical
                    # either way.
                    #
                    # Own try/except here, deliberately -- this branch
                    # sits in the OUTER while loop's own try block
                    # (which only has a finally:, no except of its
                    # own; see this method's own further down), NOT
                    # the separate, INNER try/except around the
                    # ClickEvent/WaitEvent/etc. dispatch chain below --
                    # without this, a _StopPlaybackSignal raised here
                    # (a real, confirmed bug, caught by actually
                    # running the test suite rather than assumed safe)
                    # propagated straight out of play() entirely
                    # instead of ending the run cleanly the way every
                    # other "stop the task" outcome already does.
                    try:
                        self._run_image_recognition_event(
                            evt, task_dir, mouse, keyboard, stop_event, result, i, dry_run=dry_run)
                        # Read back, not tracked separately -- see
                        # last_search_found's own docstring above (near
                        # its declaration) for why this reuses
                        # ReplayResult's own existing outcome dict
                        # rather than a second, duplicate mechanism.
                        last_search_found = (result.image_recognition_outcomes.get(i) == "found")
                    except _StopPlaybackSignal as stop_signal:
                        result.stopped_early = True
                        result.stopped_early_success = stop_signal.success
                        result.stop_message = stop_signal.message
                        break
                    except Exception as e:
                        result.failed += 1
                        result.errors.append(f"event[{i}] ({evt.type}): {e}")

                elif isinstance(evt, OcrTextEvent):
                    # Same reasoning (including the own try/except) as
                    # ImageRecognitionEvent's own identical placement
                    # immediately above.
                    try:
                        self._run_ocr_text_event(evt, task_dir, mouse, keyboard, stop_event, result, i,
                                                  dry_run=dry_run)
                        last_search_found = (result.ocr_text_outcomes.get(i) == "found")
                    except _StopPlaybackSignal as stop_signal:
                        result.stopped_early = True
                        result.stopped_early_success = stop_signal.success
                        result.stop_message = stop_signal.message
                        break
                    except Exception as e:
                        result.failed += 1
                        result.errors.append(f"event[{i}] ({evt.type}): {e}")

                if dry_run:
                    last_t = evt.t
                    i = next_i
                    continue

                gap = max(0.0, (evt.t - last_t) / max(self.speed, 0.001))
                if gap > 0 and _interruptible_sleep(gap, stop_event):
                    break
                # Default: this event is instantaneous, so its "end" is just
                # its start. DragEvent and TypedTextEvent override this below
                # to their actual last-sample/last-keystroke time -- using
                # evt.t (the *start* time) here for those would double-count
                # the real time already spent pacing through the drag/typing,
                # throwing off every gap calculated after them.
                last_t = evt.t

                try:
                    if isinstance(evt, ClickEvent):
                        if self._wait_for_focus(evt.context, stop_event):
                            break
                        # Window position/size restoration + drift
                        # detection happens before element/coordinate
                        # resolution below, deliberately: getting the
                        # window back to its recorded shape FIRST makes
                        # both of those more reliable, not just
                        # cosmetically closer to the original -- see
                        # restore_window_state's own docstring on why
                        # (many apps render a genuinely different
                        # layout at a different window size).
                        #
                        # Known limitation: this looks the window up
                        # by the RECORDED click position (evt.x/evt.y),
                        # which only finds it if the window hasn't
                        # already moved away from that spot by the
                        # time this runs -- the exact case this
                        # exists to help with is also the one case a
                        # point-based lookup can't fully cover (a
                        # window that already drifted far enough away
                        # that its recorded position now lands on
                        # something else, or nothing, entirely). A
                        # title/class-based window search that doesn't
                        # depend on position at all would close this
                        # gap; not yet built.
                        self._restore_and_check_window(evt.context, evt.x, evt.y, i,
                                                         touched_windows, stop_event)
                        pos = None
                        if self.prefer_semantic_target and evt.context:
                            pos = _find_element_position(evt.context)
                        if pos:
                            result.matched_by_element += 1
                        else:
                            pos = (evt.x, evt.y)
                            result.matched_by_coordinates += 1
                        _move_mouse(mouse, pos[0], pos[1])
                        _settle_if_needed(pos)
                        actual = mouse.position
                        if abs(actual[0] - pos[0]) > 2 or abs(actual[1] - pos[1]) > 2:
                            result.position_mismatches += 1
                            result.errors.append(
                                f"event[{i}]: asked for cursor at {pos}, OS reports "
                                f"{actual} -- likely a DPI-scaling mismatch, see README"
                            )
                        btn = {"left": Button.left, "right": Button.right,
                               "middle": Button.middle}.get(evt.button, Button.left)
                        if evt.pressed:
                            mouse.press(btn)
                            pressed_buttons.add(btn)
                            # Repeats the WHOLE press-then-release pair,
                            # not just this press alone -- see events.py's
                            # own ClickEvent.repeat_count docstring for
                            # the full "why". Only engages when the VERY
                            # NEXT event is genuinely this same click's
                            # own matching release (same button,
                            # pressed=False) -- anything else (repeat_count
                            # set on a press with no real release right
                            # after it, however that happened) is left
                            # completely alone, matching this event's own
                            # pre-existing behavior exactly, rather than
                            # guessing at what "repeating" would even mean
                            # without a real pair to repeat.
                            if evt.repeat_count > 0 and i + 1 < len(events):
                                next_evt = events[i + 1]
                                if (isinstance(next_evt, ClickEvent) and not next_evt.pressed
                                        and next_evt.button == evt.button):
                                    mouse.release(btn)
                                    pressed_buttons.discard(btn)
                                    for _ in range(evt.repeat_count):
                                        if stop_event is not None and stop_event.is_set():
                                            break
                                        if _interruptible_sleep(_CLICK_REPEAT_PAUSE_S, stop_event):
                                            break
                                        _move_mouse(mouse, pos[0], pos[1])
                                        mouse.press(btn)
                                        pressed_buttons.add(btn)
                                        if _interruptible_sleep(_CLICK_REPEAT_PAUSE_S, stop_event):
                                            # Still release even when
                                            # interrupted mid-repeat --
                                            # never leave a real button
                                            # held down on the way out.
                                            mouse.release(btn)
                                            pressed_buttons.discard(btn)
                                            break
                                        mouse.release(btn)
                                        pressed_buttons.discard(btn)
                                    # events[i + 1] (the original matching
                                    # release) has already been fully
                                    # accounted for above -- skip it,
                                    # don't dispatch it again as its own
                                    # separate step right after this one.
                                    next_i = i + 2
                        else:
                            mouse.release(btn)
                            pressed_buttons.discard(btn)

                    elif isinstance(evt, DragEvent):
                        if self._wait_for_focus(evt.start_context, stop_event):
                            break
                        self._restore_and_check_window(
                            evt.start_context, evt.start_x, evt.start_y, i,
                            touched_windows, stop_event)
                        start_pos = None
                        if self.prefer_semantic_target and evt.start_context:
                            start_pos = _find_element_position(evt.start_context)
                        if start_pos:
                            result.matched_by_element += 1
                        else:
                            start_pos = (evt.start_x, evt.start_y)
                            result.matched_by_coordinates += 1

                        end_pos = None
                        if self.prefer_semantic_target and evt.end_context:
                            end_pos = _find_element_position(evt.end_context)
                        if end_pos:
                            result.matched_by_element += 1
                        else:
                            end_pos = (evt.end_x, evt.end_y)
                            result.matched_by_coordinates += 1

                        btn = {"left": Button.left, "right": Button.right,
                               "middle": Button.middle}.get(evt.button, Button.left)
                        _move_mouse(mouse, start_pos[0], start_pos[1])
                        _settle_if_needed(start_pos)
                        mouse.press(btn)
                        pressed_buttons.add(btn)

                        if len(evt.path) >= 2:
                            # Replay the actual recorded curve, not just its
                            # endpoints. If semantic targeting moved the start
                            # (e.g. the window shifted since recording), shift
                            # every path point by the same offset so the shape
                            # of the motion is preserved relative to the
                            # resolved start position, rather than replaying
                            # raw historical pixel coordinates that might now
                            # point somewhere else entirely.
                            offset_x = start_pos[0] - evt.start_x
                            offset_y = start_pos[1] - evt.start_y
                            path_t0 = evt.path[0][0]
                            prev_t = path_t0
                            interrupted = False
                            for sample_t, px, py in evt.path[1:]:
                                if stop_event is not None and stop_event.is_set():
                                    interrupted = True
                                    break
                                step_gap = max(0.0, (sample_t - prev_t) / max(self.speed, 0.001))
                                step_gap = max(step_gap, self.min_path_step_seconds)
                                if step_gap > 0 and _interruptible_sleep(step_gap, stop_event):
                                    interrupted = True
                                    break
                                _move_mouse(mouse, int(px + offset_x), int(py + offset_y))
                                prev_t = sample_t
                            # Guarantee we land exactly on the resolved end
                            # position even if the last path sample and the
                            # recorded release coordinates differ slightly.
                            # Skipped on interruption: the button release
                            # right below is about to end the drag wherever
                            # the pointer actually is when Stop was pressed,
                            # not warp it to the recorded endpoint first.
                            if not interrupted:
                                _move_mouse(mouse, end_pos[0], end_pos[1])
                            last_t = evt.path[-1][0]
                        else:
                            # No recorded path (older recording, or a backend
                            # that couldn't sample intermediate movement) --
                            # fall back to a straight-line interpolation.
                            steps = 8
                            for step_i in range(1, steps + 1):
                                if stop_event is not None and stop_event.is_set():
                                    break
                                _move_mouse(
                                    mouse,
                                    start_pos[0] + (end_pos[0] - start_pos[0]) * step_i // steps,
                                    start_pos[1] + (end_pos[1] - start_pos[1]) * step_i // steps,
                                )
                                if _interruptible_sleep(0.01, stop_event):
                                    break

                        _settle_if_needed(mouse.position)
                        # Always release the button we pressed to start this
                        # drag, even if the drag itself was cut short by
                        # Stop -- otherwise it's left physically held down
                        # until the force-release safety net at the very
                        # end of playback.
                        mouse.release(btn)
                        pressed_buttons.discard(btn)

                    elif isinstance(evt, MoveEvent):
                        # No button, no click matching -- just walk the
                        # pointer through the recorded samples with the same
                        # per-sample pacing a drag path uses, so idle mouse
                        # movement reproduces exactly, not just clicks.
                        prev_t = evt.path[0][0]
                        _move_mouse(mouse, int(evt.path[0][1]), int(evt.path[0][2]))
                        for sample_t, px, py in evt.path[1:]:
                            if stop_event is not None and stop_event.is_set():
                                break
                            step_gap = max(0.0, (sample_t - prev_t) / max(self.speed, 0.001))
                            step_gap = max(step_gap, self.min_path_step_seconds)
                            if step_gap > 0 and _interruptible_sleep(step_gap, stop_event):
                                break
                            _move_mouse(mouse, int(px), int(py))
                            prev_t = sample_t
                        last_t = evt.path[-1][0]
                        last_settled_pos = mouse.position

                    elif isinstance(evt, ScrollEvent):
                        # A single discrete wheel/trackpad tick -- see
                        # events.py's own ScrollEvent docstring. Simple
                        # by design: one real mouse.scroll() call at
                        # this tick's resolved position, no movement
                        # path, no timing loop, no interpolation.
                        if self._wait_for_focus(evt.context, stop_event):
                            break
                        self._restore_and_check_window(
                            evt.context, evt.x, evt.y, i,
                            touched_windows, stop_event)
                        pos = None
                        if self.prefer_semantic_target and evt.context:
                            pos = _find_element_position(evt.context)
                        if pos:
                            result.matched_by_element += 1
                        else:
                            pos = (evt.x, evt.y)
                            result.matched_by_coordinates += 1
                        _move_mouse(mouse, pos[0], pos[1])
                        _settle_if_needed(pos)
                        # dx/dy are replayed exactly as recorded --
                        # pynput.mouse.Controller.scroll() uses the same
                        # sign convention pynput's Listener reports them
                        # in, so no conversion is needed either
                        # direction. How far this actually scrolls on
                        # screen still depends on the OS's own scroll-
                        # speed setting on THIS machine, which may not
                        # match the recording machine's -- see the
                        # Record section's own info banner
                        # (webui/index.html) for the user-facing
                        # explanation of this.
                        mouse.scroll(evt.dx, evt.dy)
                        last_t = evt.t

                    elif isinstance(evt, TypedTextEvent):
                        # Substituted BEFORE the char_times length check
                        # below, not after -- a text with an actual
                        # {{name}} placeholder almost never comes out
                        # the same length once substituted, so this
                        # naturally (and correctly) falls through to
                        # the whole-string-at-once branch for it;
                        # ordinary text with no placeholder at all
                        # (the vast majority) returns unchanged from
                        # this call and keeps its exact original
                        # per-keystroke rhythm exactly as before this
                        # feature existed. See this module's own
                        # _substitute_variables docstring.
                        typed_text = _substitute_variables(evt.text, variables)
                        if evt.char_times and len(evt.char_times) == len(typed_text):
                            # Reproduce the exact original typing rhythm:
                            # sleep the real recorded gap between each
                            # keystroke instead of typing the whole run
                            # instantly (which is what a plain keyboard.type()
                            # call would do).
                            prev_char_t = evt.char_times[0]
                            for ch, char_t in zip(typed_text, evt.char_times):
                                if stop_event is not None and stop_event.is_set():
                                    break
                                step_gap = max(0.0, (char_t - prev_char_t) / max(self.speed, 0.001))
                                if step_gap > 0 and _interruptible_sleep(step_gap, stop_event):
                                    break
                                keyboard.type(ch)
                                prev_char_t = char_t
                            last_t = evt.char_times[-1]
                        else:
                            # Older recording with no per-character timing,
                            # OR a {{name}} placeholder changed the text's
                            # own length from what char_times was recorded
                            # against -- either way, type the whole
                            # (substituted) string at once.
                            keyboard.type(typed_text)

                    elif isinstance(evt, KeyEvent):
                        if _VENDOR_KEYCODE_RE.match(evt.key):
                            result.skipped_unplayable += 1
                            i = next_i
                            continue
                        key = _resolve_key(evt.key, Key)
                        if evt.pressed:
                            keyboard.press(key)
                            pressed_keys.add(key)
                            # Repeats the WHOLE press-then-release pair,
                            # not just this press alone -- see events.py's
                            # own KeyEvent.repeat_count docstring (same
                            # feature, same reasoning, as ClickEvent's
                            # own identical field) for the full "why".
                            if evt.repeat_count > 0 and i + 1 < len(events):
                                next_evt = events[i + 1]
                                if (isinstance(next_evt, KeyEvent) and not next_evt.pressed
                                        and next_evt.key == evt.key):
                                    keyboard.release(key)
                                    pressed_keys.discard(key)
                                    for _ in range(evt.repeat_count):
                                        if stop_event is not None and stop_event.is_set():
                                            break
                                        if _interruptible_sleep(_CLICK_REPEAT_PAUSE_S, stop_event):
                                            break
                                        keyboard.press(key)
                                        pressed_keys.add(key)
                                        if _interruptible_sleep(_CLICK_REPEAT_PAUSE_S, stop_event):
                                            # Still release even when
                                            # interrupted mid-repeat --
                                            # never leave a real key
                                            # held down on the way out.
                                            keyboard.release(key)
                                            pressed_keys.discard(key)
                                            break
                                        keyboard.release(key)
                                        pressed_keys.discard(key)
                                    # events[i + 1] (the original matching
                                    # release) has already been fully
                                    # accounted for above -- skip it,
                                    # don't dispatch it again as its own
                                    # separate step right after this one.
                                    next_i = i + 2
                        else:
                            keyboard.release(key)
                            pressed_keys.discard(key)

                    elif isinstance(evt, SpecialActionEvent):
                        if evt.action_id == "screen_recording_start":
                            fixed_duration = _matching_stop_gap(events, i)
                            active_screen_recorder, error = self._start_play_recording(
                                evt.params, task_name, fixed_duration_seconds=fixed_duration)
                            if active_screen_recorder is None:
                                raise RuntimeError(error or "screen recording failed to start")
                        elif evt.action_id == "screen_recording_stop":
                            if active_screen_recorder is None:
                                # Shouldn't happen for a task that passed
                                # validate_special_action_sequence at
                                # save time, but a hand-edited/corrupted
                                # task file could still reach here.
                                raise RuntimeError(
                                    "Stop Screen Recording reached with no recording active.")
                            ok, error = active_screen_recorder.stop()
                            active_screen_recorder = None
                            if not ok:
                                raise RuntimeError(error or "screen recording failed to save")
                        else:
                            # Never fatal to the rest of the run -- a
                            # single unsupported/failed system action
                            # (no WMI-controllable display, pactl
                            # missing, etc.) is recorded as a failed
                            # step, same as any other event's exception
                            # below, rather than raising and aborting
                            # everything after it. See special_actions.py
                            # for what each action_id actually does per
                            # platform.
                            ok, error = _run_special_action(evt.action_id, evt.value, evt.params)
                            if not ok:
                                raise RuntimeError(error or "special action failed")

                    elif isinstance(evt, WaitEvent):
                        # Plain, unconditional sleep -- nothing to
                        # match/click/type, no outcome to resolve, no
                        # counters to update. Always produced/consumed
                        # in a fixed pair with an adjacent Screen IR/
                        # OCR step (see WaitEvent's own docstring) but
                        # that relationship is purely positional in
                        # task.events -- there's nothing special about
                        # THIS step's own playback versus a standalone
                        # one; it just happens to usually have a
                        # Screen IR/OCR step for a neighbor.
                        if evt.duration_ms > 0:
                            _interruptible_sleep(evt.duration_ms / 1000.0, stop_event)

                except _StopPlaybackSignal as stop_signal:
                    # A deliberate, configured stop (see events.py's
                    # OUTCOME_CHOICES) -- not a failure this loop's own
                    # generic except below should count/report as one.
                    # Ends the run cleanly, right here, same as if
                    # stop_event had just been set -- the outer
                    # finally: block below still runs its own release-
                    # anything-still-pressed safety net regardless.
                    result.stopped_early = True
                    result.stopped_early_success = stop_signal.success
                    result.stop_message = stop_signal.message
                    break

                except Exception as e:
                    result.failed += 1
                    result.errors.append(f"event[{i}] ({evt.type}): {e}")

                i = next_i
        finally:
            # Guaranteed, regardless of how the loop above ended: release
            # anything still marked as pressed. Losing track of one
            # button/key release is a far smaller problem than leaving a
            # real key stuck down system-wide after this function returns.
            for btn in pressed_buttons:
                try:
                    mouse.release(btn)
                    result.force_released.append(f"mouse:{btn}")
                except Exception:
                    pass
            for key in pressed_keys:
                try:
                    keyboard.release(key)
                    result.force_released.append(f"key:{key}")
                except Exception:
                    pass
            # Same principle as the key/button release above, for a
            # recording process instead of a physical key: whatever
            # happened -- Stop pressed mid-recording, an exception, a
            # malformed task -- an active recording gets force-stopped
            # (and its footage kept, not discarded) rather than leaving
            # ffmpeg running forever in the background after this
            # function has already returned.
            if active_screen_recorder is not None:
                try:
                    active_screen_recorder.stop()
                except Exception:
                    pass

        # Set once, right before returning -- the FINAL state of this
        # run's own variables dict (see ReplayResult.variables' own
        # docstring for the full "why" and what it contains).
        result.variables = variables
        result.list_variables = list_variables
        return result

    def _run_primary_actions_on_every_occurrence(self, evt, mouse, keyboard,
                                                  stop_event, search_fn,
                                                  reference_width: Optional[int] = None) -> None:
        """match_mode == "all"'s own core loop -- see events.py's own
        match_mode docstring for the full feature and the "why
        re-search after each action, instead of acting through a list
        computed once up front" reasoning. search_fn is a zero-
        argument callable returning a list of (x, y, w, h, score)
        matches in reading order, closing over whichever search
        mechanism actually applies (image template matching vs. OCR
        text) -- kept generic here so this one loop serves both
        _run_image_recognition_event and _run_ocr_text_event's own
        "all" branches identically, rather than duplicating it once
        per event type.

        Always acts on matches[0] -- the single, reading-order-first
        occurrence -- then re-searches from scratch before the next
        iteration: a genuinely correct action (a delete button
        removing its own row) shifts everything after it up, so
        yesterday's 3rd-from-top match could be a completely different
        element by the time a stale, pre-computed loop got around to
        it.

        Capped at _MAX_ALL_OCCURRENCES_ITERATIONS -- the necessary
        safety net for the flip side of that same design: an action
        that DOESN'T change what was just matched (a non-destructive
        click, a hover) would otherwise find the exact same first
        occurrence forever, with nothing to naturally end the loop.

        reference_width: the width (in pixels) primary_actions' own
        x/y were originally recorded against -- the template's own
        native width for image-mode matching, or the recorded region's
        own width for OCR (see _run_image_recognition_event/
        _run_ocr_text_event's own "best"-mode branches, which apply
        this exact same correction; this is the "all"-mode counterpart
        of that same fix). None (the default) preserves the old,
        unscaled behavior exactly, for any caller that genuinely has
        no such reference. Recomputed fresh each iteration from
        THIS occurrence's own matched width (matches[0][2]) divided by
        reference_width, rather than reused across iterations, since
        match_mode=="all" can plausibly find differently-sized
        occurrences of the same target one after another (e.g. a list
        row that's visually highlighted/enlarged only while hovered)."""
        for _ in range(_MAX_ALL_OCCURRENCES_ITERATIONS):
            if stop_event is not None and stop_event.is_set():
                return
            matches = search_fn()
            if not matches:
                return
            match_x, match_y, match_w, _h, _score = matches[0]
            scale = _match_scale_factor(match_w, reference_width)
            actions = sorted(evt.primary_actions, key=lambda a: a.order)
            for action in actions:
                if stop_event is not None and stop_event.is_set():
                    return
                self._run_image_recognition_action(action, match_x, match_y, mouse, keyboard, stop_event,
                                                    scale=scale)

    def _run_image_recognition_event(self, evt: "ImageRecognitionEvent", task_dir,
                                      mouse, keyboard, stop_event, result: "ReplayResult",
                                      event_index: int, dry_run: bool = False) -> None:
        """Runs one Screen IR step: search the live screen for the
        recorded template, then resolve evt.on_found/evt.on_not_found
        (see events.py's OUTCOME_CHOICES) into what actually happens
        next -- run evt.primary_actions at (matched top-left + each
        action's own crop-relative offset), run evt.fallback_actions
        at their raw absolute coordinates, skip this step's actions
        entirely, or stop the whole run outright (see
        _resolve_outcome_action and _StopPlaybackSignal). "continue"
        on both branches (every step's own default, and the only
        behavior that ever existed before this menu did) reproduces
        exactly the original, unconditional "try recognition, else
        static coordinates" behavior vision_macro_prototype's own
        player.py established.

        evt.delay_before_ms/delay_after_ms (Step 7, the final step,
        both modes -- see events.py's own docstring) bookend
        everything else this method does: delay_before_ms sleeps right
        here, before the search below even starts; delay_after_ms
        sleeps right before every return below that represents this
        step genuinely finishing on its own (a "skip" outcome, or a
        primary/fallback action list that ran to completion) --
        deliberately NOT applied when stop_event interrupts partway
        through (mid-search or mid-action-list) or when
        _resolve_outcome_action raises _StopPlaybackSignal (the whole
        task is ending right there; nothing is left to wait for).

        The found/not-found OUTCOME itself (image_recognition_
        outcomes[event_index], "found" or "fallback") is recorded
        regardless of which action choice was actually configured --
        even a "skip" or "stop" step still genuinely found (or didn't
        find) its target, and that fact is worth surfacing in the UI
        (see webui_app.py's own use of this) independent of what was
        done about it.

        Never raises past its own boundary for a search/match failure
        specifically (that's the expected "fell back" path, not an
        error) -- only a failure actually issuing the mouse action
        itself, or a deliberate _StopPlaybackSignal, propagates up to
        play()'s own per-event try/except.

        dry_run: same "no real timing, no real OS action" meaning as
        play()'s own parameter (see that method's own docstring) --
        but, like CaptureTextEvent's own dry_run treatment (see
        play()'s own dispatch comment for that event type), the
        SEARCH itself is genuinely read-only and still runs for real
        here even when dry_run is True: no click, no keystroke, no
        side effect, so there's no reason to fake it. This matters
        beyond just "Preview shows an accurate found/not-found" --
        without it, a LATER conditional branching on last_search_found
        (see events.py's own Condition docstring) would silently
        always take whatever branch a never-updated default satisfies,
        regardless of what's genuinely on screen, exactly the same
        real, confirmed bug CaptureTextEvent itself had before that
        fix. Only the ACTUAL primary_actions/fallback_actions
        (mouse/keyboard) and both delay fields are skipped when
        dry_run is True -- outcome resolution (found/not-found,
        skip/run_primary/run_fallback/stop, including a genuine
        _StopPlaybackSignal for a "stop the task" outcome) still
        happens normally, so a Preview/debugger session correctly
        shows a task stopping exactly where a real run would. Match-
        score history (see match_history.py) is also skipped in
        dry_run -- a Preview/debug run's own attempts shouldn't
        pollute the confidence-over-time trend a real run's own
        history is meant to reflect."""
        if not dry_run and evt.delay_before_ms > 0:
            if _interruptible_sleep(evt.delay_before_ms / 1000.0, stop_event):
                return

        match = None
        matches_list: List[tuple] = []
        if task_dir is not None:
            template_path = Path(task_dir) / evt.template
            if template_path.is_file():
                if evt.match_mode != "best":
                    # "nth"/"all" -- never combined with scroll_point,
                    # see events.py's own match_mode docstring for why;
                    # a plain, non-scrolling multi-occurrence search
                    # regardless of whether scroll_point also happens
                    # to be set on this event.
                    matches_list = _find_image_recognition_matches(
                        template_path, evt.confidence, evt.timeout_ms,
                        evt.poll_interval_ms, stop_event, grayscale=evt.grayscale,
                        try_wide_dpi_range=evt.try_wide_dpi_range,
                        try_rotation_tolerance=evt.try_rotation_tolerance)
                elif evt.scroll_point is not None:
                    # "Scroll x/y until found" REPLACES the ordinary
                    # search entirely for this step -- see events.py's
                    # own scroll_point docstring: timeout_ms/
                    # poll_interval_ms below simply aren't consulted
                    # at all in this branch, since scroll_directions'
                    # own per-direction duration_s is now the real
                    # timing budget. check_fn here is built by
                    # _build_scroll_search_image_check_fn, NOT a
                    # direct _find_image_recognition_match call --
                    # see that factory's own docstring for the two-
                    # tier quick/full check this implements, and why
                    # its own ORB fallback is unconditional here
                    # (rather than gated on evt.try_feature_matching_
                    # fallback the way the ordinary, non-scroll search
                    # just below gates it) specifically for this
                    # scroll-search path.
                    match = _run_scroll_search(
                        evt.scroll_point, evt.scroll_directions, mouse,
                        _build_scroll_search_image_check_fn(
                            template_path, evt.confidence, stop_event, grayscale=evt.grayscale,
                            try_wide_dpi_range=evt.try_wide_dpi_range,
                            try_rotation_tolerance=evt.try_rotation_tolerance,
                            try_edge_matching_fallback=evt.try_edge_matching_fallback),
                        stop_event)
                else:
                    template_paths = [template_path] + (
                        [Path(task_dir) / t for t in evt.extra_templates]
                        if evt.extra_templates else [])

                    # See ImageRecognitionEvent.remember_location's own
                    # docstring for the full feature -- same
                    # "match_mode == best, no scroll_point" scoping
                    # extra_templates itself already uses just below,
                    # for the same reason: a known-location fast path
                    # doesn't compose cleanly with "find the Nth
                    # occurrence" or "scroll until found", which are
                    # fundamentally different search strategies, not
                    # just a different starting point for the same
                    # one. A cheap first attempt ONLY -- if it finds
                    # nothing, falls straight through to the SAME
                    # full-screen search this step has always done,
                    # completely unchanged, just below.
                    if evt.remember_location:
                        # known_location, once learned, is always
                        # already absolute pixels (set from a real
                        # match position at runtime -- see below); only
                        # the recorded evt.region can be in "relative"
                        # (percentage) form, so that's the one that
                        # needs resolving against the CURRENT screen
                        # size -- see events.py's own resolve_event_region.
                        known_region = evt.known_location or _events.resolve_event_region(evt)
                        if known_region and len(known_region) == 4:
                            near_timeout = min(evt.timeout_ms,
                                                _IR_KNOWN_LOCATION_SEARCH_TIMEOUT_MS)
                            match = _find_image_recognition_match_near_region(
                                template_paths, known_region, evt.confidence,
                                near_timeout, evt.poll_interval_ms, stop_event,
                                grayscale=evt.grayscale,
                                try_wide_dpi_range=evt.try_wide_dpi_range,
                                try_rotation_tolerance=evt.try_rotation_tolerance)

                    if match is None and not (stop_event is not None and stop_event.is_set()):
                        # extra_templates ("try image A, then B, then C")
                        # only applies here -- match_mode == "best" and no
                        # scroll_point, same "not combined with the other
                        # two search-shape features" scoping as
                        # events.py's own extra_templates docstring
                        # explains. Empty by default on every event that
                        # predates this feature, so this is a genuine no-op
                        # (falls straight to the single-template path,
                        # unchanged) for every already-recorded task.
                        if evt.extra_templates:
                            extra_paths = [Path(task_dir) / t for t in evt.extra_templates]
                            # try_feature_matching_fallback is deliberately
                            # NOT threaded through here -- see
                            # _match_orb_features's own docstring; ORB
                            # fallback is only implemented for the single-
                            # template search path below, not "try image
                            # A, then B, then C's own multi-template one.
                            # A person combining both settings still gets
                            # extra_templates' own full behavior, just
                            # without the ORB last-resort on top of it.
                            match = _find_image_recognition_match_multi_template(
                                [template_path] + extra_paths, evt.confidence, evt.timeout_ms,
                                evt.poll_interval_ms, stop_event,
                                relaxed_confidence_delta=evt.relaxed_confidence_delta,
                                grayscale=evt.grayscale, try_wide_dpi_range=evt.try_wide_dpi_range,
                                try_rotation_tolerance=evt.try_rotation_tolerance)
                        else:
                            match = _find_image_recognition_match(
                                template_path, evt.confidence, evt.timeout_ms,
                                evt.poll_interval_ms, stop_event,
                                relaxed_confidence_delta=evt.relaxed_confidence_delta,
                                grayscale=evt.grayscale, try_wide_dpi_range=evt.try_wide_dpi_range,
                                try_rotation_tolerance=evt.try_rotation_tolerance,
                                try_feature_matching_fallback=evt.try_feature_matching_fallback,
                                try_edge_matching_fallback=evt.try_edge_matching_fallback)

                        # Learn from a successful FULL-SCREEN find, in
                        # memory only for this run -- gated on BOTH
                        # remember_location and auto_learn_location
                        # (see that field's own docstring for why
                        # these are separate toggles) -- and never
                        # written back to the task file on disk (see
                        # known_location's own docstring). Only
                        # overwrites known_location when the position
                        # actually changed -- a match at exactly the
                        # same spot the narrowed search already tried
                        # (and missed on, due to a confidence/margin
                        # edge case rather than a real move) doesn't
                        # need "updating" to the same value.
                        if evt.remember_location and evt.auto_learn_location and match is not None:
                            new_location = [match[0], match[1], match[2], match[3]]
                            if new_location != (evt.known_location or _events.resolve_event_region(evt)):
                                evt.known_location = new_location

        if stop_event is not None and stop_event.is_set():
            return

        if evt.match_mode == "nth":
            matched = len(matches_list) >= evt.match_index
            if matched:
                match = matches_list[evt.match_index - 1]
        elif evt.match_mode == "all":
            matched = len(matches_list) > 0
        else:
            matched = match is not None
        if matched:
            result.matched_by_image += 1
            result.image_recognition_outcomes[event_index] = "found"
        else:
            result.matched_by_image_fallback += 1
            result.image_recognition_outcomes[event_index] = "fallback"

        # Match-score history -- see match_history.py's own module
        # docstring for the full "why playback only" scoping.
        # match_mode == "all" is deliberately skipped: there's no
        # single match/score to log for it (matches_list is a list of
        # independent occurrences, not one candidate), and forcing
        # that shape into this same per-step trend line would be
        # misleading rather than just incomplete. task_dir is None
        # only for a Player() exercised directly with no real task
        # folder at all (common in this file's own unit tests) --
        # nowhere meaningful to write history in that case either.
        if not dry_run and task_dir is not None and evt.match_mode != "all":
            _match_history.record_match_score(
                task_dir, event_index, found=matched,
                score=(match[4] if match is not None else None))

        outcome_action = _resolve_outcome_action(evt, matched)  # may raise _StopPlaybackSignal
        if outcome_action == "skip":
            if not dry_run and evt.delay_after_ms > 0:
                _interruptible_sleep(evt.delay_after_ms / 1000.0, stop_event)
            return
        elif outcome_action == "run_primary":
            if dry_run:
                pass  # found -- but no real mouse/keyboard action in a dry run
            elif evt.match_mode == "all":
                self._run_primary_actions_on_every_occurrence(
                    evt, mouse, keyboard, stop_event,
                    search_fn=lambda: _find_image_recognition_matches(
                        Path(task_dir) / evt.template, evt.confidence,
                        evt.timeout_ms, evt.poll_interval_ms, stop_event,
                        grayscale=evt.grayscale, try_wide_dpi_range=evt.try_wide_dpi_range,
                        try_rotation_tolerance=evt.try_rotation_tolerance),
                    reference_width=_template_native_width(Path(task_dir) / evt.template))
                if stop_event is not None and stop_event.is_set():
                    return
            else:
                match_x, match_y, match_w, _h, _score = match
                # Confirmed real bug (reported: "it clicks different
                # places... which is why sometimes actions were not
                # being performed"): primary_actions' own x/y are
                # recorded relative to the template's own NATIVE pixel
                # size (see _run_image_recognition_action's own
                # docstring), but the live match can legitimately be
                # found at a different SCALE than that native size --
                # _match_template_multiscale (and the ORB/edge
                # fallbacks) deliberately search multiple scales
                # specifically because the real, on-screen element can
                # legitimately be rendered larger/smaller now (a
                # resized window, a display DPI/zoom change) than it
                # was when the template was captured. Without this
                # correction, a recorded click near the far edge of a
                # template that's now rendered smaller lands PAST the
                # real element's own edge -- proportionally further off
                # the larger the recorded offset and the bigger the
                # scale difference, exactly the "usually fine, sometimes
                # clearly wrong" symptom that was reported, rather than
                # a consistent, easy-to-notice failure. match_w (the
                # ACTUAL matched width, already reflecting whatever
                # scale won the search) versus the template's own
                # native width is what actually tells us that ratio --
                # see _match_scale_factor/_template_native_width below.
                # task_dir is guaranteed not None here: the search
                # above that could have produced a non-None `match` in
                # the first place only ever runs inside its own
                # `if task_dir is not None:` gate further up.
                scale = _match_scale_factor(match_w, _template_native_width(Path(task_dir) / evt.template))
                actions = sorted(evt.primary_actions, key=lambda a: a.order)
                for action in actions:
                    if stop_event is not None and stop_event.is_set():
                        return
                    self._run_image_recognition_action(action, match_x, match_y, mouse, keyboard, stop_event,
                                                        scale=scale)
        else:  # "run_fallback"
            if not dry_run:
                actions = sorted(evt.fallback_actions, key=lambda a: a.order)
                for action in actions:
                    if stop_event is not None and stop_event.is_set():
                        return
                    self._run_image_recognition_action(action, 0, 0, mouse, keyboard, stop_event)

        if not dry_run and evt.delay_after_ms > 0:
            _interruptible_sleep(evt.delay_after_ms / 1000.0, stop_event)

    def _run_ocr_text_event(self, evt: "OcrTextEvent", task_dir, mouse, keyboard, stop_event,
                             result: "ReplayResult", event_index: int, dry_run: bool = False) -> None:
        """Runs one OCR Text step: search the live screen for
        evt.target_text (see ocr.py's own fuzzy text matching), then
        resolves evt.on_found/evt.on_not_found exactly the same way
        _run_image_recognition_event does -- see that method's own
        docstring, which applies here identically (including the
        found/not-found outcome always being recorded regardless of
        which action choice was configured).

        evt.is_wait_only (both action lists empty -- see that
        property's own docstring) no longer short-circuits this
        method before the outcome menu is even consulted the way it
        used to: on_found/on_not_found can now be meaningfully set
        even with empty action lists -- e.g. "wait for this text, and
        once it appears, stop the task as done" (on_found=
        "stop_success" with both lists empty) is a genuinely new,
        useful combination this composes naturally into, not a
        contradiction to guard against. With the default "continue"
        choice on both branches, an is_wait_only step behaves exactly
        as it always did (empty action lists mean "run_primary"/
        "run_fallback" both do nothing).

        No task_dir parameter (unlike _run_image_recognition_event) --
        OCR has no per-step template file on disk to look up; the
        target text is the event's own data, not a path into the
        task's own folder.

        evt.delay_before_ms/delay_after_ms -- same feature, same exact
        placement/semantics as _run_image_recognition_event's own
        identical fields; see that method's own docstring.

        evt.relaxed_confidence_delta/match_mode/match_index -- same
        features, same exact semantics as
        _run_image_recognition_event's own identical fields; see that
        method's own docstring and events.py's own field docstrings.

        dry_run: same meaning, same exact scoping as
        _run_image_recognition_event's own identical parameter -- see
        that method's own docstring for the full "why" (the fixed,
        confirmed bug this closes: without it, a Preview/debugger
        session never actually searched, so a conditional branching on
        last_search_found for an OCR step was just as silently wrong
        as the image-recognition case was)."""
        if not dry_run and evt.delay_before_ms > 0:
            if _interruptible_sleep(evt.delay_before_ms / 1000.0, stop_event):
                return

        match = None
        matches_list: List[tuple] = []
        if evt.match_mode != "best":
            # "nth"/"all" -- never combined with scroll_point, see
            # events.py's own match_mode docstring for why.
            matches_list = _find_ocr_text_matches(
                evt.target_text, evt.confidence, evt.timeout_ms, evt.poll_interval_ms, stop_event,
                optimize_for_ui_text=evt.optimize_for_ui_text)
        elif evt.scroll_point is not None:
            # Same "scroll replaces the ordinary search entirely"
            # reasoning as _run_image_recognition_event's own
            # identical branch -- see that method's own comment.
            match = _run_scroll_search(
                evt.scroll_point, evt.scroll_directions, mouse,
                lambda: _find_ocr_text_match(evt.target_text, evt.confidence, 1, 1, stop_event,
                                              optimize_for_ui_text=evt.optimize_for_ui_text),
                stop_event)
        else:
            match = _find_ocr_text_match(
                evt.target_text, evt.confidence, evt.timeout_ms, evt.poll_interval_ms, stop_event,
                relaxed_confidence_delta=evt.relaxed_confidence_delta,
                optimize_for_ui_text=evt.optimize_for_ui_text)

        if stop_event is not None and stop_event.is_set():
            return

        if evt.match_mode == "nth":
            matched = len(matches_list) >= evt.match_index
            if matched:
                match = matches_list[evt.match_index - 1]
        elif evt.match_mode == "all":
            matched = len(matches_list) > 0
        else:
            matched = match is not None
        if matched:
            result.matched_by_ocr_text += 1
            result.ocr_text_outcomes[event_index] = "found"
        else:
            result.matched_by_ocr_text_fallback += 1
            result.ocr_text_outcomes[event_index] = "fallback"

        # Match-score history -- same scoping as
        # _run_image_recognition_event's own identical block (see
        # that method's own comment): playback only, match_mode=="all"
        # skipped, task_dir may legitimately be None in tests.
        if not dry_run and task_dir is not None and evt.match_mode != "all":
            _match_history.record_match_score(
                task_dir, event_index, found=matched,
                score=(match[4] if match is not None else None))

        outcome_action = _resolve_outcome_action(evt, matched)  # may raise _StopPlaybackSignal
        if outcome_action == "skip":
            if not dry_run and evt.delay_after_ms > 0:
                _interruptible_sleep(evt.delay_after_ms / 1000.0, stop_event)
            return
        elif outcome_action == "run_primary":
            if dry_run:
                pass  # found -- but no real mouse/keyboard action in a dry run
            elif evt.match_mode == "all":
                self._run_primary_actions_on_every_occurrence(
                    evt, mouse, keyboard, stop_event,
                    search_fn=lambda: _find_ocr_text_matches(
                        evt.target_text, evt.confidence, evt.timeout_ms, evt.poll_interval_ms, stop_event,
                        optimize_for_ui_text=evt.optimize_for_ui_text),
                    reference_width=_ocr_region_reference_width(evt))
                if stop_event is not None and stop_event.is_set():
                    return
            else:
                match_x, match_y, match_w, _h, _score = match
                # Same real, confirmed scaling bug as
                # _run_image_recognition_event's own identical branch
                # (see that method's own comment for the full "why") --
                # OCR has no template file of its own to compare
                # against, but evt.region is the same kind of "size
                # primary_actions' own x/y were originally recorded
                # against" reference: the box the person selected
                # around the target text at record time. If that same
                # text is now rendered at a different size live (a
                # display DPI/zoom change, a differently-sized window)
                # the found text's own bounding box (match_w) comes
                # back a different width than evt.region's own width,
                # and a recorded click needs the same proportional
                # correction image-mode's own template-width comparison
                # already gets.
                scale = _match_scale_factor(match_w, _ocr_region_reference_width(evt))
                actions = sorted(evt.primary_actions, key=lambda a: a.order)
                for action in actions:
                    if stop_event is not None and stop_event.is_set():
                        return
                    self._run_image_recognition_action(action, match_x, match_y, mouse, keyboard, stop_event,
                                                        scale=scale)
        else:  # "run_fallback"
            if not dry_run:
                actions = sorted(evt.fallback_actions, key=lambda a: a.order)
                for action in actions:
                    if stop_event is not None and stop_event.is_set():
                        return
                    self._run_image_recognition_action(action, 0, 0, mouse, keyboard, stop_event)

        if not dry_run and evt.delay_after_ms > 0:
            _interruptible_sleep(evt.delay_after_ms / 1000.0, stop_event)

    def _run_image_recognition_action(self, action, offset_x: int, offset_y: int,
                                       mouse, keyboard, stop_event, scale: float = 1.0) -> None:
        """Replays one ImageRecognitionAction. offset_x/offset_y is
        (match_x, match_y) for a primary_actions entry (its own x/y --
        and, for a "move", every sample in its own path -- are crop-
        relative, so the matched region's own top-left has to be added
        back in) or (0, 0) for a fallback_actions entry (already
        absolute -- see events.py's own ImageRecognitionAction/
        ImageRecognitionEvent docstrings for why the two lists don't
        need the same treatment here). Meaningless for -- and ignored
        by -- "type"/"wait"/"key", which have no spatial position at
        all.

        scale: 1.0 (the default, and this parameter's own only-ever-
        existed-before behavior for every caller that doesn't pass it)
        applies action.x/action.y -- and every "move" path sample --
        completely unscaled, exactly as before this parameter existed.
        A primary_actions entry's own x/y are recorded relative to the
        template/region's NATIVE pixel size at record time, but the
        live match this offset_x/offset_y actually came from can
        legitimately be found at a genuinely different size (a resized
        window, a display DPI/browser-zoom change) -- see
        _match_scale_factor's own docstring for the full "why", and
        _run_image_recognition_event/_run_ocr_text_event for where this
        is actually computed and passed in. Deliberately NOT applied to
        offset_x/offset_y themselves (those are already the match's own
        real, absolute top-left -- correct as-is) or to a
        fallback_actions call (offset (0, 0), already-absolute
        coordinates with no template/region of their own to have scaled
        relative to in the first place; every fallback_actions call
        site simply omits this parameter, leaving it at its own no-op
        default).

        A "move" glides through its own path (see
        ImageRecognitionAction.effective_move_path -- a real multi-
        sample run for anything captured by the current Screen IR
        window, or a single-sample fallback for older, single-point-
        only data) with the exact same per-sample pacing convention
        play()'s own MoveEvent/DragEvent replay already uses
        (self.speed, self.min_path_step_seconds) -- see that branch's
        own comment -- rather than just teleporting to an end point,
        so a hover/glide gesture captured in the Screen IR window
        reproduces with the same realistic motion a real recording's
        own MoveEvent already gets.

        "type"/"wait"/"key" are the Screen IR/OCR window's own Phase
        ACTIONS kinds (see events.py's own ImageRecognitionAction
        docstring for the fuller "why these exist, tied to the
        recognition outcome" reasoning): "type" runs the exact
        recorded string through keyboard.type() (a single, fixed
        string with no per-character timing data to reproduce, unlike
        a real TypedTextEvent -- this is a deliberately simpler
        "type this known string" action, not a full keystroke-by-
        keystroke recording); "wait" is a plain, explicit sleep;
        "key" presses (and releases, in reverse order) every part of
        action.key_combo -- e.g. "ctrl+a" presses ctrl then a, then
        releases a then ctrl -- reusing the exact same _resolve_key
        lookup the main KeyEvent replay path already uses, since
        key_combo is stored in that same pynput-style naming
        convention already (see that field's own docstring for why:
        so there's exactly one key-name-to-pynput-Key mapping in this
        app, not two)."""
        from pynput.mouse import Button

        if action.kind == "type":
            if action.realistic_typing:
                # See ImageRecognitionAction.realistic_typing's own
                # docstring for the "why": one call to keyboard.type()
                # per character, not a single call for the whole
                # string, with a small delay between -- specifically
                # to give a target with debounced validation/
                # autocomplete logic a real chance to react to each
                # keystroke individually, rather than seeing the whole
                # string materialize in a single event the way a paste
                # would. 40ms is fast enough that even a long typed
                # message doesn't feel sluggish, while still being
                # slow enough for that kind of per-keystroke reaction
                # to keep up.
                for ch in action.text:
                    keyboard.type(ch)
                    if _interruptible_sleep(_REALISTIC_TYPING_DELAY_S, stop_event):
                        return
            else:
                keyboard.type(action.text)
            return

        if action.kind == "wait":
            _interruptible_sleep(max(0.0, action.duration_ms / 1000.0), stop_event)
            return

        if action.kind == "key":
            from pynput.keyboard import Key
            parts = [p for p in action.key_combo.split("+") if p]
            if not parts:
                return
            resolved = [_resolve_key(p, Key) for p in parts]
            pressed = []
            try:
                for k in resolved:
                    keyboard.press(k)
                    pressed.append(k)
            finally:
                # Each release is independently guarded -- confirmed
                # as a real, not just theoretical, gap: without this,
                # one release() call raising (a real possibility --
                # e.g. transient OS-level input contention) would abort
                # this whole loop via the exception propagating out,
                # meaning every remaining key in `pressed` after the
                # one that failed would NEVER get its own release
                # attempted at all. For a combo holding multiple
                # modifiers (ctrl+alt+shift+..., say), that's not a
                # cosmetic miss -- it's exactly the mechanism by which
                # a modifier key can end up genuinely stuck down at the
                # OS level, corrupting every subsequent keystroke
                # system-wide (reported directly: "keyboard stops
                # working, can't even interrupt") until the person
                # manually taps that physical key themselves. Trying
                # every release regardless of whether an earlier one
                # failed is the only way this loop can actually
                # guarantee it attempted to let go of everything it
                # pressed.
                for k in reversed(pressed):
                    try:
                        keyboard.release(k)
                    except Exception:
                        pass
            return

        if action.kind == "move":
            path = action.effective_move_path()
            prev_t = path[0][0]
            _move_mouse(mouse, int(round(path[0][1] * scale)) + offset_x, int(round(path[0][2] * scale)) + offset_y)
            for sample_t, px, py in path[1:]:
                if stop_event is not None and stop_event.is_set():
                    return
                step_gap = max(0.0, (sample_t - prev_t) / max(self.speed, 0.001))
                step_gap = max(step_gap, self.min_path_step_seconds)
                if step_gap > 0 and _interruptible_sleep(step_gap, stop_event):
                    return
                _move_mouse(mouse, int(round(px * scale)) + offset_x, int(round(py * scale)) + offset_y)
                prev_t = sample_t
            return

        x = int(round(action.x * scale)) + offset_x
        y = int(round(action.y * scale)) + offset_y
        _move_mouse(mouse, x, y)
        if self.move_settle_seconds > 0:
            _interruptible_sleep(self.move_settle_seconds, stop_event)
        btn = {"left": Button.left, "right": Button.right,
               "middle": Button.middle}.get(action.button, Button.left)
        mouse.click(btn)

    def _start_play_recording(self, params: Optional[dict], task_name: Optional[str],
                               fixed_duration_seconds: Optional[float] = None):
        """Starts a screen recording for a screen_recording_start special
        action -- settings come from `params` (framerate/quality/audio,
        mirroring the Record screen's own options; see
        insert_special_action in webui_app.py for how they're set),
        falling back to this app's usual defaults for anything missing
        (an older/hand-edited task with no params at all still works,
        just with default settings). Output goes to PLAY_RECORDINGS_DIR,
        not RECORDINGS_DIR -- see paths.py for why. Returns
        (ScreenRecorder | None, error_message).

        The output filename is based on params["recordingName"] (the
        "Name of Recording" field set when this special action was
        inserted in Edit Task) when one was given, falling back to the
        task's own name otherwise -- exactly the same fallback an older
        task recorded before that field existed, or one with the field
        left blank, already needs.
        """
        from .screen_recorder import find_ffmpeg
        if find_ffmpeg() is None:
            return None, "ffmpeg was not found on PATH -- screen recording can't run without it."

        params = params or {}
        framerate = int(params.get("framerate") or _SR_DEFAULT_FRAMERATE)
        quality_index = int(params.get("qualityIndex")
                             if params.get("qualityIndex") is not None else _SR_DEFAULT_QUALITY_INDEX)
        audio_mode = params.get("audioMode") or "none"
        mic_device_index = params.get("micDeviceIndex")

        out_dir = _ensure_play_recordings_dir()
        recording_name = (params.get("recordingName") or "").strip()
        safe_name = re.sub(r"[^\w\- ]", "_", recording_name or task_name or "untitled_task").strip() \
            or "untitled_task"
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        base = out_dir / f"{safe_name}_{timestamp}"

        recorder = _ScreenRecorder(
            video_tmp_path=base.with_name(base.name + "_video_tmp.mp4"),
            audio_tmp_path=base.with_name(base.name + "_audio_tmp.wav"),
            final_path=base.with_name(base.name + ".mp4"),
            framerate=framerate, crf=_sr_crf_for_quality_index(quality_index),
            audio_mode=audio_mode, mic_device_index=mic_device_index,
        )
        ok, message = recorder.start()
        if not ok:
            return None, message
        # A small ".json" sidecar next to the eventual recording,
        # written up front (not after stop(), when the final duration/
        # size are known) so the Screen Recording section's own detail
        # display (item 5) still has something to show even for a
        # recording still in progress, or one that got force-stopped
        # mid-way -- read_recording_metadata below tolerates a missing
        # file entirely (an older recording made before this existed),
        # so this is purely additive.
        try:
            meta = {
                "recordingName": (params.get("recordingName") or "").strip() or None,
                "taskName": task_name,
                "audioMode": audio_mode,
                "framerate": framerate,
                "qualityIndex": quality_index,
                "fixedDurationSeconds": fixed_duration_seconds,
                "startedAt": datetime.now().isoformat(),
            }
            recorder.final_path.with_suffix(".json").write_text(json.dumps(meta, indent=2))
        except OSError:
            pass  # metadata is a nice-to-have -- never blocks the actual recording
        return recorder, message  # message may be a non-fatal warning (e.g. no internal audio device)


def _matching_stop_gap(events: list, start_idx: int) -> Optional[float]:
    """Seconds between a screen_recording_start at start_idx and its
    matching screen_recording_stop, if (and only if) that Stop sits
    IMMEDIATELY next to it in `events` with nothing between them --
    exactly what insert_screen_recording_with_duration's own atomic
    start+stop insert produces (see webui_app.py), and the same
    "structural, not a stored flag" inference webui_app.py's own
    _recording_info_dict uses for Edit Task's display. Used here purely
    to record this recording's own metadata sidecar (see
    Player._start_play_recording) with its configured fixed duration
    when it has one -- playback timing itself doesn't need this at all
    (the ordinary gap-before-event gap between these two events is
    what already makes the recording actually run that long). None if
    there's no immediately-adjacent Stop (an action-bounded recording,
    or a malformed task with no Stop at all)."""
    if start_idx + 1 >= len(events):
        return None
    nxt = events[start_idx + 1]
    if isinstance(nxt, SpecialActionEvent) and nxt.action_id == "screen_recording_stop":
        return round(nxt.t - events[start_idx].t, 3)
    return None


def _resolve_key(name: str, Key):
    if len(name) == 1:
        return name
    return getattr(Key, name, name)
