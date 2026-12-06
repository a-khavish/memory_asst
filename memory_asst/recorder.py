"""
Recorder: captures live mouse and keyboard input into a list of Events.

Uses pynput for the actual OS hooks (cross-platform mouse/keyboard
listeners), and memory_asst.context for *optional* semantic enrichment
(most systems won't have this available -- see context.py -- so nothing
here depends on it working).

Mouse-wheel/trackpad scroll input is captured directly via
pynput.mouse.Listener's own on_scroll callback (_on_scroll below),
wired into the SAME Listener instance as on_click/on_move -- not a
separate listener, thread, or code path. Each OS-reported scroll tick
becomes one ScrollEvent (see events.py), appended to self._events in
chronological order right alongside clicks/drags/moves/keys, so replay
sees scroll interleaved with everything else exactly as it happened.

Earlier versions of this project captured scroll differently (a
middle-click-drag autoscroll gesture, then a keyboard-arrow-tap
scheme) after finding raw wheel events reported inconsistently across
devices/drivers/platforms. This version intentionally returns to
direct wheel capture; see the Record section's own info banner
(webui/index.html) for what that means for the person recording --
in short, replay accuracy depends on both machines sharing the same
OS-level scroll-speed setting, and a physical wheel mouse gives more
consistent results than a trackpad.

Typed-character collapsing: pynput reports individual key press/release
events. Recorder collapses consecutive printable-character presses into
a single TypedTextEvent (so "typed 'Q3 Revenue'" is one event, not 20),
while non-printable keys (Enter, Tab, Ctrl, arrows, F-keys) stay as
individual KeyEvents and also flush any pending typed-text run.

Guided recording flow (Recorder.record_session):
  1. A countdown (default 10s) gives you time to switch to the target
     window -- recording is NOT active yet during this countdown.
  2. Press Ctrl+Alt+Shift+R (the default start hotkey; see hotkeys.py --
     fully customizable) to actually begin capturing. A start sound plays.
  3. While recording, a live counter is printed so you can visually
     confirm clicks/gestures/keys are actually being captured.
  4. Press Ctrl+Alt+Shift+T (the default stop hotkey) to stop. A stop
     sound plays. The hotkey's own keystrokes are stripped from the
     saved recording.
"""

from __future__ import annotations

import sys
import time
import threading
from typing import List, Optional, Union

from .events import ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent, ElementContext
from .context import get_context_at, accessibility_available, is_own_window_at, is_own_window_focused
from .platform_setup import ensure_dpi_awareness
from . import sound as _sound
from . import hotkeys as _hotkeys

AnyEvent = Union[ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent]

# Replaces a *removed* delay with this small fixed gap rather than
# zero -- some target apps don't register two actions that arrive with
# literally no gap between them as distinct events. Only ever shortens
# a gap that's larger than this; a naturally-quick action (already
# under the floor) is left exactly as recorded, never artificially
# slowed down to match it.
_DELAY_COMPRESSION_FLOOR = 0.05


def _event_own_duration_end(evt: AnyEvent) -> float:
    """The timestamp an event actually finishes at -- same concept used
    for gap math elsewhere in the app (see gui_helpers._event_end_time
    and Player.play()'s own 'last_t' handling): a drag/move's real end
    is its path's last sample, a typed run's is its last keystroke, not
    just their own starting .t."""
    path = getattr(evt, "path", None)
    if path:
        return path[-1][0]
    char_times = getattr(evt, "char_times", None)
    if char_times:
        return char_times[-1]
    return evt.t


def normalize_event_timings(events: List[AnyEvent], keep_click_delays: bool = True,
                             keep_keyboard_delays: bool = True, keep_other_delays: bool = True) -> None:
    """Mutates events' .t (and, where relevant, .path/.char_times)
    fields in place, collapsing whichever kinds of inter-action pauses
    the corresponding "Record delays..." checkbox left unchecked down
    to a small fixed floor instead of the natural gap that was actually
    captured.

    keep_click_delays and keep_keyboard_delays each independently
    collapse just the gap immediately before a click-family event
    (Click/Drag) or a keyboard-family event (Key/TypedText)
    respectively, leaving every other gap's timing untouched.
    Collapsing a keyboard action's delay also flattens that
    TypedTextEvent's own internal keystroke-by-keystroke rhythm
    (char_times) to the same fixed rate, for the same underlying
    reason -- there's no natural pacing left to preserve once the
    surrounding pause itself isn't being preserved either.

    keep_other_delays covers every OTHER event type's own gap --
    Scroll/Move, and, notably, Screen IR/OCR/special-action/WaitEvent
    steps (see events.py's own ImageRecognitionEvent/OcrTextEvent/
    SpecialActionEvent/WaitEvent). This one didn't always exist: an
    earlier version of this function only had the two checkboxes
    above, on the reasoning that between clicks and keyboard actions,
    "every event that has a meaningful delay before it" was already
    covered -- true at the time, but no longer, once Screen IR/OCR
    steps (and WaitEvent) became things a person could insert mid-
    recording. A real, reported case this addresses directly: staying
    idle for tens of real seconds between finishing one Screen IR
    step's own actions and launching the freeze-and-select flow again
    for the next one -- with keep_other_delays off, that idle stretch
    no longer becomes a real, unwanted pause on every future playback
    of the task; with it on (the default, preserving this function's
    own original behavior for anyone who hasn't touched this new
    option), the recording continues to capture real elapsed time
    exactly as it always has.

    Deliberately float-SECONDS precision throughout (matching every
    event's own .t field elsewhere in this app) -- not milliseconds,
    despite this option being ABOUT millisecond-precision delays (see
    events.py's own WaitEvent docstring for that feature): a Python
    float already represents sub-millisecond differences exactly
    enough for this app's own needs, so introducing a second,
    separate integer-milliseconds code path here would be a real unit-
    conversion risk for zero actual precision gain -- the display
    layer (gui_helpers.py's own format_duration_seconds_or_ms) is
    what decides whether a person SEES "10.0s" or "763ms" for a given
    duration; the underlying math computing that duration doesn't lose
    anything by staying in seconds internally.

    Applied once, after recording stops (see Recorder.stop() callers in
    webui_app.py) rather than suppressed live during capture -- keeps
    the actual capture loop's already-delicate timing logic completely
    unchanged, and this way there's nothing to lose if the option
    changes before the *next* recording."""
    if not events:
        return

    floor = _DELAY_COMPRESSION_FLOOR
    prev_end = 0.0
    for i, evt in enumerate(events):
        gap = evt.t - prev_end
        is_click = isinstance(evt, (ClickEvent, DragEvent))
        is_keyboard = isinstance(evt, (KeyEvent, TypedTextEvent))
        is_other = not is_click and not is_keyboard
        should_collapse = (
            (is_click and not keep_click_delays)
            or (is_keyboard and not keep_keyboard_delays)
            or (is_other and not keep_other_delays)
        )
        if should_collapse and gap > floor:
            delta = floor - gap
            for later_evt in events[i:]:
                later_evt.t += delta
            if getattr(evt, "path", None):
                evt.path = [[t + delta, x, y] for (t, x, y) in evt.path]
            if getattr(evt, "char_times", None):
                evt.char_times = [t + delta for t in evt.char_times]
        prev_end = _event_own_duration_end(evt)


def _safe_callback(fn):
    """Wrap a pynput hook callback so an unexpected exception can never
    propagate into the listener's internal dispatch thread. This matters
    a lot more than a normal try/except would elsewhere: on Windows, an
    uncaught exception escaping a low-level hook callback risks crashing
    the thread that owns the hook before it reaches the cleanup code that
    unhooks it -- leaving a corrupted, registered-but-dead hook that can
    degrade system-wide input badly enough to need a reboot to clear.
    Every path already known to be able to fail (accessibility lookups)
    already has its own try/except; this is defense in depth against
    anything else, known or not.

    IMPORTANT: this dispatches by fn.__name__ to a wrapper with the EXACT
    same explicit parameter list pynput expects for that callback kind
    (on_move/on_click/on_scroll/on_press/on_release) -- deliberately not a
    generic `*args, **kwargs` wrapper. pynput's Listener inspects each
    callback's real parameter count (inspect.getfullargspec, which does
    NOT follow functools.wraps' __wrapped__ chain, unlike
    inspect.signature) to decide how many arguments to call it with --
    e.g. truncating (x, y, injected) down to (x, y) for a callback that
    only declares two params, so newer pynput versions that added an
    `injected` argument to these callbacks still work with code written
    for the older 2/4-argument signatures. A `*args` wrapper reports
    itself as accepting any number of arguments, which defeats that
    truncation and passes every argument straight through -- causing a
    TypeError on every single call, which this same wrapper's try/except
    then silently swallows, making the recorder appear to capture
    nothing at all with no visible error. This was a real, reproduced
    bug in an earlier version of this fix."""
    name = fn.__name__
    if name == "_on_move":
        def wrapped(x, y):
            try:
                return fn(x, y)
            except Exception:
                pass
    elif name == "_on_click":
        def wrapped(x, y, button, pressed):
            try:
                return fn(x, y, button, pressed)
            except Exception:
                pass
    elif name == "_on_scroll":
        def wrapped(x, y, dx, dy):
            try:
                return fn(x, y, dx, dy)
            except Exception:
                pass
    elif name in ("_on_key_press", "_on_key_release"):
        def wrapped(key):
            try:
                return fn(key)
            except Exception:
                pass
    else:
        raise ValueError(f"_safe_callback doesn't know the arity for {name!r}")
    return wrapped

# Names used for modifier keys, mapped to a short canonical form used in
# KeyEvent.modifiers (e.g. "ctrl_l" and "ctrl_r" both become "ctrl").
_MODIFIER_CANONICAL = {
    "ctrl_l": "ctrl", "ctrl_r": "ctrl", "ctrl": "ctrl",
    "alt_l": "alt", "alt_r": "alt", "alt": "alt",
    "alt_gr": "alt",
    "shift_l": "shift", "shift_r": "shift", "shift": "shift",
    "cmd_l": "cmd", "cmd_r": "cmd", "cmd": "cmd",
}

# Standard US-layout OEM/punctuation virtual-key codes -> character, for
# both the unshifted and shifted symbol on that physical key. Used by
# _key_name as a fallback when a held modifier (Ctrl/Alt) suppresses
# pynput's normal .char resolution for these keys -- see _key_name.
_OEM_VK_CHARS = {
    187: "=", 189: "-", 186: ";", 191: "/", 192: "`",
    219: "[", 220: "\\", 221: "]", 222: "'", 188: ",", 190: ".",
}
_OEM_VK_CHARS_SHIFTED = {
    187: "+", 189: "_", 186: ":", 191: "?", 192: "~",
    219: "{", 220: "|", 221: "}", 222: '"', 188: "<", 190: ">",
}

# How far apart (in real recorded seconds) a hotkey combo's own key
# presses can be and still count as one physical gesture -- see
# strip_keys_near's own docstring for the confirmed, real reference
# point this is based on (roughly 1.1s measured from a real recording
# between the first modifier going down and the actual trigger key
# finally landing); comfortably wider than that measured case without
# being so wide it starts treating genuinely separate, unrelated key
# presses spread out over several seconds as one combo.
_HOTKEY_COMBO_CLUSTER_WINDOW_S = 2.0


def _strip_one_hotkey_combo(events: List[AnyEvent], modifiers, final_key) -> List[AnyEvent]:
    """Scans `events` for a genuine, COMPLETE occurrence of
    `modifiers | {final_key}` -- see Recorder._strip_all_configured_
    hotkeys' own docstring for the feature this implements. Returns a
    NEW list with any matched occurrence's own press+release events
    removed; the exact same list object is returned untouched if
    nothing matched, so a caller loop applying this once per
    configured hotkey never needs to check "did anything change"
    itself.

    A candidate occurrence starts at any "key pressed" event whose
    name is one of the keys this combo needs. From there, every OTHER
    key this combo needs is looked for, pressed within
    _HOTKEY_COMBO_CLUSTER_WINDOW_S seconds of that first press -- if
    even one of the combo's own required keys never shows up in that
    window, NOTHING is touched for this candidate at all (this is
    where "ctrl+alt+shift held alone, with no matching trigger key
    nearby, is never removed" actually comes from: with final_key
    itself absent from `found`, `needed <= found.keys()` below is
    false, so this candidate is simply skipped).

    Once all the combo's own keys ARE found together, one more check
    before anything is removed: the trigger key's own press must be
    the LAST of the group chronologically, mirroring how a combo is
    actually, physically pressed (hold the modifiers down first, THEN
    strike the trigger key) -- a cluster where the "trigger" key
    happened to be pressed first, before the modifiers, doesn't
    actually look like this app's own hotkey being pressed, so it's
    left alone too.

    Only once both of those hold does anything get removed: each of
    the combo's own keys' matched press, plus that same key's own next
    release afterward (the natural "this press's own release", not
    just any release of that key anywhere later in the recording)."""
    needed = set(modifiers) | {final_key}
    n = len(events)
    to_remove = set()
    i = 0
    while i < n:
        e = events[i]
        if e.type != "key" or not e.pressed or e.key.lower() not in needed:
            i += 1
            continue
        cluster_deadline = e.t + _HOTKEY_COMBO_CLUSTER_WINDOW_S
        found = {}
        j = i
        while j < n and events[j].t <= cluster_deadline:
            ej = events[j]
            if (ej.type == "key" and ej.pressed and ej.key.lower() in needed
                    and ej.key.lower() not in found):
                found[ej.key.lower()] = j
            j += 1
        if needed <= found.keys():
            final_idx = found[final_key]
            if all(idx <= final_idx for idx in found.values()):
                for key_name, press_idx in found.items():
                    to_remove.add(press_idx)
                    for k in range(press_idx + 1, n):
                        ek = events[k]
                        if ek.type == "key" and not ek.pressed and ek.key.lower() == key_name:
                            to_remove.add(k)
                            break
        i += 1
    if not to_remove:
        return events
    return [e for idx, e in enumerate(events) if idx not in to_remove]


def _decode_combo_key(name: str, printable_char) -> str:
    """Turn what pynput reports for a key pressed *while a blocking
    modifier is held* into a clean, human key name -- e.g. "s" for
    Ctrl+S, not the ASCII control character (chr(19)) some backends
    report. Shared between press and release so a combo's release is
    named identically to its press (required for playback to release
    the same key it pressed -- see _on_key_release)."""
    if printable_char and printable_char.isprintable():
        return printable_char
    # pynput commonly reports Ctrl+<letter> as the ASCII control
    # character (1=Ctrl+A ... 26=Ctrl+Z) rather than the letter itself.
    code = ord(printable_char) if printable_char else -1
    return chr(code + 96) if 1 <= code <= 26 else name

# Minimum pointer movement (in pixels, Chebyshev distance) between a
# button press and release for the gesture to count as a drag rather
# than a click with a bit of hand-tremor jitter.
_DRAG_MIN_DISTANCE = 4

# How soon after a plain click's release a new press at (nearly) the
# same spot must arrive to be treated as a continuation of the same
# gesture, rather than an unrelated later click -- see _on_click's own
# comment on tap-then-hold-drag coalescing for what this is actually
# for. Matches the ballpark of a typical OS double-click timeout
# (Windows' own default GetDoubleClickTime() is 500ms) since that's
# exactly the timing window a "tap, tap-and-hold, drag" touchpad
# gesture naturally falls inside.
_COALESCE_CLICK_TO_DRAG_SECONDS = 0.5

# Movement sampling. Distance-based filtering (the old approach) doesn't
# actually protect against the real danger here: a low-level mouse hook
# on Windows runs SYNCHRONOUSLY -- Windows pauses delivering input to the
# entire system until this Python callback returns. With no throttling,
# _on_move gets invoked on every single pixel of movement, system-wide,
# for the whole recording. Python's GIL means if that callback thread
# ever has to wait for the interpreter lock (held by any other thread in
# this process, even briefly), the WHOLE SYSTEM'S input can stall until
# it clears -- this is a real, serious risk, not just a performance nit,
# and running with zero throttling here caused exactly that: system-wide
# input degradation bad enough to require a reboot. This time-based
# floor keeps the callback's real work (list append, timestamp math)
# capped at a safe rate; below it, _on_move does the cheapest possible
# check and returns immediately. ~65 samples/sec is still far denser
# than any human-driven mouse movement needs to look/feel continuous.
# _PATH_MAX_POINTS is a separate, additional hard safety cap against
# unbounded memory growth on a very long continuous-movement recording.
_PATH_MIN_INTERVAL_SECONDS = 0.015
_PATH_MAX_POINTS = 200_000

# A key press can, in some environments, arrive as multiple separate
# OS-level callback invocations for what's really one single physical
# action -- confirmed directly: a real, synthetic Key.esc press in this
# project's own X11 sandbox reliably fired _on_key_press/_on_key_release
# multiple times each for one logical press-then-release. Not currently
# deduplicated for ordinary keys (only affected scroll-tick capture,
# which this version no longer uses); left here as a note in case a
# similar duplicate-callback issue needs solving again.

# pynput reports keys it can't map to a named Key (media keys it knows
# about, like volume/play-pause, are already named -- see the Key enum)
# as a bare vendor scan/virtual-key code, printed as "<123>". These
# can't be reliably replayed (there's no universal way to turn "vendor
# code 255" back into an OS keystroke), and -- notably -- Windows
# precision-touchpad drivers are known to emit a *repeating* synthetic
# code like this (often vk 255) for as long as a finger is down during
# certain gestures (e.g. tap-and-hold-drag), which is why a touchpad
# drag can show up as a burst of identical unresolvable "keys" instead
# of a real mouse drag.
import re as _re
_VENDOR_KEYCODE_RE = _re.compile(r"^<\d+>$")

# Keys that should never be folded into a typed-text run.
_NON_PRINTABLE_NAMES = {
    "enter", "tab", "esc", "backspace", "delete", "space",
    "up", "down", "left", "right", "home", "end", "page_up", "page_down",
    "ctrl", "ctrl_l", "ctrl_r", "alt", "alt_l", "alt_r",
    "shift", "shift_l", "shift_r", "cmd", "cmd_l", "cmd_r",
    "caps_lock", "num_lock", "insert", "menu",
}
_NON_PRINTABLE_NAMES |= {f"f{i}" for i in range(1, 25)}

START_HOTKEY = _hotkeys.DEFAULT_RECORD_TOGGLE
STOP_HOTKEY = _hotkeys._LEGACY_DEFAULT_STOP
# This standalone recorder's own start/stop pair (used by the retired
# CLI's own `record` command -- see cli.py) is intentionally NOT part
# of the GUI's toggle-hotkey merge (see hotkeys.py's own ACTIONS list
# and _hotkey_record_toggle in webui_app.py): it's a fully separate
# mechanism with its own distinct concern (telling its own trigger
# keystrokes apart from real recorded content via
# _STOP_HOTKEY_STRIP_MARGIN below), not customizable through the same
# Customize Hotkeys screen, and changing its shape wasn't part of the
# GUI-focused toggle request this merge was built for.
# Window, at the tail of a recording, within which raw key events are
# assumed to be part of the stop hotkey itself and stripped out,
# rather than saved as fake keypress steps. GlobalHotKeys fires
# essentially the instant the combo completes, so events timestamped at
# or after (trigger_time - this margin) are the hotkey's own keystrokes.
_STOP_HOTKEY_STRIP_MARGIN = 0.35


class Recorder:
    """
    Low-level manual use:
        r = Recorder()
        r.start()
        ...
        events = r.stop()

    Guided use (recommended -- this is what the CLI uses):
        r = Recorder()
        events = r.record_session(delay=10)
    """

    def __init__(self, capture_context: bool = True, capture_mouse_moves: bool = True,
                 capture_mouse_events: bool = True, capture_keyboard_events: bool = True,
                 use_native: bool = False):
        self.capture_context = capture_context
        # Controls whether _on_move records *free* pointer movement --
        # mouse motion with nothing pressed. On by default, matching
        # "record everything exactly as it happened"; set False for
        # smaller recordings if idle-movement fidelity doesn't matter
        # for your use case (clicks/keys/gestures are still recorded
        # either way). Does NOT affect drag-path fidelity: a drag (the
        # pointer moving while a button is held) is always sampled at
        # full resolution regardless of this setting, since it's
        # already being recorded as its own explicit DragEvent -- see
        # _on_move's own comment for why those two used to be
        # (incorrectly) tied to the same flag, and what that broke.
        self.capture_mouse_moves = capture_mouse_moves
        # Master on/off switches for each whole input category -- unlike
        # capture_mouse_moves above (which only trims *idle* movement
        # fidelity within an otherwise-normal recording), these two
        # decide whether mouse or keyboard activity is recorded AT ALL.
        # Both default True (today's exact existing behavior for every
        # caller that doesn't pass them). A recording made with one or
        # both False can still contain OTHER event types entirely --
        # this is what lets a task consist purely of Image Recognition
        # (Screen IR) steps plus hotkey-triggered actions, with no raw
        # mouse/keyboard events recorded at all alongside them. See
        # each _on_* handler below for where these are actually
        # enforced -- a simple, unconditional early return before any
        # state is touched, since (unlike the self-window exclusion
        # elsewhere in this file) there's no later point *within the
        # same recording session* where capture could turn back on and
        # need physically-accurate interim state to resume from.
        self.capture_mouse_events = capture_mouse_events
        self.capture_keyboard_events = capture_keyboard_events
        # Windows-only, opt-in: use native/capture.exe (Raw Input) instead
        # of pynput for the actual mouse/keyboard capture during the
        # recording window. Gives real drag paths instead of inferring
        # them from two click points. See native_bridge.py. Falls back to
        # pynput automatically if the binary hasn't been built.
        self.use_native = use_native
        self._native_bridge = None
        # Public (not underscore-prefixed) since callers -- see
        # webui_app.py's own use of it -- are meant to read this after
        # stop() returns; see stop()'s own comment on why it exists.
        self.last_stop_had_stuck_listener = False
        self._events: List[AnyEvent] = []
        self._start_time: Optional[float] = None
        # -- Pause/Resume (see pause()/resume()/is_paused below) --
        # Independent of the native-bridge-vs-pynput choice above --
        # both paths funnel through the same _on_* callbacks/_now(),
        # so pausing works identically either way.
        self._paused = False
        self._pause_started_at: Optional[float] = None
        # Accumulated real-world seconds spent paused so far this
        # recording -- subtracted in _now() so timestamps (and
        # therefore replay timing/gaps) reflect only *active* recording
        # time, the same way a video editor's own timeline wouldn't
        # show a pause as a multi-minute gap between two actions that
        # were, from the recording's own point of view, back to back.
        self._total_paused_duration = 0.0
        # A one-shot, explicitly-requested minimum wait to guarantee at
        # the NEXT resume() -- see add_extra_wait's own docstring for
        # the fuller "why this exists at all" story (Screen IR/OCR's
        # own "custom wait" field in Step 3).
        self._extra_wait_seconds = 0.0
        self._pending_text: List[str] = []
        self._pending_text_start_t: Optional[float] = None
        self._pending_text_context: Optional[ElementContext] = None
        # Timestamp of each character in _pending_text, same order/length
        # -- preserves the exact original typing rhythm (pauses mid-word,
        # bursts of fast typing) so playback can reproduce it exactly
        # instead of typing the whole run instantly. See _flush_pending_text.
        self._pending_text_times: List[float] = []
        self._mouse_listener = None
        self._keyboard_listener = None
        self._mouse_controller = None
        self._recording = False
        # Modifier keys (ctrl/alt/shift/cmd) currently held down, tracked so
        # a shortcut like Ctrl+S can be recognized as one combo KeyEvent
        # instead of being folded into typed text (see _on_key_press).
        self._held_modifiers: set = set()
        # Per-button press info (t, x, y, context), used to detect drags:
        # if the pointer moved enough between press and release, the
        # gesture is recorded as a single DragEvent instead of two
        # separate ClickEvents.
        self._pending_press: dict = {}
        # Buttons whose press landed on the app's own window -- see
        # _on_click's own self-window-exclusion comment. Tracked
        # separately from _pending_press (which only ever holds real,
        # to-be-recorded presses) so the matching release can be
        # skipped too, rather than falling into the "release with no
        # matching press" branch and getting recorded as an orphan.
        self._own_window_presses: set = set()
        # Per-button list of [t, x, y] samples recorded while that button
        # is held, populated by _on_move. This is what lets a drag replay
        # as the actual curve the pointer traveled (e.g. a circular drag)
        # instead of a straight line between start and end -- see
        # _on_click's release handling, which also uses this path (not
        # just start/end distance) to decide drag-vs-click, so a drag
        # that loops back near its starting point still counts as a drag.
        self._drag_paths: dict = {}
        # Per-button (release_t, x, y) of the most recent plain click
        # (not a drag) -- used to detect a "tap, then tap-and-hold-
        # drag" gesture (common on touchpads: two quick taps where the
        # second tap doesn't lift, it drags) and coalesce it into one
        # continuous DragEvent instead of a disconnected click followed
        # by a separate drag. Reported bug this fixes: recording a
        # click-then-drag (e.g. drawing a shape in Paint after a quick
        # tap to focus/select) replayed as just a single dot -- many
        # drawing tools only draw from one continuous press-move-
        # release, and a separate preceding click-release breaks that
        # continuity even when the actual drag itself replays
        # correctly on its own. See _on_click's release handling for
        # where this is actually consumed. Cleared (not just
        # overwritten) the moment it's used or goes stale, so a later,
        # genuinely unrelated click is never mistakenly merged into an
        # even-later drag just because one happened to precede it.
        self._pending_coalesce_click: dict = {}
        # Per-button (press_t, press_x, press_y, press_ctx) -- set by
        # the press branch above the moment a new press is recognized
        # as continuing a recent plain click (see _pending_coalesce_click
        # above), and consumed by the release branch below once this
        # press's own outcome (click or drag) is known. A *different*
        # dict from _pending_coalesce_click on purpose: that one tracks
        # "a plain click just happened, is it about to be continued?";
        # this one tracks "yes, this specific in-flight press *is*
        # continuing one, and here's what it should merge back into if
        # it turns into a drag."
        self._coalesce_source: dict = {}
        # Name of the non-printable/combo key currently held down, if
        # any -- used to collapse OS auto-repeat (holding a key sends
        # many WM_KEYDOWN messages before the eventual key-up) into one
        # press instead of one per repeat. See _on_key_press.
        self._held_nonprintable_key: Optional[str] = None
        # Free-mouse-movement samples (no button held), throttled the
        # same way drag paths are. Flushed into a MoveEvent whenever a
        # click, middle-click gesture, or key event interrupts the
        # movement, or when recording stops -- see _flush_pending_move
        # and its call sites.
        self._pending_move_path: List[List[float]] = []

        ensure_dpi_awareness()
        # Note: accessibility_available() is checked lazily elsewhere.
        # Recording and replay both work fully without it -- semantic
        # element names are a bonus when the OS accessibility layer
        # happens to be available, never a requirement.

    # -- guided session (recommended entry point) ---------------------------

    def record_session(self, delay: int = 10, play_sounds: bool = True,
                        status_interval: float = 1.0) -> List[AnyEvent]:
        try:
            from pynput import keyboard as _kb  # noqa: F401
        except ImportError as e:
            raise ImportError(
                "pynput is required for live recording. Install with: "
                "pip install pynput"
            ) from e

        start_hotkey = _hotkeys.get_start_hotkey()
        stop_hotkey = _hotkeys.get_stop_hotkey()
        start_label = _hotkeys.label_for(start_hotkey)
        stop_label = _hotkeys.label_for(stop_hotkey)

        print(f"Recording will begin once you press {start_label}. "
              f"You have {delay}s to switch to the window you want to record.")
        for remaining in range(delay, 0, -1):
            sys.stdout.write(f"  starting in {remaining}s...  \r")
            sys.stdout.flush()
            time.sleep(1)
        sys.stdout.write(" " * 40 + "\r")
        print(f"Ready. Press {start_label} to START, {stop_label} to STOP.")

        self._wait_for_hotkey(start_hotkey)

        if play_sounds:
            _sound.play_async(_sound.play_start_sound)
        print("Recording started.")

        self.start()

        stop_trigger_t = {"t": None}
        stop_event = threading.Event()

        def _on_stop_hotkey():
            stop_trigger_t["t"] = self._now()
            stop_event.set()

        from pynput import keyboard as kb
        watch = kb.GlobalHotKeys({stop_hotkey: _on_stop_hotkey})
        watch.start()

        # Everything from here down MUST run inside this try/finally.
        # self.start() just installed global mouse/keyboard hooks -- if
        # anything interrupts the wait loop (Ctrl+C, any exception) before
        # self.stop() runs, those hooks are never removed, and they keep
        # intercepting input system-wide for as long as this process is
        # alive (this was a real bug: only killing the process could clear
        # it, since process exit is the only other thing that forces
        # Windows to tear down hooks it owns).
        try:
            last_report = time.monotonic()
            try:
                while not stop_event.is_set():
                    time.sleep(0.1)
                    if time.monotonic() - last_report >= status_interval:
                        self._print_live_counts()
                        last_report = time.monotonic()
            finally:
                watch.stop()
                watch.join(timeout=3)
                if watch.is_alive():
                    print("Warning: the stop-hotkey listener didn't shut "
                          "down cleanly. If keys/clicks behave oddly in "
                          "other windows after this, close this terminal "
                          "window (or end its process in Task Manager) "
                          "to clear it.", file=sys.stderr)

            events = self.stop()
        except BaseException:
            # Covers KeyboardInterrupt too -- always release the hooks
            # before letting the exception propagate.
            if self._recording:
                self.stop()
            raise

        if stop_trigger_t["t"] is not None:
            events = self._strip_stop_hotkey_tail(events, stop_trigger_t["t"])

        if play_sounds:
            _sound.play_async(_sound.play_stop_sound)
        sys.stdout.write(" " * 60 + "\r")
        print(f"Recording stopped. Captured {len(events)} events.")
        return events

    @staticmethod
    def _wait_for_hotkey(hotkey: str):
        from pynput import keyboard as kb
        triggered = threading.Event()
        listener = kb.GlobalHotKeys({hotkey: triggered.set})
        listener.start()
        triggered.wait()
        listener.stop()
        listener.join(timeout=3)
        if listener.is_alive():
            # pynput's Listener.stop() on Windows works by posting a quit
            # message to the hook thread's own message queue -- if that
            # thread hasn't reached its message loop yet, or the message
            # gets lost, the thread (and its hook) can be left running
            # indefinitely. We can't force an unhook from here, but the
            # user deserves to know cleanup didn't complete rather than
            # silently proceeding as if it did.
            print("Warning: the start-hotkey listener didn't shut down "
                  "cleanly. If keys/clicks behave oddly in other windows "
                  "after this, close this terminal window (or end its "
                  "process in Task Manager) to clear it.", file=sys.stderr)

    def live_event_count(self) -> int:
        """Total number of events captured so far in the current
        recording session. Safe to call from another thread while
        recording is active (e.g. a GUI polling for a status display) --
        just reads the current length of the events list."""
        return len(self._events)

    def now(self) -> float:
        """Public wrapper around _now() -- the current recording-
        relative timestamp, safe to call from another thread mid-
        recording (e.g. the instant a global hotkey fires) so a caller
        can mark exactly when something external happened on this
        session's own clock, for later use with strip_keys_near
        below."""
        return self._now()

    def strip_keys_near(self, trigger_t: float, key_names, margin_before: float = 3.0,
                         margin_after: float = 2.0) -> None:
        """Removes raw KeyEvents (press AND release) for any name in
        key_names whose timestamp falls within
        [trigger_t - margin_before, trigger_t + margin_after].

        margin_before defaults to 3.0s (not something much shorter,
        like the 0.15s this used to default to) specifically because a
        multi-modifier combo (Ctrl+Alt+Shift+<key>, this app's own
        pattern throughout) is pressed by a real hand in SEQUENCE, one
        key at a time, not simultaneously -- confirmed directly from a
        real recording's own Describe output showing roughly 1.1s
        total between the first modifier going down and the actual
        trigger key finally being pressed. A margin that only looks
        back 0.15s misses every one of those earlier modifier presses
        entirely, leaving them in the saved recording as ordinary,
        un-stripped KeyEvents -- which then get FAITHFULLY REPLAYED
        during playback, holding those same modifiers down for
        whatever comes next. See webui_app.py's own Screen IR/OCR
        toggle handlers for the other, related half of this same fix
        (margin_after computed from the session's own actual elapsed
        time there, rather than left at a fixed default at all,
        since a Screen IR/OCR session's own duration is unbounded in a
        way a plain default margin never anticipated).

        Used by webui_app.py's Screen IR toggle handler to keep that
        hotkey's own keystrokes (its modifiers plus the trigger letter)
        out of the saved recording -- the same "a hotkey's own
        keystrokes don't belong in the output" principle this module's
        _strip_stop_hotkey_tail already applies to the CLI's own start/
        stop hotkeys, generalized here to an arbitrary combo fired at
        an arbitrary, caller-supplied moment (trigger_t) rather than
        always being "whatever's at the very end of the recording",
        which is all _strip_stop_hotkey_tail needs to handle. The
        margin is asymmetric (a longer window AFTER trigger_t than
        before it) because a multi-modifier combo's release can lag
        noticeably behind the moment its handler actually fires,
        especially once that handler does real work (spawning the
        freeze-screen overlay) before returning.

        key_names is matched case-insensitively against KeyEvent.key."""
        names = {k.lower() for k in key_names}
        lo, hi = trigger_t - margin_before, trigger_t + margin_after
        self._events = [
            e for e in self._events
            if not (e.type == "key" and e.key.lower() in names and lo <= e.t <= hi)
        ]

    def insert_event(self, event) -> None:
        """Appends an already-built event (e.g. an ImageRecognitionEvent
        assembled by webui_app.py's Screen IR toggle handler -- see
        overlay.py's screen_ir_* flow) directly to the live event
        stream, timestamped `now`, exactly as if it had come from one
        of this class's own pynput callbacks.

        This is the one deliberate exception to "every event in
        self._events comes from a live OS input hook": Screen IR is
        triggered by a hotkey (like every other event here) but its
        actual x/y data is produced by a separate, explicitly-driven
        freeze-screen flow rather than raw pynput capture -- see
        events.py's ImageRecognitionEvent docstring for the fuller
        reasoning, which mirrors SpecialActionEvent's own "deliberate
        insertion, not raw capture" nature. Safe to call from another
        thread (the same background thread overlay.py's freeze windows
        already run on) while recording is active; a plain list append
        needs no extra locking here, same as every other _events
        mutation in this class already assumes."""
        event.t = self._now()
        self._events.append(event)

    def _compute_live_counts(self) -> dict:
        counts = {"click": 0, "drag": 0, "scroll": 0, "key": 0, "typed_chars": 0}
        for e in self._events:
            if e.type == "click" and e.pressed:
                counts["click"] += 1
            elif e.type == "drag":
                counts["drag"] += 1
            elif e.type == "scroll":
                counts["scroll"] += 1
            elif e.type == "key" and e.pressed:
                counts["key"] += 1
            elif e.type == "typed_text":
                counts["typed_chars"] += len(e.text)
        return counts

    def _print_live_counts(self):
        counts = self._compute_live_counts()
        sys.stdout.write(
            f"  recording... clicks={counts['click']} drags={counts['drag']} "
            f"scrolls={counts['scroll']} keys={counts['key']} "
            f"typed_chars={counts['typed_chars']}   \r"
        )
        sys.stdout.flush()

    @staticmethod
    def _strip_stop_hotkey_tail(events: List[AnyEvent], trigger_t: float) -> List[AnyEvent]:
        """Drop raw key events timestamped right at the stop-hotkey trigger
        time -- these are the hotkey's own keystrokes used to end the
        session, not part of the task being recorded."""
        cutoff = trigger_t - _STOP_HOTKEY_STRIP_MARGIN
        cleaned = []
        for e in events:
            if e.type == "key" and e.t >= cutoff:
                continue
            cleaned.append(e)

        # The time margin above only catches keystrokes right at the
        # trigger instant. Real hotkey presses often involve holding
        # Ctrl/Alt for longer than that margin before finally landing on
        # the trailing key (F9/F10/etc, especially while fumbling for
        # it) -- so a trailing bare modifier press with no matching
        # release is unambiguous evidence it's part of the hotkey combo,
        # not a real recorded action: real usage releases a modifier
        # normally afterward, generating a release event, which
        # wouldn't be missing unless recording stopped exactly then.
        while (cleaned and cleaned[-1].type == "key" and cleaned[-1].pressed
               and cleaned[-1].key in ("ctrl", "alt", "cmd", "shift")):
            cleaned.pop()

        return cleaned

    def _strip_all_configured_hotkeys(self) -> None:
        """Called automatically at the end of stop() (both the pynput
        and native-capture paths), regardless of how or why recording
        stopped -- a final, comprehensive safety net scanning the
        WHOLE recording (not just near one known trigger moment, the
        way strip_keys_near/_strip_stop_hotkey_tail already do for
        specific, individually-wired-up cases) for a genuine, COMPLETE
        occurrence of any of this app's own currently-configured
        hotkeys (every action in hotkeys.ACTIONS, read via
        hotkeys.get_hotkey so a person's own customized bindings are
        honored, not just the defaults), removing it if found. Once
        this exists, individual per-hotkey strip_keys_near calls
        (screen_ir_toggle, ocr_text_toggle, record_pause_resume) are
        redundant, not wrong -- kept as-is rather than removed, since
        they're harmless belt-and-suspenders for the one moment
        (their own known trigger instant) they were already built to
        cover precisely, and this method's own JOB is different
        anyway: covering every OTHER hotkey (the stop-recording toggle
        itself, the Mouse/Keyboard Events F5/F6 pair, and any hotkey
        this app adds in the future) that never got its own dedicated
        call wired up at all.

        Deliberately conservative about what counts as "found": see
        _hotkey_combo_occurrence's own docstring for the exact
        matching rule -- in short, ALL of a combo's own keys (every
        modifier it requires PLUS its own trailing trigger key) must
        be pressed within a short window of each other, with the
        trigger key's own press coming LAST, before anything is
        removed. A bare modifier press on its own, or modifiers
        pressed without the specific trailing key this app actually
        binds, is left completely untouched -- exactly the
        "ctrl+alt+shift alone must never be stripped, only
        ctrl+alt+shift+<the actual bound key>" requirement this exists
        to guarantee, not a nice-to-have side effect of it.

        Imports hotkeys locally (not at module level) to avoid a hard
        recorder.py -> hotkeys.py dependency for something only this
        one method needs."""
        try:
            from . import hotkeys as _hotkeys
        except Exception:
            return  # hotkeys config unavailable -- nothing to strip against
        for action in _hotkeys.ACTIONS:
            try:
                hotkey_str = _hotkeys.get_hotkey(action.key)
                modifiers, final_key = _hotkeys.parse_hotkey_combo(hotkey_str)
            except Exception as e:
                # Logged, not silently swallowed -- confirmed as a
                # real, not just theoretical, risk: an earlier version
                # of this method used the wrong attribute name
                # (action.action_key instead of HotkeyAction's own
                # actual field, action.key) and this same bare
                # except-continue silently ate that AttributeError on
                # every single hotkey, every single time, meaning the
                # whole feature quietly did nothing at all until a
                # test caught it. A future bug shaped like that one
                # should at least leave a trace somewhere, even though
                # this method still can't be allowed to ever raise
                # out into stop() over one malformed hotkey entry.
                try:
                    from . import diagnostics as _diagnostics
                    _diagnostics.log_lifecycle_event(
                        f"recorder: _strip_all_configured_hotkeys couldn't resolve "
                        f"hotkey '{getattr(action, 'key', '?')}': {e!r}")
                except Exception:
                    pass
                continue
            if not final_key:
                continue
            self._events = _strip_one_hotkey_combo(self._events, modifiers, final_key)

    # -- low-level manual lifecycle ------------------------------------------

    def start(self) -> "Recorder":
        if self._recording:
            raise RuntimeError("Recorder already started")

        if self.use_native:
            from . import native_bridge
            if native_bridge.is_available():
                self._native_bridge = native_bridge.NativeCaptureBridge(
                    capture_context=self.capture_context,
                    capture_mouse_events=self.capture_mouse_events,
                    capture_keyboard_events=self.capture_keyboard_events,
                )
                self._native_bridge.start()
                self._start_time = time.monotonic()
                self._recording = True
                return self
            else:
                print("Native capture requested but native/capture.exe wasn't "
                      "found (build it with native/build.bat on Windows, or "
                      "check native/README.md). Falling back to pynput.")
                self.use_native = False

        try:
            from pynput import keyboard, mouse  # type: ignore
        except ImportError as e:
            raise ImportError(
                "pynput is required for live recording. Install with: "
                "pip install pynput"
            ) from e

        self._events = []
        self._pending_text = []
        self._pending_text_times = []
        self._held_modifiers = set()
        self._pending_press = {}
        self._own_window_presses = set()
        self._drag_paths = {}
        self._pending_coalesce_click = {}
        self._coalesce_source = {}
        self._held_nonprintable_key = None
        self._pending_move_path = []
        self._start_time = time.monotonic()
        self._recording = True

        self._mouse_listener = mouse.Listener(
            on_click=_safe_callback(self._on_click),
            on_move=_safe_callback(self._on_move),
            on_scroll=_safe_callback(self._on_scroll),
        )
        self._keyboard_listener = keyboard.Listener(
            on_press=_safe_callback(self._on_key_press),
            on_release=_safe_callback(self._on_key_release),
        )
        # Not currently used by scroll capture itself (on_scroll below
        # appends directly from what pynput reports, no synthetic replay-
        # during-record step) -- kept as a single reusable instance in
        # case a future capture path needs to query/drive the OS mouse
        # (unlike a Listener, a Controller has no ongoing subscription/
        # thread of its own to manage, so holding one costs nothing).
        self._mouse_controller = mouse.Controller()
        self._mouse_listener.start()
        self._keyboard_listener.start()
        return self

    def stop(self) -> List[AnyEvent]:
        if not self._recording:
            raise RuntimeError("Recorder is not running")

        if self._native_bridge is not None:
            self._events = self._native_bridge.stop()
            self._native_bridge = None
            self._recording = False
            self._strip_all_configured_hotkeys()
            return self._events

        self._flush_pending_text()
        self._flush_pending_move()
        # Any button still held down when recording stops never got a
        # matching release, so it can't be resolved as a click or a
        # drag -- log the press itself rather than silently dropping it.
        for button, (pt, px, py, pctx) in self._pending_press.items():
            self._events.append(ClickEvent(
                t=pt, x=int(px), y=int(py),
                button=str(button).replace("Button.", ""),
                pressed=True, context=pctx,
            ))
        self._pending_press = {}
        self._own_window_presses = set()
        self._drag_paths = {}
        self._pending_coalesce_click = {}
        self._coalesce_source = {}
        self._recording = False
        # Set True below if either listener's own OS-level hook thread
        # doesn't unwind within its bounded join -- checked by callers
        # (see webui_app.py's _finish_stop_record/
        # _finish_cancel_record_recording) so this can surface as an
        # actual on-screen warning instead of only the stderr prints
        # below, which are invisible in a packaged GUI app with no
        # attached console. Reset at the start of every stop() call, not
        # accumulated across recordings -- this reflects "did THIS
        # stop() have trouble", not a lifetime error counter.
        self.last_stop_had_stuck_listener = False
        if self._mouse_listener:
            self._mouse_listener.stop()
            self._mouse_listener.join(timeout=3)
            if self._mouse_listener.is_alive():
                self.last_stop_had_stuck_listener = True
                print("Warning: the mouse listener didn't shut down "
                      "cleanly. If clicks/movement behave oddly in other "
                      "windows after this, close this terminal window "
                      "(or end its process in Task Manager) to clear it.",
                      file=sys.stderr)
            self._mouse_listener = None
        if self._keyboard_listener:
            self._keyboard_listener.stop()
            self._keyboard_listener.join(timeout=3)
            if self._keyboard_listener.is_alive():
                self.last_stop_had_stuck_listener = True
                print("Warning: the keyboard listener didn't shut down "
                      "cleanly. If keys behave oddly in other windows "
                      "after this, close this terminal window (or end "
                      "its process in Task Manager) to clear it.",
                      file=sys.stderr)
            self._keyboard_listener = None
        self._strip_all_configured_hotkeys()
        return self._events

    def __enter__(self) -> "Recorder":
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False

    # -- internal helpers ------------------------------------------------

    def _now(self) -> float:
        if self._paused and self._pause_started_at is not None:
            # Pinned to the moment THIS pause began, not the actual
            # current wall-clock time -- the ongoing pause's own
            # duration hasn't been folded into _total_paused_duration
            # yet (that only happens inside resume(), below), so using
            # real "now" here would bake the entire in-progress pause
            # into anything timestamped while still paused, as if it
            # were genuine elapsed recording time.
            #
            # Confirmed as a real, not just theoretical, bug: Screen
            # IR's own insert_event() (see recorder.py) calls this
            # method to timestamp the new step WHILE the recording is
            # still paused (Screen IR never auto-resumes -- see
            # webui_app.py's own _hotkey_screen_ir_toggle) -- without
            # this pin, a Screen IR step ended up with a 30-80+ SECOND
            # "wait" baked into the recorded task, reflecting however
            # long the person had spent inside the Screen IR window up
            # to that exact moment, which player.py then faithfully
            # replayed as a real delay on every single playback.
            return self._pause_started_at - self._start_time - self._total_paused_duration
        return time.monotonic() - self._start_time - self._total_paused_duration

    @property
    def is_paused(self) -> bool:
        return self._paused

    def pause(self) -> None:
        """Freezes both the timeline (see _now()'s own subtraction of
        _total_paused_duration) and all live event capture (see the
        `if self._paused: return` guard at the top of every _on_*
        callback below) until resume() is called. Flushes whatever
        move/text run was already in progress FIRST, so a pause never
        splits one continuous gesture across the gap -- pausing mid-
        sentence or mid-mouse-glide cleanly ends that run right here,
        rather than silently resuming it (with a paused-duration-sized
        timing hole in the middle) once resume() is called. Safe to
        call while already paused -- a no-op, not a second pause
        "layer" to unwind."""
        if self._paused:
            return
        self._flush_pending_text()
        self._flush_pending_move()
        self._paused = True
        self._pause_started_at = time.monotonic()

    def resume(self) -> None:
        """See pause()'s own docstring. Safe to call while not
        currently paused -- a no-op.

        If add_extra_wait was called while paused (see that method's
        own docstring), this pause's own contribution to
        _total_paused_duration is reduced by that amount -- meaning
        the NEXT event's own timestamp ends up that much LATER than a
        plain resume would have produced, an explicit, deliberate gap
        rather than however long the person happened to take to
        actually press resume."""
        if not self._paused:
            return
        if self._pause_started_at is not None:
            actual_pause_duration = time.monotonic() - self._pause_started_at
            counted_duration = max(0.0, actual_pause_duration - self._extra_wait_seconds)
            self._total_paused_duration += counted_duration
        self._extra_wait_seconds = 0.0
        self._pause_started_at = None
        self._paused = False

    def add_extra_wait(self, seconds: float) -> None:
        """Guarantees the NEXT resume() leaves at least `seconds` of
        real gap between the last event before this pause and the
        first one after it, regardless of how long the pause itself
        actually runs -- what Screen IR/OCR's own "custom wait" field
        in Step 3 (see webui_app.py's own _save_screen_ir_step/
        _save_ocr_text_step) uses to turn a person-entered wait value
        into a real, replayable delay, without this app auto-resuming
        on their behalf just to enforce it (see this class's own
        pause()/resume() docstrings, and webui_app.py's own
        _hotkey_screen_ir_toggle, for why auto-resuming was
        specifically ruled out as a design choice).

        A no-op unless currently paused -- there's no pending pause
        for this to attach to otherwise. Only ever meaningfully called
        with the recorder already paused in practice (Screen IR/OCR
        both pause before opening their own window), so this isn't a
        real-world limitation, just a defensive guard against a
        confusing accumulation if it were ever called some other way.

        One real caveat, not hidden: if the person resumes FASTER than
        the requested wait (e.g. they asked for 10s but pressed resume
        after only 3), the actual gap can only be as long as they
        genuinely paused for -- there's no way to retroactively wait
        longer than real time already elapsed without this app
        blocking/sleeping on their behalf, which pause/resume
        deliberately never does."""
        if not self._paused:
            return
        self._extra_wait_seconds += max(0.0, seconds)

    def _lookup_context(self, x: int, y: int) -> Optional[ElementContext]:
        if not self.capture_context:
            return None
        return get_context_at(x, y)

    def _flush_pending_text(self):
        if self._pending_text:
            text = "".join(self._pending_text)
            self._events.append(TypedTextEvent(
                t=self._pending_text_start_t,
                text=text,
                char_times=list(self._pending_text_times),
                context=self._pending_text_context,
            ))
            self._pending_text = []
            self._pending_text_times = []
            self._pending_text_start_t = None
            self._pending_text_context = None

    # -- pynput callbacks -------------------------------------------------

    def _on_click(self, x, y, button, pressed):
        if self._paused:
            return
        if not self.capture_mouse_events:
            return
        btn_name = str(button).replace("Button.", "")

        # Middle click is recorded as an ordinary click/drag, the same
        # as left/right -- earlier versions of this recorder gave it
        # special middle-click-drag "autoscroll gesture" handling (see
        # this module's own docstring); that's gone now that scroll is
        # captured directly (see _on_scroll below).

        self._flush_pending_text()
        self._flush_pending_move()

        if pressed:
            if is_own_window_at(x, y):
                # This click landed on the app's own window -- see this
                # module's own docstring section on self-window
                # exclusion (clicking the on-screen Stop/Cancel button,
                # or anything else in the app's own UI, during a live
                # recording must not itself become a recorded step).
                # Marked, not just silently skipped here, so the
                # matching release below is ALSO skipped -- otherwise
                # it would fall into the "release with no matching
                # press" branch and get recorded as an orphan click.
                self._own_window_presses.add(button)
                return
            self._own_window_presses.discard(button)
            ctx = self._lookup_context(x, y)
            # Held rather than appended immediately: we don't yet know if
            # this turns into a click or a drag, so the decision (and the
            # event append) happens on release, in the `else` branch below.
            self._pending_press[button] = (self._now(), x, y, ctx)
            self._drag_paths[button] = [[self._now(), float(x), float(y)]]

            # Tap-then-hold-drag coalescing (see _pending_coalesce_click's
            # own comment in __init__) -- if the most recent action on
            # this button was a plain click, landed at (nearly) this
            # same spot, and happened recently enough, remember its
            # original *press* info now (not this new press's info) so
            # the release branch below can merge it into a single
            # DragEvent starting from that original click *if* this new
            # press turns out to actually be a drag. Popped (not just
            # read), so it's only ever eligible to be consumed once --
            # a third rapid click in the same spot doesn't retroactively
            # reach back past the second one.
            candidate = self._pending_coalesce_click.pop(button, None)
            if candidate is not None:
                (orig_press_t, orig_press_x, orig_press_y, orig_press_ctx,
                 release_t, release_x, release_y) = candidate
                close_enough = (abs(x - release_x) < _DRAG_MIN_DISTANCE
                                 and abs(y - release_y) < _DRAG_MIN_DISTANCE)
                soon_enough = (self._now() - release_t) < _COALESCE_CLICK_TO_DRAG_SECONDS
                if close_enough and soon_enough:
                    self._coalesce_source[button] = (
                        orig_press_t, orig_press_x, orig_press_y, orig_press_ctx)
            return

        if button in self._own_window_presses:
            self._own_window_presses.discard(button)
            return

        press = self._pending_press.pop(button, None)
        path = self._drag_paths.pop(button, [])

        if press is None and is_own_window_at(x, y):
            # An orphan release (no matching press -- e.g. the button
            # was already down when recording started) landing on the
            # app's own window: there's no way to know whether the
            # ORIGINAL press this release belongs to was also on the
            # app's own window, but excluding it here is the safer
            # default given where it's landing right now.
            return

        end_ctx = self._lookup_context(x, y)

        if press is None:
            # Release with no matching press (e.g. the button was already
            # down when recording started) -- log what we can.
            self._events.append(ClickEvent(
                t=self._now(), x=int(x), y=int(y),
                button=btn_name, pressed=False, context=end_ctx,
            ))
            return

        press_t, press_x, press_y, press_ctx = press

        # Decide drag vs. click using the *path*, not just the straight
        # start->end distance -- a circular drag that loops back near its
        # starting point would otherwise look like "didn't move" even
        # though real movement happened. max_deviation catches that.
        max_deviation = 0.0
        for _, px, py in path:
            max_deviation = max(max_deviation, abs(px - press_x), abs(py - press_y))
        max_deviation = max(max_deviation, abs(x - press_x), abs(y - press_y))

        coalesce_source = self._coalesce_source.pop(button, None)

        if max_deviation >= _DRAG_MIN_DISTANCE:
            # Make sure the recorded path actually ends at the release
            # point (the last _on_move sample can land slightly before
            # the button-up coordinates pynput reports).
            if not path or path[-1][1] != x or path[-1][2] != y:
                path.append([self._now(), float(x), float(y)])

            if coalesce_source is not None:
                # A plain click immediately preceded this drag at
                # (nearly) the same spot -- merge them into one
                # continuous DragEvent starting from the *original*
                # click's press, instead of leaving a disconnected
                # click followed by a separate drag. See this method's
                # own module-level comment on _pending_coalesce_click
                # for why: a lot of drawing tools (Paint's pencil/brush
                # included) only draw from one unbroken press-move-
                # release, and this exact pattern -- a quick tap
                # immediately followed by a tap-and-hold-drag, common
                # on touchpads -- was recording as two disconnected
                # actions that replayed as "a dot, then nothing".
                #
                # The click pair already appended to self._events for
                # that original click is removed here and replaced by
                # this single merged DragEvent -- retroactive, but safe:
                # it's only ever the last one or two entries, and only
                # reachable via this exact coalescing path.
                orig_press_t, orig_press_x, orig_press_y, orig_press_ctx = coalesce_source
                if (len(self._events) >= 2
                        and isinstance(self._events[-1], ClickEvent)
                        and isinstance(self._events[-2], ClickEvent)
                        and self._events[-1].pressed is False
                        and self._events[-2].pressed is True):
                    del self._events[-2:]
                # Anchors the replayed path smoothly at the original
                # click position before continuing into the real
                # recorded curve, so replay moves press -> (brief
                # pause) -> drag exactly like the original gesture,
                # rather than warping straight from the click point to
                # wherever the second press happened to land.
                path = [[orig_press_t, float(orig_press_x), float(orig_press_y)]] + path
                self._events.append(DragEvent(
                    t=orig_press_t, start_x=int(orig_press_x), start_y=int(orig_press_y),
                    end_x=int(x), end_y=int(y), button=btn_name,
                    path=path, start_context=orig_press_ctx, end_context=end_ctx,
                ))
            else:
                self._events.append(DragEvent(
                    t=press_t, start_x=int(press_x), start_y=int(press_y),
                    end_x=int(x), end_y=int(y), button=btn_name,
                    path=path, start_context=press_ctx, end_context=end_ctx,
                ))
        else:
            self._events.append(ClickEvent(
                t=press_t, x=int(press_x), y=int(press_y),
                button=btn_name, pressed=True, context=press_ctx,
            ))
            self._events.append(ClickEvent(
                t=self._now(), x=int(x), y=int(y),
                button=btn_name, pressed=False, context=end_ctx,
            ))
            # This click just became eligible to be the *source* half
            # of a future coalesce, in case a tap-and-hold-drag follows
            # immediately after it (see the press branch above). Stores
            # this click's own *press* info (what a merged DragEvent
            # would need to start from) alongside its release info
            # (what the next press is compared against for proximity/
            # timing) -- see the press branch's own unpacking of this
            # same tuple shape.
            self._pending_coalesce_click[button] = (
                press_t, press_x, press_y, press_ctx,
                self._now(), float(x), float(y))

    def _on_scroll(self, x, y, dx, dy):
        """pynput.mouse.Listener's own on_scroll callback -- fired once
        per discrete OS-reported wheel/trackpad tick, wired into the
        same Listener instance as on_click/on_move (see start() above),
        not a separate listener or thread. Appends a ScrollEvent
        directly to self._events in the exact position it occurs in
        the overall chronological stream, the same way _on_click and
        _on_key_press append their own events -- so a recording with
        scroll interleaved between clicks/moves/keys replays in that
        same interleaved order, at its own recorded relative timing.

        dx/dy are passed straight through from pynput, unmodified --
        see events.py's own ScrollEvent docstring for exactly what
        those mean and what does/doesn't affect their replayed
        magnitude."""
        if self._paused:
            return
        if not self.capture_mouse_events:
            return
        if is_own_window_at(x, y):
            # Same self-window exclusion as _on_click -- scrolling the
            # app's own UI (e.g. a long settings panel) during a live
            # recording must not itself become a recorded step.
            return
        self._flush_pending_text()
        self._flush_pending_move()
        ctx = self._lookup_context(x, y)
        self._events.append(ScrollEvent(
            t=self._now(), x=int(x), y=int(y),
            dx=float(dx), dy=float(dy), context=ctx,
        ))

    def _on_move(self, x, y):
        if self._paused:
            return
        if not self.capture_mouse_events:
            return
        # Drag-path sampling happens unconditionally, regardless of
        # capture_mouse_moves -- that setting is specifically about
        # *idle* mouse wandering (see the free-move branch below), not
        # about a drag that's already being recorded as its own
        # explicit DragEvent. Gating both on the same flag used to mean
        # unchecking "Record mouse movements" silently flattened every
        # drag -- including something like dragging a scrollbar thumb,
        # a slider, or a text selection -- down to a straight 2-point
        # line (the press point straight to the release point), with
        # every real intermediate position lost. That's often enough
        # to make the drag not work at all on replay: a lot of custom
        # UI widgets (scrollbars especially, particularly in web pages)
        # only update their own state in response to the intermediate
        # mousemove events a real drag generates, and never see any of
        # those if replay just teleports from start straight to end.
        now = self._now()
        if self._drag_paths:
            # A button is held -- this movement belongs to that drag's
            # path (see _on_click), not free movement.
            for button, path in self._drag_paths.items():
                if now - path[-1][0] < _PATH_MIN_INTERVAL_SECONDS:
                    continue
                if len(path) >= _PATH_MAX_POINTS:
                    continue
                path.append([now, float(x), float(y)])
            return

        if not self.capture_mouse_moves:
            return
        # Time-based, not distance-based: the cost we're protecting
        # against is CALLBACK FREQUENCY (see the comment on
        # _PATH_MIN_INTERVAL_SECONDS above), which distance filtering
        # doesn't bound -- slow movement still calls this constantly.
        # This check must stay as cheap as possible since it runs on
        # every single OS-reported movement sample, throttled or not.

        # No button held: ordinary mouse movement. Accumulate into the
        # current free-move run, same throttling/cap as a drag path.
        # Flushed into a MoveEvent by _flush_pending_move, called at the
        # start of every other event handler and at stop().
        if self._pending_move_path:
            if now - self._pending_move_path[-1][0] < _PATH_MIN_INTERVAL_SECONDS:
                return
            if len(self._pending_move_path) >= _PATH_MAX_POINTS:
                return
        self._pending_move_path.append([now, float(x), float(y)])

    def _flush_pending_move(self):
        if len(self._pending_move_path) >= 2:
            last_x, last_y = self._pending_move_path[-1][1], self._pending_move_path[-1][2]
            # Self-window exclusion, checked once here rather than per
            # sample in _on_move -- that handler runs on every single
            # OS-reported movement callback and is deliberately kept
            # as cheap as possible (see its own comment), so an OS-
            # level window lookup there would be a real, avoidable
            # cost paid many times a second. Checking once here, using
            # where the movement run actually ended up, is a
            # reasonable, much cheaper compromise: idle mouse-
            # wandering that happens to end up hovering the app's own
            # window gets excluded; wandering that passes briefly
            # through it mid-path but ends up back over a real window
            # doesn't -- a smaller, purely cosmetic gap (idle movement
            # doesn't perform an action the way a click does) that's
            # worth accepting for not slowing down every mouse sample
            # during a recording.
            if not is_own_window_at(last_x, last_y):
                ctx = self._lookup_context(last_x, last_y)
                self._events.append(MoveEvent(
                    t=self._pending_move_path[0][0],
                    path=self._pending_move_path,
                    context=ctx,
                ))
        self._pending_move_path = []

    def _on_key_press(self, key):
        if self._paused:
            return
        if not self.capture_keyboard_events:
            return
        name, printable_char = self._key_name(key)
        self._flush_pending_move()

        # Self-window exclusion (see _on_click's own comment on the
        # same idea for clicks) -- checked once per call, not touched
        # again below, since every branch from here on needs the same
        # answer. Modifier state (_held_modifiers) is still tracked
        # normally even when this is true: a modifier can stay
        # physically held across a focus change (e.g. holding Ctrl
        # while alt-tabbing), and later keystrokes in a REAL window
        # need that state to still be physically accurate regardless
        # of what's focused right now. Only the recorded EVENT (and,
        # for non-modifier keys, the typed-text/pending-key buffers)
        # is what actually gets skipped.
        own_window = is_own_window_focused()

        canonical_mod = _MODIFIER_CANONICAL.get(name)
        if canonical_mod is not None:
            self._held_modifiers.add(canonical_mod)
            if own_window:
                return
            self._flush_pending_text()
            self._events.append(KeyEvent(t=self._now(), key=name, pressed=True))
            return

        if own_window:
            return

        # Any modifier besides bare Shift changes what this keypress means:
        # e.g. Ctrl+S is the shortcut "Save", not the letter "s". pynput
        # still often reports a `key.char` in this situation (typically an
        # ASCII control character, not the letter itself) -- treating that
        # as printable text is exactly how "Ctrl+S" was silently turning
        # into an invisible, empty-looking "Typed \"\"" step. Whenever a
        # blocking modifier is held, record a combo KeyEvent instead of
        # touching the typed-text buffer at all.
        blocking_mods = self._held_modifiers - {"shift"}
        if blocking_mods:
            self._flush_pending_text()
            combo_key = _decode_combo_key(name, printable_char)
            # Suppress OS auto-repeat only for unresolvable vendor codes
            # (e.g. the "<255>" touchpad-gesture noise burst from the
            # original bug report) -- a real key held down, or repeated
            # taps, must each still be recorded individually below, or
            # legitimate repeats (e.g. Ctrl+held-arrow) get silently lost.
            if _VENDOR_KEYCODE_RE.match(name) and name == self._held_nonprintable_key:
                return
            self._held_nonprintable_key = name
            self._events.append(KeyEvent(
                t=self._now(), key=combo_key, pressed=True,
                modifiers=sorted(blocking_mods),
            ))
            return

        if printable_char is not None:
            if not self._pending_text:
                self._pending_text_start_t = self._now()
                self._pending_text_context = None
            self._pending_text.append(printable_char)
            self._pending_text_times.append(self._now())
        else:
            # Same reasoning as above: only collapse genuine vendor-code
            # noise, never a real key. Holding Enter to add several blank
            # lines, or Backspace to delete a run of characters, must
            # record every individual press -- see the note above.
            if _VENDOR_KEYCODE_RE.match(name) and name == self._held_nonprintable_key:
                return
            self._held_nonprintable_key = name
            self._flush_pending_text()
            self._events.append(KeyEvent(t=self._now(), key=name, pressed=True))

    def _on_key_release(self, key):
        if self._paused:
            return
        if not self.capture_keyboard_events:
            return
        name, printable_char = self._key_name(key)

        # Same self-window exclusion as _on_key_press -- see that
        # method's own comment for the full reasoning, including why
        # this is intentionally NOT paired against whatever happened
        # at press time the way mouse buttons are (see _on_click's own
        # _own_window_presses tracking): the rare case where a key was
        # pressed in a real window but released after focus moved to
        # the app's own window leaves an unmatched "pressed=True" in
        # the saved recording -- the same already-accepted shape
        # Recorder.stop() itself produces for any key still physically
        # held when a recording ends, not a new failure mode.
        own_window = is_own_window_focused()

        canonical_mod = _MODIFIER_CANONICAL.get(name)
        if canonical_mod is not None:
            self._held_modifiers.discard(canonical_mod)
            if own_window:
                return
            self._events.append(KeyEvent(t=self._now(), key=name, pressed=False))
            return

        if name == self._held_nonprintable_key:
            self._held_nonprintable_key = None

        if own_window:
            return

        # Mirror the press-side logic: while a blocking modifier (Ctrl/Alt)
        # is still held, this release belongs to a combo key (e.g. the "S"
        # in Ctrl+S), not typed text -- even though pynput reports the
        # same control character here as on press. Without this check,
        # the release was being silently dropped (matched the "printable,
        # so ignore" branch below), leaving the key permanently "held" as
        # far as playback's virtual keyboard is concerned.
        blocking_mods = self._held_modifiers - {"shift"}
        if blocking_mods:
            combo_key = _decode_combo_key(name, printable_char)
            self._events.append(KeyEvent(
                t=self._now(), key=combo_key, pressed=False,
                modifiers=sorted(blocking_mods),
            ))
            return

        if printable_char is None:
            self._events.append(KeyEvent(t=self._now(), key=name, pressed=False))

    def _key_name(self, key):
        """Returns (name, printable_char_or_None)."""
        try:
            if key.char is not None:
                # Windows pynput backend: when Ctrl is held, ToUnicode/
                # ToAscii resolves key.char to the CONTROL CHARACTER a
                # Ctrl+Letter combo classically produces (Ctrl+A=0x01,
                # Ctrl+I=0x09/Tab, Ctrl+Z=0x1a, ...), not the plain
                # letter itself -- confirmed as a real, not just
                # theoretical, bug: this silently broke BOTH recording
                # a genuine Ctrl+Letter keyboard shortcut as part of a
                # task (stored as an unrecognizable raw control
                # character instead of, say, "i") AND Screen IR's own
                # hotkey-stripping (webui_app.py's strip_keys_near call
                # matching against "i", the hotkey's own letter, never
                # actually found the control character this recorded
                # instead, leaving it in the output and describe.py
                # unable to name it). Reversed back to the intended
                # letter here, at the source, rather than patched
                # around in every caller that cares what letter was
                # actually pressed. Not treated as printable typed text
                # either (the second return value) -- a Ctrl-held combo
                # is a shortcut, not something that belongs grouped
                # into a typed sentence.
                if ("ctrl" in self._held_modifiers and len(key.char) == 1
                        and 1 <= ord(key.char) <= 26):
                    return chr(ord(key.char) + 96), None  # 0x01->'a', 0x09->'i', 0x1a->'z'
                return key.char, key.char
        except AttributeError:
            pass
        # Fallback for OEM/punctuation keys (=, -, [, ], ;, ', etc): when a
        # modifier like Ctrl is held, pynput's Windows backend often
        # reports key.char as None for these even though the key itself
        # is perfectly ordinary -- leaving only the virtual-key code to
        # identify it. Without this, a shortcut like Ctrl++ (zoom, which
        # is physically Ctrl+Shift+=) would have its "=" key fall through
        # to an unnamed vendor code and get silently dropped on playback
        # (vendor codes can't be replayed -- see _VENDOR_KEYCODE_RE).
        vk = getattr(key, "vk", None)
        if vk in _OEM_VK_CHARS:
            shifted = "shift" in self._held_modifiers
            ch = _OEM_VK_CHARS_SHIFTED[vk] if shifted else _OEM_VK_CHARS[vk]
            return ch, ch
        # Same idea, for plain LETTER keys (A-Z) specifically -- a
        # separate, additional gap from the Ctrl+Letter-control-
        # character fix above: that fix handles key.char resolving to
        # a CONTROL CHARACTER (plain Ctrl+Letter), but confirmed as a
        # real, different failure mode when MULTIPLE modifiers are held
        # TOGETHER (Ctrl+Alt+Shift -- exactly what this app's own
        # hotkeys use): pynput's Windows backend can suppress .char
        # resolution ENTIRELY for the letter in that case, reporting
        # key.char as None rather than a control character at all --
        # meaning the letter never reaches the branch above, and used
        # to fall all the way through to the raw, unnamed vendor-code
        # name ("<73>") instead, showing up as an unrecognized device
        # key in Describe and silently defeating Screen IR's own
        # hotkey-stripping, which was specifically looking for the
        # plain letter. VK codes for A-Z match their own uppercase
        # ASCII values directly (VK 65='A' ... VK 90='Z'), so this is
        # a simple, exact reversal, not a guess.
        if vk is not None and 65 <= vk <= 90:
            return chr(vk + 32), None  # 65+32=97='a', 73+32=105='i', 90+32=122='z'
        name = str(key).replace("Key.", "")
        return name, None
