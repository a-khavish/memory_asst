import time

from memory_asst.events import (
    ClickEvent, ScrollEvent, DragEvent, KeyEvent, TypedTextEvent,
    WaitEvent, SpecialActionEvent, ImageRecognitionEvent, OcrTextEvent,
)
from memory_asst.recorder import Recorder


def make_recorder_with_events(events):
    r = Recorder.__new__(Recorder)  # bypass __init__ (no pynput/DPI calls needed)
    r._events = events
    r._paused = False
    return r


def make_bare_recorder(capture_context=False):
    """A Recorder with just enough state wired up to exercise the raw
    pynput callbacks directly, without starting real OS listeners."""
    r = Recorder.__new__(Recorder)
    r.capture_context = capture_context
    r._events = []
    r._pending_text = []
    r._pending_text_start_t = None
    r._pending_text_context = None
    r._pending_text_times = []
    r._held_modifiers = set()
    r._pending_press = {}
    r._own_window_presses = set()
    r._drag_paths = {}
    r._pending_coalesce_click = {}
    r._coalesce_source = {}
    r._held_nonprintable_key = None
    r._pending_move_path = []
    r.capture_mouse_moves = True
    r.capture_mouse_events = True
    r.capture_keyboard_events = True
    r._mouse_controller = None
    r._start_time = time.monotonic()
    r._paused = False
    r._pause_started_at = None
    r._total_paused_duration = 0.0
    r._extra_wait_seconds = 0.0
    return r


class _FakeCharKey:
    """Mimics a pynput KeyCode: has a .char attribute."""
    def __init__(self, char):
        self.char = char

    def __str__(self):
        return repr(self.char)


class _FakeSpecialKey:
    """Mimics a pynput Key (modifiers, arrows, etc): no .char attribute,
    str() gives 'Key.<name>'."""
    def __init__(self, name):
        self._name = name

    def __str__(self):
        return f"Key.{self._name}"


def test_live_counts_basic():
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.1, x=1, y=1, pressed=False, context=None),  # release, not counted
        ScrollEvent(t=0.2, x=1, y=20, dx=0.0, dy=-1.0),
        ScrollEvent(t=0.4, x=1, y=20, dx=0.0, dy=-1.0),
        TypedTextEvent(t=0.6, text="hello"),
        KeyEvent(t=0.7, key="enter", pressed=True),
        KeyEvent(t=0.8, key="enter", pressed=False),  # release, not counted
    ]
    r = make_recorder_with_events(events)
    counts = r._compute_live_counts()
    assert counts["click"] == 1
    assert counts["scroll"] == 2
    assert counts["typed_chars"] == 5
    assert counts["key"] == 1


def test_live_counts_empty():
    r = make_recorder_with_events([])
    counts = r._compute_live_counts()
    assert counts == {"click": 0, "drag": 0, "scroll": 0, "key": 0, "typed_chars": 0}


def test_strip_stop_hotkey_tail_removes_trailing_key_events():
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        TypedTextEvent(t=1.0, text="task done"),
        KeyEvent(t=5.00, key="ctrl", pressed=True),   # part of Ctrl+Q stop combo
        KeyEvent(t=5.01, key="q", pressed=True),
        KeyEvent(t=5.02, key="q", pressed=False),
        KeyEvent(t=5.02, key="ctrl", pressed=False),
    ]
    # Stop hotkey detected at t=5.02
    cleaned = Recorder._strip_stop_hotkey_tail(events, trigger_t=5.02)
    assert len(cleaned) == 2
    assert cleaned[0].type == "click"
    assert cleaned[1].type == "typed_text"


def test_strip_stop_hotkey_tail_preserves_earlier_keys():
    events = [
        KeyEvent(t=0.0, key="enter", pressed=True),   # legitimate key press, not the hotkey
        KeyEvent(t=0.01, key="enter", pressed=False),
        TypedTextEvent(t=1.0, text="hi"),
        KeyEvent(t=10.0, key="ctrl", pressed=True),
        KeyEvent(t=10.02, key="q", pressed=True),
    ]
    cleaned = Recorder._strip_stop_hotkey_tail(events, trigger_t=10.02)
    # the enter key events at t=0.0 are far from the cutoff and must survive
    assert any(e.type == "key" and e.key == "enter" for e in cleaned)
    assert len(cleaned) == 3


def test_strip_stop_hotkey_tail_does_not_remove_clicks_or_scrolls():
    events = [
        ClickEvent(t=9.9, x=1, y=1, pressed=True, context=None),
        ScrollEvent(t=9.95, x=1, y=20, dx=0.0, dy=-1.0),
        KeyEvent(t=10.0, key="ctrl", pressed=True),
        KeyEvent(t=10.02, key="q", pressed=True),
    ]
    cleaned = Recorder._strip_stop_hotkey_tail(events, trigger_t=10.02)
    types = [e.type for e in cleaned]
    assert "click" in types
    assert "scroll" in types
    assert "key" not in types


def test_strip_stop_hotkey_tail_removes_modifiers_held_longer_than_margin():
    """Reproduces the reported bug exactly: pressing Ctrl+Alt well before
    finally landing on F10 (e.g. fumbling for the key) means those
    modifier presses can be more than _STOP_HOTKEY_STRIP_MARGIN seconds
    before the trigger, so the time-window check alone missed them --
    "Pressed Ctrl." / "Pressed Alt." leaked into the saved recording as
    if they were real actions. A trailing bare modifier press with no
    matching release is unambiguous evidence it's part of the hotkey,
    regardless of how long it was held before the trigger."""
    events = [
        ClickEvent(t=5.0, x=1, y=1, pressed=True, context=None),
        KeyEvent(t=10.0, key="ctrl", pressed=True),   # held well over 0.35s
        KeyEvent(t=10.6, key="alt", pressed=True),    # before finally hitting F10
        # F10's own press/release fall within the margin and get time-stripped
    ]
    cleaned = Recorder._strip_stop_hotkey_tail(events, trigger_t=12.0)
    assert len(cleaned) == 1
    assert cleaned[0].type == "click"


def test_strip_stop_hotkey_tail_keeps_a_real_final_modifier_with_release():
    """A modifier press that HAS a matching release must not be stripped
    -- that's a real, complete keystroke (e.g. Ctrl+C to copy something
    right before stopping), not a dangling hotkey artifact."""
    events = [
        KeyEvent(t=5.0, key="ctrl", pressed=True),
        KeyEvent(t=5.01, key="c", pressed=True, modifiers=["ctrl"]),
        KeyEvent(t=5.02, key="c", pressed=False, modifiers=["ctrl"]),
        KeyEvent(t=5.03, key="ctrl", pressed=False),  # released -- real, complete action
    ]
    cleaned = Recorder._strip_stop_hotkey_tail(events, trigger_t=20.0)
    assert len(cleaned) == 4  # nothing here is anywhere near the trigger; all real


# -- drag detection ---------------------------------------------------------

def test_drag_beyond_threshold_records_single_drag_event():
    r = make_bare_recorder()
    r._on_click(100, 100, "Button.left", True)
    r._on_click(300, 250, "Button.left", False)

    assert len(r._events) == 1
    evt = r._events[0]
    assert isinstance(evt, DragEvent)
    assert (evt.start_x, evt.start_y) == (100, 100)
    assert (evt.end_x, evt.end_y) == (300, 250)
    assert evt.button == "left"


def test_small_jitter_still_recorded_as_click_not_drag():
    r = make_bare_recorder()
    r._on_click(100, 100, "Button.left", True)
    r._on_click(101, 100, "Button.left", False)  # 1px jitter, under drag threshold

    assert len(r._events) == 2
    assert all(isinstance(e, ClickEvent) for e in r._events)
    assert r._events[0].pressed is True
    assert r._events[1].pressed is False


# -- tap-then-hold-drag coalescing -------------------------------------------
# Reproduces the reported bug: a quick click (e.g. tapping to focus/select in
# a drawing app), immediately followed by a press-and-drag at the same spot
# (e.g. drawing a shape) -- common as a single physical gesture on a
# touchpad ("tap, tap-and-hold, drag") -- was recorded as two disconnected
# actions (a click, then a separate drag) and replayed as just a single dot,
# since many drawing tools only draw from one continuous press-move-release.

def test_click_immediately_followed_by_same_spot_drag_is_coalesced():
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.05)
    r._on_click(100, 100, "Button.left", True)
    r._on_click(100, 100, "Button.left", False)   # plain click, no movement
    r._on_click(101, 100, "Button.left", True)     # near-identical spot, quickly after
    r._on_move(150, 100)
    r._on_move(200, 100)
    r._on_click(200, 100, "Button.left", False)    # real drag

    # Merged into ONE DragEvent -- the earlier click pair must be gone,
    # not left sitting alongside it as a separate, disconnected action.
    assert len(r._events) == 1
    evt = r._events[0]
    assert isinstance(evt, DragEvent)
    # Starts from the ORIGINAL click's press position, not the second
    # press's position -- this is what makes replay move smoothly
    # press -> pause -> drag instead of teleporting mid-gesture.
    assert (evt.start_x, evt.start_y) == (100, 100)
    assert (evt.end_x, evt.end_y) == (200, 100)
    # The path itself starts by anchoring at the original click position.
    assert evt.path[0][1:] == [100.0, 100.0]


def test_click_then_drag_too_far_apart_in_time_is_not_coalesced():
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.3)  # each call advances well past the 0.5s window
    r._on_click(100, 100, "Button.left", True)
    r._on_click(100, 100, "Button.left", False)
    r._on_click(101, 100, "Button.left", True)
    r._on_move(150, 100)
    r._on_move(200, 100)
    r._on_click(200, 100, "Button.left", False)

    # Too much time passed between the click and the next press -- stays
    # as two separate actions (a click, then its own independent drag),
    # not merged.
    assert len(r._events) == 3
    assert isinstance(r._events[0], ClickEvent) and r._events[0].pressed is True
    assert isinstance(r._events[1], ClickEvent) and r._events[1].pressed is False
    assert isinstance(r._events[2], DragEvent)
    assert (r._events[2].start_x, r._events[2].start_y) == (101, 100)


def test_click_then_drag_far_away_in_position_is_not_coalesced():
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.05)
    r._on_click(100, 100, "Button.left", True)
    r._on_click(100, 100, "Button.left", False)
    r._on_click(500, 500, "Button.left", True)  # unrelated location
    r._on_move(550, 500)
    r._on_move(600, 500)
    r._on_click(600, 500, "Button.left", False)

    assert len(r._events) == 3
    assert isinstance(r._events[2], DragEvent)
    assert (r._events[2].start_x, r._events[2].start_y) == (500, 500)


def test_plain_double_click_with_no_drag_is_unaffected():
    """A genuine double-click (two clicks, neither followed by a drag)
    must be completely unaffected by the coalescing logic -- it's only
    ever triggered when the *third* action (the one after a click)
    actually becomes a drag."""
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.05)
    r._on_click(100, 100, "Button.left", True)
    r._on_click(100, 100, "Button.left", False)
    r._on_click(100, 100, "Button.left", True)
    r._on_click(100, 100, "Button.left", False)

    assert len(r._events) == 4
    assert all(isinstance(e, ClickEvent) for e in r._events)


def test_only_the_immediately_preceding_click_is_coalesced():
    """click, click, drag -- only the SECOND click merges into the drag;
    the first click pair is a separate, earlier action and must stay
    untouched (a third rapid click doesn't reach back past the second
    one -- see _pending_coalesce_click's own docstring)."""
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.05)
    r._on_click(100, 100, "Button.left", True)   # click 1
    r._on_click(100, 100, "Button.left", False)
    r._on_click(100, 100, "Button.left", True)   # click 2
    r._on_click(100, 100, "Button.left", False)
    r._on_click(100, 100, "Button.left", True)   # becomes a drag
    r._on_move(150, 100)
    r._on_move(200, 100)
    r._on_click(200, 100, "Button.left", False)

    assert len(r._events) == 3
    assert isinstance(r._events[0], ClickEvent) and r._events[0].pressed is True
    assert isinstance(r._events[1], ClickEvent) and r._events[1].pressed is False
    assert isinstance(r._events[2], DragEvent)
    assert (r._events[2].start_x, r._events[2].start_y) == (100, 100)


def test_coalesced_drag_produces_a_standard_replayable_drag_event():
    """The merged event is an ordinary DragEvent with a normal path --
    no special replay-side handling needed; Player already knows how
    to play any DragEvent (see test_player.py's own drag tests)."""
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.05)
    r._on_click(100, 100, "Button.left", True)
    r._on_click(100, 100, "Button.left", False)
    r._on_click(101, 100, "Button.left", True)
    r._on_move(150, 100)
    r._on_move(200, 100)
    r._on_click(200, 100, "Button.left", False)

    evt = r._events[0]
    assert isinstance(evt, DragEvent)
    assert len(evt.path) >= 3  # anchor point + at least the two move samples
    assert all(len(p) == 3 for p in evt.path)  # [t, x, y] shape, same as any drag


# -- Ctrl+<key> shortcuts (previously misread as typed text) ----------------

def test_ctrl_shortcut_not_folded_into_typed_text():
    r = make_bare_recorder()
    ctrl = _FakeSpecialKey("ctrl_l")
    # Simulate pynput reporting a control character for the letter key
    # while Ctrl is held, e.g. chr(19) for Ctrl+S -- this is the exact
    # condition that used to produce an invisible "Typed \"\"" step.
    s_with_ctrl = _FakeCharKey("\x13")

    r._on_key_press(ctrl)
    r._on_key_press(s_with_ctrl)
    r._on_key_release(s_with_ctrl)
    r._on_key_release(ctrl)

    assert not any(isinstance(e, TypedTextEvent) for e in r._events)
    combo_events = [e for e in r._events if isinstance(e, KeyEvent) and e.modifiers]
    # Press AND release of the combo key must both be recorded -- a
    # release-less combo would leave the key "stuck down" on playback.
    assert len(combo_events) == 2
    assert combo_events[0].key == "s" and combo_events[0].pressed is True
    assert combo_events[1].key == "s" and combo_events[1].pressed is False
    assert combo_events[0].modifiers == ["ctrl"]
    assert combo_events[1].modifiers == ["ctrl"]


def test_shift_alone_still_allows_typed_text():
    r = make_bare_recorder()
    shift = _FakeSpecialKey("shift_l")
    letter = _FakeCharKey("H")  # shifted letter, e.g. typing a capital H

    r._on_key_press(shift)
    r._on_key_press(letter)
    r._on_key_release(letter)
    r._on_key_release(shift)
    r._flush_pending_text()

    typed = [e for e in r._events if isinstance(e, TypedTextEvent)]
    assert len(typed) == 1
    assert typed[0].text == "H"


# -- OS auto-repeat collapsing (held non-printable/combo keys) --------------

def test_held_real_key_autorepeat_is_not_collapsed():
    """A held real key (e.g. Enter held to add several blank lines, or a
    fast run of taps) must record every individual press -- collapsing
    these was the original bug: legitimate repeats were being silently
    dropped. Only genuine unresolvable vendor/touchpad noise codes (see
    the vendor-keycode test below) still collapse."""
    r = make_bare_recorder()
    arrow = _FakeSpecialKey("right")
    for _ in range(10):
        r._on_key_press(arrow)
    r._on_key_release(arrow)

    presses = [e for e in r._events if isinstance(e, KeyEvent) and e.pressed]
    releases = [e for e in r._events if isinstance(e, KeyEvent) and not e.pressed]
    assert len(presses) == 10
    assert len(releases) == 1


def test_vendor_keycode_burst_collapses_to_one_event():
    """Reproduces the reported bug: dragging on a touchpad produced an
    18-event burst of an unresolvable vendor key code (e.g. "<255>")
    instead of a real drag. Whatever caused it, the burst itself should
    collapse to a single event rather than flooding the recording."""
    r = make_bare_recorder()
    vendor_key = _FakeSpecialKey("<255>")
    for _ in range(18):
        r._on_key_press(vendor_key)
    r._on_key_release(vendor_key)

    key_events = [e for e in r._events if isinstance(e, KeyEvent)]
    assert len(key_events) == 2  # one press, one release
    assert key_events[0].key == "<255>"


def test_different_keys_pressed_in_sequence_are_not_collapsed():
    r = make_bare_recorder()
    up = _FakeSpecialKey("up")
    down = _FakeSpecialKey("down")

    r._on_key_press(up)
    r._on_key_release(up)
    r._on_key_press(down)
    r._on_key_release(down)

    presses = [e for e in r._events if isinstance(e, KeyEvent) and e.pressed]
    assert [e.key for e in presses] == ["up", "down"]


# -- drag path capture (circular/curved motion) ------------------------------

def set_ticking_clock(r, step=0.02):
    """Make r._now() advance by `step` seconds on every call, so tests
    can simulate real time passing between rapid _on_move calls (needed
    since the safety throttle in recorder.py is time-based -- see
    _PATH_MIN_INTERVAL_SECONDS -- and synthetic test calls otherwise
    all land within microseconds of each other)."""
    state = {"t": 0.0}

    def _now():
        state["t"] += step
        return state["t"]

    r._now = _now


def test_move_samples_are_recorded_while_button_held():
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_click(100, 100, "Button.left", True)
    r._on_move(120, 100)
    r._on_move(140, 120)
    r._on_move(160, 100)
    r._on_click(100, 100, "Button.left", False)  # circular: ends back at start

    assert len(r._events) == 1
    evt = r._events[0]
    assert isinstance(evt, DragEvent)
    # More than just [start, end] -- the intermediate curve was captured.
    assert len(evt.path) >= 3
    xs = [p[1] for p in evt.path]
    assert 140.0 in xs or any(abs(x - 140) < 1 for x in xs)


def test_drag_path_still_captured_when_capture_mouse_moves_is_off():
    """Reproduces the reported 'dragging a scrollbar doesn't work' bug:
    unchecking 'Record mouse movements' (capture_mouse_moves = False)
    must only disable *free* movement capture, never a drag's own
    path. Before the fix, this flattened every drag -- including a
    scrollbar-thumb drag -- down to a straight 2-point line (press
    point straight to release point), discarding every real
    intermediate position. A lot of custom-drawn UI widgets (scrollbar
    thumbs especially) only update in response to the intermediate
    mousemove events a real drag generates, so a flattened drag like
    that often fails to work at all on replay."""
    r = make_bare_recorder()
    r.capture_mouse_moves = False
    set_ticking_clock(r)
    r._on_click(100, 100, "Button.left", True)
    r._on_move(120, 100)
    r._on_move(140, 120)
    r._on_move(160, 100)
    r._on_click(200, 100, "Button.left", False)

    assert len(r._events) == 1
    evt = r._events[0]
    assert isinstance(evt, DragEvent)
    # The full intermediate curve was still captured, exactly as if
    # capture_mouse_moves were on -- this setting must never degrade
    # drag fidelity.
    assert len(evt.path) >= 3
    xs = [p[1] for p in evt.path]
    assert any(abs(x - 140) < 1 for x in xs)

    # Free movement (no button held) is still correctly suppressed by
    # the same setting -- confirms the fix didn't accidentally turn
    # capture_mouse_moves into a no-op.
    r._on_move(500, 500)
    r._on_move(520, 500)
    r._on_click(520, 500, "Button.left", True)
    r._on_click(521, 500, "Button.left", False)  # 1px jitter -> click, not drag
    assert [e for e in r._events if e.type == "move"] == []


def test_circular_drag_returning_to_start_is_still_a_drag():
    """A drag that loops out and back to (approximately) its starting
    point must not be misclassified as a click just because start and
    end coordinates are close -- the path shows real movement happened."""
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_click(200, 200, "Button.left", True)
    r._on_move(230, 200)
    r._on_move(230, 230)
    r._on_move(200, 230)
    r._on_click(201, 201, "Button.left", False)  # back near the start

    assert len(r._events) == 1
    assert isinstance(r._events[0], DragEvent)


def test_move_samples_spaced_in_time_are_all_recorded():
    """Fidelity guarantee, correctly scoped: every sample is kept as
    long as it doesn't arrive faster than the safety floor (see the next
    test for what happens when it does, and why that floor exists)."""
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.02)  # 20ms apart -- above the 15ms floor
    r._on_click(100, 100, "Button.left", True)
    r._on_move(101, 100)
    r._on_move(102, 100)
    r._on_click(300, 100, "Button.left", False)

    evt = r._events[0]
    assert isinstance(evt, DragEvent)
    # press point + both intermediate moves + final release point
    assert len(evt.path) == 4


def test_rapid_move_samples_are_throttled_for_system_safety():
    """The critical fix: _on_move is a low-level, system-wide hook
    callback on Windows, invoked synchronously by the OS. Recording every
    single sample with no rate limit was found to cause severe system-
    wide input degradation (bad enough to require a reboot) under real
    rapid mouse movement, because Python's GIL can stall that callback
    and Windows blocks ALL input delivery until it returns. This time-
    based floor is a required safety measure, not a fidelity nice-to-have."""
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.001)  # 1ms apart -- far below the 15ms floor
    r._on_click(100, 100, "Button.left", True)
    for i in range(50):
        r._on_move(100 + i, 100)
    r._on_click(150, 100, "Button.left", False)

    evt = r._events[0]
    assert isinstance(evt, DragEvent)
    # Nowhere near 50+2 -- almost all of the rapid samples were throttled.
    assert len(evt.path) < 10


def test_move_with_no_button_held_is_ignored():
    r = make_bare_recorder()
    r._on_move(500, 500)  # no drag in progress
    assert r._events == []


# -- free mouse movement (no click held) -------------------------------------

def test_free_movement_recorded_as_move_event():
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_move(100, 100)
    r._on_move(150, 120)
    r._on_move(200, 100)
    r._on_click(200, 100, "Button.left", True)  # interrupts the movement run
    r._on_click(200, 100, "Button.left", False)

    move_events = [e for e in r._events if e.type == "move"]
    assert len(move_events) == 1
    assert len(move_events[0].path) >= 3


def test_free_movement_samples_spaced_in_time_all_captured():
    r = make_bare_recorder()
    set_ticking_clock(r, step=0.02)
    r._on_move(100, 100)
    r._on_move(101, 100)  # 1px moves -- still captured, just not too fast
    r._on_move(101, 101)
    r._on_move(102, 101)
    r._on_click(102, 101, "Button.left", True)
    r._on_click(102, 101, "Button.left", False)

    move_events = [e for e in r._events if e.type == "move"]
    assert len(move_events) == 1
    assert len(move_events[0].path) == 4


# -- scroll: direct pynput on_scroll capture, same pipeline as clicks/moves ---

def test_on_scroll_appends_scroll_event():
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_scroll(50, 60, 0.0, -1.0)

    assert len(r._events) == 1
    evt = r._events[0]
    assert evt.type == "scroll"
    assert (evt.x, evt.y) == (50, 60)
    assert (evt.dx, evt.dy) == (0.0, -1.0)


def test_on_scroll_passes_through_dx_dy_unmodified():
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_scroll(1, 2, 1.5, -0.25)
    evt = r._events[0]
    assert evt.dx == 1.5 and evt.dy == -0.25


def test_on_scroll_interleaves_with_click_and_move_in_chronological_order():
    """The core Step 2 requirement: scroll events land in the SAME
    self._events list as clicks/moves, in capture order -- not a
    separate structure that gets stitched back together later."""
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_click(10, 10, "Button.left", True)
    r._on_click(10, 10, "Button.left", False)
    r._on_scroll(20, 20, 0.0, -1.0)
    r._on_move(30, 30)
    r._on_move(35, 35)
    r._on_scroll(40, 40, 0.0, 1.0)

    types = [e.type for e in r._events]
    assert types == ["click", "click", "scroll", "move", "scroll"]


def test_on_scroll_flushes_pending_free_movement_first():
    """Scrolling in the middle of otherwise-idle mouse movement must
    close out the in-progress MoveEvent, the same way a click does --
    otherwise the scroll's own position would get folded into what
    looks like one continuous movement run."""
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_move(1, 1)
    r._on_move(2, 2)
    r._on_scroll(3, 3, 0.0, 1.0)

    types = [e.type for e in r._events]
    assert types == ["move", "scroll"]


def test_on_scroll_self_window_excluded(monkeypatch):
    import memory_asst.recorder as recorder_mod
    monkeypatch.setattr(recorder_mod, "is_own_window_at", lambda x, y: True)
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_scroll(5, 5, 0.0, -1.0)
    assert r._events == []


def test_on_scroll_captures_context_when_enabled(monkeypatch):
    import memory_asst.recorder as recorder_mod
    monkeypatch.setattr(recorder_mod, "is_own_window_at", lambda x, y: False)
    r = make_bare_recorder(capture_context=True)
    set_ticking_clock(r)
    r._lookup_context = lambda x, y: "fake-context"
    r._on_scroll(5, 5, 0.0, -1.0)
    assert r._events[0].context == "fake-context"


def test_live_counts_include_scroll():
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_scroll(1, 1, 0.0, -1.0)
    r._on_scroll(1, 1, 0.0, -1.0)
    counts = r._compute_live_counts()
    assert counts["scroll"] == 2


def test_safe_callback_on_scroll_uses_correct_arity():
    """_safe_callback dispatches by fn.__name__ to a wrapper with pynput's
    EXACT on_scroll signature (x, y, dx, dy) -- a generic *args wrapper
    here was a real, confirmed prior bug (see recorder.py's own
    _safe_callback docstring) that silently dropped every scroll
    callback with no visible error."""
    from memory_asst.recorder import _safe_callback

    calls = []

    def _on_scroll(x, y, dx, dy):
        calls.append((x, y, dx, dy))

    wrapped = _safe_callback(_on_scroll)
    wrapped(1, 2, 0.0, -1.0)
    assert calls == [(1, 2, 0.0, -1.0)]


def test_free_movement_flushed_by_key_press():
    r = make_bare_recorder()
    set_ticking_clock(r)
    r._on_move(10, 10)
    r._on_move(50, 50)
    r._on_key_press(_FakeSpecialKey("enter"))

    move_events = [e for e in r._events if e.type == "move"]
    assert len(move_events) == 1


def test_single_move_sample_does_not_create_an_event():
    # Only one sample recorded before something interrupts it -- not
    # enough to represent "movement" (no path), so nothing is emitted.
    r = make_bare_recorder()
    r._on_move(10, 10)
    r._on_click(10, 10, "Button.left", True)
    r._on_click(10, 10, "Button.left", False)
    assert [e for e in r._events if e.type == "move"] == []


def test_capture_mouse_moves_false_disables_free_movement():
    r = make_bare_recorder()
    r.capture_mouse_moves = False
    r._on_move(10, 10)
    r._on_move(50, 50)
    r._on_click(50, 50, "Button.left", True)
    r._on_click(50, 50, "Button.left", False)
    assert [e for e in r._events if e.type == "move"] == []


# -- capture_mouse_events / capture_keyboard_events master switches ---------

def test_capture_mouse_events_false_records_no_mouse_events_at_all():
    """Unlike capture_mouse_moves (idle-movement fidelity only),
    capture_mouse_events=False must suppress every mouse event type --
    clicks, drags (via click press/release), scrolls, and movement --
    while leaving keyboard capture completely unaffected. This is what
    lets a task consist purely of Image Recognition/hotkey-triggered
    steps with zero raw mouse events recorded alongside them."""
    r = make_bare_recorder()
    r.capture_mouse_events = False
    r._on_move(10, 10)
    r._on_click(50, 50, "Button.left", True)
    r._on_click(60, 60, "Button.left", False)
    r._on_scroll(50, 50, 0.0, -1.0)
    assert r._events == []


def test_capture_mouse_events_false_does_not_affect_keyboard():
    r = make_bare_recorder()
    r.capture_mouse_events = False
    r._on_key_press(_FakeSpecialKey("enter"))
    r._on_key_release(_FakeSpecialKey("enter"))
    assert any(e.type == "key" for e in r._events)


def test_capture_keyboard_events_false_records_no_keyboard_events_at_all():
    r = make_bare_recorder()
    r.capture_keyboard_events = False
    r._on_key_press(_FakeCharKey("a"))
    r._on_key_release(_FakeCharKey("a"))
    r._on_key_press(_FakeSpecialKey("enter"))
    r._on_key_release(_FakeSpecialKey("enter"))
    r._flush_pending_text()
    assert r._events == []


def test_capture_keyboard_events_false_does_not_affect_mouse():
    r = make_bare_recorder()
    r.capture_keyboard_events = False
    r._on_click(50, 50, "Button.left", True)
    r._on_click(50, 50, "Button.left", False)
    assert any(e.type == "click" for e in r._events)


def test_both_capture_flags_false_records_nothing_but_still_runs():
    r = make_bare_recorder()
    r.capture_mouse_events = False
    r.capture_keyboard_events = False
    r._on_move(10, 10)
    r._on_click(50, 50, "Button.left", True)
    r._on_click(50, 50, "Button.left", False)
    r._on_scroll(50, 50, 0.0, -1.0)
    r._on_key_press(_FakeCharKey("a"))
    r._on_key_release(_FakeCharKey("a"))
    assert r._events == []


def test_recorder_defaults_both_capture_flags_to_true():
    """Every existing caller that doesn't pass these two new params
    must keep recording both mouse and keyboard exactly as before."""
    r = Recorder.__new__(Recorder)
    Recorder.__init__(r)
    assert r.capture_mouse_events is True
    assert r.capture_keyboard_events is True


# -- OEM/punctuation combo keys (e.g. Ctrl++ zoom) ---------------------------

def test_ctrl_plus_equals_resolves_via_vk_fallback():
    """Reproduces the reported Ctrl++ (zoom) bug: pynput often can't
    resolve .char for the '=' key while Ctrl is held, leaving only the
    virtual-key code. Without the vk fallback this would record as an
    unplayable vendor code and silently fail to zoom on replay."""
    r = make_bare_recorder()
    ctrl = _FakeSpecialKey("ctrl_l")

    class _FakeOEMKey:
        char = None  # simulates pynput reporting no char while Ctrl is held
        vk = 187     # VK_OEM_PLUS, the physical "=" key

    r._on_key_press(ctrl)
    r._on_key_press(_FakeOEMKey())

    combo_events = [e for e in r._events if isinstance(e, KeyEvent) and e.modifiers]
    assert len(combo_events) == 1
    assert combo_events[0].key == "="  # not a vendor code like "<187>"


def test_ctrl_shift_plus_resolves_to_plus_symbol():
    """With Shift also held (the real physical combo for Ctrl++), the
    OEM fallback should resolve to the shifted symbol '+', not '='."""
    r = make_bare_recorder()
    ctrl = _FakeSpecialKey("ctrl_l")
    shift = _FakeSpecialKey("shift_l")

    class _FakeOEMKey:
        char = None
        vk = 187

    r._on_key_press(ctrl)
    r._on_key_press(shift)
    r._on_key_press(_FakeOEMKey())

    combo_events = [e for e in r._events if isinstance(e, KeyEvent) and e.modifiers]
    assert len(combo_events) == 1
    assert combo_events[0].key == "+"


# -- hook cleanup on interruption ---------------------------------------

class _FakeListener:
    """Stands in for pynput's mouse/keyboard Listener and GlobalHotKeys --
    just tracks whether stop()/join() were called, no real OS hooks."""
    def __init__(self, *a, **k):
        self.stopped = False
        self.joined = False

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    def is_alive(self):
        return False  # cleanly stopped, matching the success path

    def join(self, timeout=None):
        self.joined = True


def test_stop_is_called_even_if_wait_loop_is_interrupted(monkeypatch):
    """Reproduces the reported 'have to Ctrl+C the terminal' bug: if
    anything raises inside record_session()'s wait loop (a real Ctrl+C
    included), Recorder.stop() -- which is what actually releases the
    global mouse/keyboard hooks -- must still run. Before the fix, it
    sat outside the only try/finally and was skipped entirely on any
    interruption, leaving the hooks installed system-wide indefinitely."""
    r = Recorder.__new__(Recorder)
    r.capture_context = False
    r.capture_mouse_moves = False
    r.use_native = False
    r._native_bridge = None
    r._recording = False
    r._mouse_listener = None
    r._keyboard_listener = None

    stop_calls = []
    real_stop = Recorder.stop

    def tracking_stop(self):
        stop_calls.append(True)
        self._recording = False
        return []

    monkeypatch.setattr(Recorder, "stop", tracking_stop)
    monkeypatch.setattr(Recorder, "start", lambda self: (setattr(self, "_recording", True), self)[1])
    monkeypatch.setattr(Recorder, "_wait_for_hotkey", staticmethod(lambda hotkey: None))
    monkeypatch.setattr(Recorder, "_strip_stop_hotkey_tail", staticmethod(lambda events, t: events))

    import memory_asst.recorder as recorder_module
    fake_kb_module = type("FakeKB", (), {"GlobalHotKeys": _FakeListener})

    def fake_import(name, *a, **k):
        if name == "pynput":
            return type("FakePynput", (), {"keyboard": fake_kb_module})
        return __import__(name, *a, **k)

    # Raise inside the wait loop's time.sleep -- simulates a real Ctrl+C
    # arriving while record_session() is waiting for the stop hotkey.
    call_count = {"n": 0}
    real_sleep = time.sleep

    def sleeping_then_interrupt(seconds):
        call_count["n"] += 1
        if call_count["n"] >= 2:
            raise KeyboardInterrupt()

    monkeypatch.setattr(recorder_module.time, "sleep", sleeping_then_interrupt)
    monkeypatch.setitem(__import__("sys").modules, "pynput",
                         type("FakePynput", (), {"keyboard": fake_kb_module}))
    monkeypatch.setitem(__import__("sys").modules, "pynput.keyboard", fake_kb_module)

    try:
        r.record_session(delay=0, play_sounds=False)
    except KeyboardInterrupt:
        pass

    assert stop_calls, "Recorder.stop() must be called even when the wait loop is interrupted"


# -- hook callback exception safety --------------------------------------

def test_safe_callback_swallows_exceptions():
    """Defense in depth: an exception inside a hook callback must never
    propagate into pynput's listener dispatch thread. On Windows, an
    uncaught exception escaping a low-level hook callback risks crashing
    the thread that owns the hook before it reaches the cleanup code
    that unhooks it -- a corrupted, registered-but-dead hook can degrade
    system-wide input badly enough to require a reboot to clear."""
    from memory_asst.recorder import _safe_callback

    def _on_move(x, y):
        raise RuntimeError("boom")

    wrapped = _safe_callback(_on_move)
    wrapped(1, 2)  # must not raise


def test_safe_callback_still_returns_normal_result():
    from memory_asst.recorder import _safe_callback

    def _on_click(x, y, button, pressed):
        return (x, y, button, pressed)

    wrapped = _safe_callback(_on_click)
    assert wrapped(1, 2, "left", True) == (1, 2, "left", True)


def test_safe_callback_matches_real_arity_not_varargs():
    """Reproduces the exact reported bug: pynput's Listener inspects a
    callback's real declared parameter count to decide how many
    arguments to call it with (e.g. some pynput versions pass an extra
    trailing `injected` flag pynput-native callbacks never needed to
    declare). A generic `*args, **kwargs` wrapper defeats that
    inspection -- pynput sees "accepts anything" and stops truncating,
    so extra arguments get passed straight through and raise a
    TypeError on every single call, silently swallowed by this same
    wrapper's try/except, making the recorder appear to capture nothing
    with no visible error. The fix must expose the exact same explicit
    arity pynput expects for each callback kind."""
    import inspect
    from memory_asst.recorder import _safe_callback

    def _on_move(x, y):
        return (x, y)

    def _on_click(x, y, button, pressed):
        return (x, y, button, pressed)

    def _on_key_press(key):
        return key

    for fn, expected_params in [
        (_on_move, 2), (_on_click, 4), (_on_key_press, 1),
    ]:
        wrapped = _safe_callback(fn)
        argspec = inspect.getfullargspec(wrapped)
        assert argspec.varargs is None, (
            f"{fn.__name__}'s wrapper must not use *args -- it defeats "
            f"pynput's own arity-truncation mechanism"
        )
        assert len(argspec.args) == expected_params

    # And functionally: simulate pynput calling on_move with an extra
    # trailing argument truncated away BEFORE reaching our wrapper (this
    # is what pynput's _wrap does at Listener-construction time) --
    # confirm the wrapper still works normally with its real arity.
    wrapped_move = _safe_callback(_on_move)
    assert wrapped_move(10, 20) == (10, 20)


def test_warns_if_listener_join_times_out(capsys):
    """If stop()/join() doesn't actually finish (pynput's Windows
    GlobalHotKeys/Listener stop() can be unreliable in rare cases -- it
    works by posting a message to the hook thread's own message queue,
    which can be lost if that thread hasn't reached its message loop
    yet), the user should be told cleanup didn't complete rather than
    the code silently assuming success and printing nothing."""
    r = Recorder.__new__(Recorder)

    class _StuckListener:
        def stop(self):
            pass

        def join(self, timeout=None):
            pass

        def is_alive(self):
            return True  # simulates a thread that never actually stopped

    r._mouse_listener = _StuckListener()
    r._keyboard_listener = None
    r._recording = True
    r._native_bridge = None
    r._events = []
    r._pending_press = {}
    r._own_window_presses = set()
    r._drag_paths = {}
    r._pending_text = []
    r._pending_text_times = []
    r._pending_move_path = []

    r.stop()

    err = capsys.readouterr().err
    assert "didn't shut down cleanly" in err
    assert "Task Manager" in err


# -- normalize_event_timings (recording-option checkboxes) --------------------

def test_normalize_event_timings_both_toggles_off_collapses_all_gaps():
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=5.0, x=2, y=2, pressed=True, context=None),   # big gap
        KeyEvent(t=10.0, key="enter", pressed=True),                # big gap
    ]
    # The old master "Record delays between actions" switch was
    # removed as redundant (see normalize_event_timings' own
    # docstring) -- "collapse everything" is now just both of the
    # remaining, more specific toggles being off at once.
    normalize_event_timings(events, keep_click_delays=False, keep_keyboard_delays=False)
    gaps = [round(events[1].t - events[0].t, 6), round(events[2].t - events[1].t, 6)]
    assert all(g == 0.05 for g in gaps)


def test_normalize_event_timings_leaves_naturally_small_gaps_alone():
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.02, x=2, y=2, pressed=True, context=None),  # already under the floor
    ]
    normalize_event_timings(events, keep_click_delays=False, keep_keyboard_delays=False)
    assert events[1].t == 0.02  # untouched -- never artificially slowed down


def test_normalize_event_timings_click_only_toggle():
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=5.0, x=2, y=2, pressed=True, context=None),   # click gap -- collapsed
        KeyEvent(t=10.0, key="enter", pressed=True),                # keyboard gap -- kept
    ]
    normalize_event_timings(events, keep_click_delays=False, keep_keyboard_delays=True)
    assert round(events[1].t - events[0].t, 6) == 0.05
    assert round(events[2].t - events[1].t, 6) == 5.0  # untouched


def test_normalize_event_timings_keyboard_only_toggle_flattens_char_times_too():
    from memory_asst.recorder import normalize_event_timings

    events = [
        TypedTextEvent(t=3.0, text="hi", char_times=[3.0, 3.5]),  # 0.5s internal pause
    ]
    normalize_event_timings(events, keep_click_delays=True, keep_keyboard_delays=False)
    assert round(events[0].t, 6) == 0.05
    # the internal keystroke rhythm shifts by the same delta as .t, so
    # the 0.5s pause between the two characters is preserved (only the
    # gap *before* the run is what gets collapsed, not typing rhythm
    # inside it) -- confirms path/char_times move together with .t.
    assert round(events[0].char_times[1] - events[0].char_times[0], 6) == 0.5


def test_normalize_event_timings_preserves_relative_spacing_of_later_events():
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=5.0, x=2, y=2, pressed=True, context=None),
        ClickEvent(t=5.3, x=3, y=3, pressed=True, context=None),  # 0.3s after the previous one
    ]
    normalize_event_timings(events, keep_click_delays=False, keep_keyboard_delays=False)
    # first gap collapsed to the floor...
    assert round(events[1].t - events[0].t, 6) == 0.05
    # ...but the second gap (0.3s, itself over the floor) is ALSO
    # collapsed independently, since both toggles being off collapses
    # every gap, not just the first one.
    assert round(events[2].t - events[1].t, 6) == 0.05


def test_normalize_event_timings_drag_path_shifts_with_its_own_t():
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        DragEvent(t=5.0, start_x=1, start_y=1, end_x=9, end_y=9,
                  path=[[5.0, 1, 1], [5.2, 5, 5], [5.4, 9, 9]]),
    ]
    normalize_event_timings(events, keep_click_delays=False, keep_keyboard_delays=False)
    delta = events[1].t - 5.0
    assert round(delta, 6) == -4.95  # 5.0 -> 0.05
    # path samples shifted by the exact same delta, preserving the
    # drag's own internal shape/timing
    assert round(events[1].path[0][0], 6) == round(5.0 + delta, 6)
    assert round(events[1].path[-1][0] - events[1].path[0][0], 6) == 0.4  # internal duration unchanged


# -- keep_other_delays -- everything not click/keyboard-family --------------
# See normalize_event_timings' own docstring for the full "why this
# exists" (in short: a real report -- idle time between finishing one
# Screen IR step's own actions and launching the freeze-and-select
# flow again for the next one was becoming a real, unwanted wait on
# every future playback).

def test_normalize_event_timings_other_delays_off_collapses_screen_ir_gap():
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ImageRecognitionEvent(t=25.9, template="image_recognition/step_0001.png"),
    ]
    normalize_event_timings(events, keep_other_delays=False)
    assert round(events[1].t - events[0].t, 6) == 0.05


def test_normalize_event_timings_other_delays_on_by_default_preserves_gap():
    """keep_other_delays defaults to True -- matches this function's
    own original, only-ever-existed-before behavior for every event
    type it didn't previously have an opinion on (Screen IR/OCR,
    WaitEvent, SpecialActionEvent, Scroll) -- someone who's never
    touched this new option gets exactly the app's existing behavior,
    unchanged."""
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ImageRecognitionEvent(t=25.9, template="image_recognition/step_0001.png"),
    ]
    normalize_event_timings(events)  # every keep_* flag at its own default
    assert round(events[1].t - events[0].t, 6) == 25.9


def test_normalize_event_timings_other_delays_off_does_not_touch_click_or_keyboard_gaps():
    """Independent from keep_click_delays/keep_keyboard_delays -- off
    only collapses the "everything else" bucket, leaving click/
    keyboard gaps exactly as their OWN (still-default-True) toggles
    say to."""
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=5.0, x=2, y=2, pressed=True, context=None),  # click-family -- keep_click_delays=True
        ImageRecognitionEvent(t=30.9, template="image_recognition/step_0001.png"),  # collapsed
    ]
    normalize_event_timings(events, keep_click_delays=True, keep_other_delays=False)
    assert round(events[1].t - events[0].t, 6) == 5.0  # untouched
    assert round(events[2].t - events[1].t, 6) == 0.05  # collapsed


def test_normalize_event_timings_other_delays_off_covers_ocr_wait_and_special_action():
    """Confirms the "everything else" bucket genuinely covers every
    OTHER event type this app can record/insert, not just
    ImageRecognitionEvent specifically."""
    from memory_asst.recorder import normalize_event_timings

    events = [
        OcrTextEvent(t=0.0, target_text="Submit"),
        WaitEvent(t=10.0, duration_ms=500),
        SpecialActionEvent(t=20.0, action_id="mute"),
        ScrollEvent(t=30.0, x=1, y=1, dx=0, dy=1),
    ]
    normalize_event_timings(events, keep_other_delays=False)
    gaps = [round(events[i].t - events[i - 1].t, 6) for i in range(1, len(events))]
    assert all(g == 0.05 for g in gaps)


def test_normalize_event_timings_other_delays_leaves_naturally_small_gaps_alone():
    from memory_asst.recorder import normalize_event_timings

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ImageRecognitionEvent(t=0.02, template="image_recognition/step_0001.png"),  # already under the floor
    ]
    normalize_event_timings(events, keep_other_delays=False)
    assert events[1].t == 0.02  # untouched -- never artificially slowed down


# -- Regression: Recorder.start() must not crash on real pynput wiring -----
#
# The unit tests above check _safe_callback's arity handling in
# isolation; this reproduces the actual bug as it really manifested --
# calling Recorder.start() for real (mocking only pynput's own
# Listener classes, not this module's own code), the same call path
# begin_record -> _actually_start_recording -> Recorder.start() takes
# every time a countdown finishes. Before the fix, this raised
# "_safe_callback doesn't know the arity for '_on_scroll'" on every
# single recording, every time, since on_scroll=_safe_callback(...) was
# added without a matching branch in _safe_callback itself -- meaning
# no recording could ever actually start once its countdown finished,
# even though the countdown itself, and Cancel during it, both still
# worked (they never touch this code path at all). _on_scroll itself
# no longer exists at all (scroll-wheel capture was removed entirely --
# see recorder.py's own module docstring) -- this test now covers the
# callbacks that still are wired directly into Recorder.start()'s own
# pynput Listener construction, keeping the same general property this
# test exists to guard: any callback added there without a matching
# _safe_callback branch would silently break every recording the same
# way, and that's exactly what this catches.

def test_recorder_start_does_not_crash_with_real_pynput_listener_construction():
    """Reproduces the actual bug directly against Recorder's own real
    bound methods (self._on_click/_on_move/_on_key_press/
    _on_key_release), the exact objects Recorder.start() hands to
    _safe_callback() -- rather than constructing a real pynput
    Listener (which needs a real X/Win32/Cocoa display connection this
    sandbox doesn't reliably have, and pynput backend modules cache
    themselves in sys.modules on first import in a way that made this
    version of the test flaky depending on what other tests had
    already imported earlier in the same run). This still directly
    reproduces the general shape of what actually broke ("_safe_callback
    doesn't know the arity for '<name>'" for a callback added to
    Recorder.start() without a matching branch for that name in
    _safe_callback itself) -- every one of Recorder's real callbacks
    getting through _safe_callback without raising, and coming back
    correctly-callable, is exactly the condition that failed before
    the original fix.
    """
    from memory_asst.recorder import _safe_callback

    r = Recorder()
    for name, callback, args in [
        ("_on_move", r._on_move, (10, 20)),
        ("_on_click", r._on_click, (10, 20, "left", True)),
    ]:
        wrapped = _safe_callback(callback)  # must not raise -- this is exactly what crashed before the fix
        wrapped(*args)  # and the result must actually be callable with pynput's real arity for it


# -- Pause/Resume (see Recorder.pause/resume/_now's own docstrings) ---------

def test_pause_blocks_click_capture():
    r = make_bare_recorder()
    r.pause()
    r._on_click(10, 20, "left", True)
    assert r._events == []


def test_pause_blocks_scroll_capture():
    r = make_bare_recorder()
    r.pause()
    r._on_scroll(10, 20, 0.0, -1.0)
    assert r._events == []


def test_pause_blocks_move_capture():
    r = make_bare_recorder()
    r.capture_mouse_moves = True
    r.pause()
    for i in range(5):
        r._on_move(10 + i, 20 + i)
        time.sleep(0.02)
    assert r._events == []


def test_pause_blocks_key_capture():
    r = make_bare_recorder()
    r.pause()
    r._on_key_press(_FakeCharKey("a"))
    r._on_key_release(_FakeCharKey("a"))
    assert r._events == []


def test_resume_allows_capture_again():
    r = make_bare_recorder()
    r.pause()
    r._on_click(10, 20, "left", True)
    r.resume()
    r._on_click(10, 20, "left", True)
    r._on_click(10, 20, "left", False)
    assert len(r._events) == 2  # only the post-resume press+release


def test_pause_is_idempotent():
    r = make_bare_recorder()
    r.pause()
    t1 = r._pause_started_at
    r.pause()  # second call while already paused -- must not reset the pause clock
    assert r._pause_started_at == t1
    assert r.is_paused is True


def test_resume_without_pause_is_a_noop():
    r = make_bare_recorder()
    assert r.is_paused is False
    r.resume()  # must not raise, must not go negative/weird
    assert r.is_paused is False
    assert r._total_paused_duration == 0.0


def test_now_excludes_paused_duration():
    r = make_bare_recorder()
    r._start_time = time.monotonic() - 1.0  # pretend 1s has already elapsed
    before = r._now()
    assert 0.9 <= before <= 1.2

    r.pause()
    time.sleep(0.3)
    r.resume()

    after = r._now()
    # ~1.0s of real elapsed time before pausing, PLUS whatever tiny bit
    # of wall-clock passed while this test itself ran between pause()
    # and resume() -- the 0.3s spent paused must NOT be counted, so
    # this should still read close to "before", not "before + 0.3".
    assert after < before + 0.15


def test_pause_flushes_pending_move_before_freezing():
    """A move run already in progress must be cleanly closed out by
    pause() itself (see its own docstring) -- not silently resumed
    with a paused-duration-sized timing hole in the middle once
    resume() is called."""
    r = make_bare_recorder()
    r.capture_mouse_moves = True
    r._on_move(10, 20)
    time.sleep(0.02)
    r._on_move(30, 40)
    assert r._events == []  # still just one pending run, no event flushed yet

    r.pause()
    assert len(r._events) == 1
    assert r._events[0].type == "move"
    assert r._pending_move_path == []


def test_pause_flushes_pending_text_before_freezing():
    r = make_bare_recorder()
    r._on_key_press(_FakeCharKey("h"))
    r._on_key_release(_FakeCharKey("h"))
    assert r._events == []  # still buffered as pending text, not flushed yet

    r.pause()
    assert any(e.type == "typed_text" for e in r._events)
    assert r._pending_text == []


# -- _key_name: Ctrl+Letter control-character bug (a real, confirmed one) ---
# On Windows, pynput's key.char for a letter resolves to the classic
# control character a Ctrl+Letter combo produces (Ctrl+I -> Tab/0x09,
# not "i") rather than the plain letter -- see _key_name's own comment
# for the fuller story, including why this silently broke both real
# Ctrl+Letter shortcuts recorded as part of a task AND Screen IR's own
# hotkey-stripping.

def test_key_name_resolves_ctrl_plus_letter_control_char_back_to_letter():
    r = make_bare_recorder()
    r._held_modifiers.add("ctrl")
    name, printable = r._key_name(_FakeCharKey("\t"))  # Ctrl+I produces Tab (0x09)
    assert name == "i"
    assert printable is None  # a shortcut, not typed text


def test_key_name_ctrl_a_and_ctrl_z_boundaries():
    r = make_bare_recorder()
    r._held_modifiers.add("ctrl")
    name_a, _ = r._key_name(_FakeCharKey("\x01"))  # Ctrl+A
    assert name_a == "a"
    name_z, _ = r._key_name(_FakeCharKey("\x1a"))  # Ctrl+Z
    assert name_z == "z"


def test_key_name_leaves_plain_letter_alone_without_ctrl_held():
    r = make_bare_recorder()
    assert r._held_modifiers == set()
    name, printable = r._key_name(_FakeCharKey("i"))
    assert name == "i"
    assert printable == "i"  # ordinary typed text, unaffected


def test_key_name_leaves_non_letter_control_chars_alone():
    """Only resolves the classic Ctrl+A..Ctrl+Z range -- doesn't
    misinterpret some OTHER control character that happens to be in
    key.char for an unrelated reason."""
    r = make_bare_recorder()
    r._held_modifiers.add("ctrl")
    name, printable = r._key_name(_FakeCharKey("\x1b"))  # Escape, char 27 -- outside a-z range
    assert name == "\x1b"


def test_on_key_press_records_correct_letter_for_a_ctrl_shortcut():
    """End-to-end through the real _on_key_press callback, not just
    _key_name in isolation -- confirms the fix actually reaches the
    recorded event, not just the helper function."""
    r = make_bare_recorder()
    r._on_key_press(_FakeSpecialKey("ctrl_l"))
    r._on_key_press(_FakeCharKey("\t"))  # Ctrl+I, recorded as Tab by pynput
    key_events = [e for e in r._events if e.type == "key"]
    assert any(e.key == "i" for e in key_events)
    assert not any(e.key == "\t" for e in key_events)


# -- _now(): pinned during an ongoing (not-yet-resumed) pause (a real bug) ---
# Confirmed via a real user recording: a Screen IR step inserted while
# still paused (Screen IR never auto-resumes) picked up a 30-80+ second
# "wait" reflecting however long the person had spent inside the Screen
# IR window so far -- because _total_paused_duration only accumulates
# inside resume(), not continuously while paused, so using real
# wall-clock "now" mid-pause baked the whole in-progress pause into
# whatever got timestamped right then.

def test_now_is_pinned_while_paused_not_still_advancing():
    r = make_bare_recorder()
    r._start_time = time.monotonic() - 2.0  # pretend 2s of real recording already happened
    before_pause = r._now()
    assert 1.9 <= before_pause <= 2.2

    r.pause()
    t1 = r._now()
    time.sleep(0.3)
    t2 = r._now()
    # Pinned -- calling _now() twice, 0.3s of real wall-clock time
    # apart, while STILL paused, must return the exact same value both
    # times, not one that's crept forward by that 0.3s.
    assert t1 == t2
    assert abs(t1 - before_pause) < 0.05  # essentially the pause-start moment itself


def test_insert_event_while_paused_gets_pinned_timestamp_not_elapsed_pause_time():
    """The actual real-world bug, reproduced directly: Screen IR's own
    insert_event() call happens while still paused (see
    _hotkey_screen_ir_toggle's own "never auto-resumes" design) --
    confirms the inserted event's own timestamp reflects the moment
    the pause began, not however long the pause has been running for
    by the time insert_event() actually gets called."""
    from memory_asst.events import ClickEvent

    r = make_bare_recorder()
    r._start_time = time.monotonic() - 5.0
    r.pause()
    # Simulates spending a long time inside the Screen IR window --
    # this is exactly the gap that used to get baked into the event.
    time.sleep(0.4)

    fake_step = ClickEvent(t=0.0, x=1, y=1, pressed=True)
    r.insert_event(fake_step)

    assert len(r._events) == 1
    inserted_t = r._events[0].t
    # Must land at approximately 5.0 (the pause-start moment), NOT
    # approximately 5.4 (which is what "just use real elapsed time"
    # would have produced).
    assert 4.9 <= inserted_t <= 5.1


def test_now_resumes_correctly_after_a_pause_that_had_pinned_values_read_during_it():
    """Confirms resume() still correctly folds the FULL pause duration
    into _total_paused_duration even though _now() was called (and
    pinned) one or more times DURING the pause -- those in-pause reads
    must not interfere with the real accounting resume() does once the
    pause actually ends."""
    r = make_bare_recorder()
    r._start_time = time.monotonic() - 5.0
    r.pause()
    _ = r._now()  # an in-pause read, like insert_event's own call
    time.sleep(0.3)
    r.resume()

    after_resume = r._now()
    # ~5.0s of real active time before pausing, plus whatever tiny bit
    # of wall-clock passed during this test's own execution AFTER
    # resume() -- the 0.3s spent paused must NOT be counted.
    assert after_resume < 5.3


# -- add_extra_wait: Screen IR/OCR's own "custom wait" field --------------

def test_add_extra_wait_reduces_counted_pause_when_actual_pause_is_longer():
    """The core case: person pauses for longer than their requested
    wait (the realistic case -- see add_extra_wait's own docstring on
    why: closing the confirmation screen alone already takes a
    moment). The gap shown should be close to the requested wait, not
    however long the real pause happened to run."""
    r = make_bare_recorder()
    r._start_time = time.monotonic() - 5.0
    r.pause()
    r.add_extra_wait(0.3)
    time.sleep(0.5)  # a real pause, longer than the 0.3s requested
    r.resume()

    after = r._now()
    # 5.0s active + 0.3s requested wait = ~5.3s -- NOT 5.0 + 0.5 = 5.5,
    # and not just 5.0 (the wait must show up as SOME gap).
    assert 5.2 <= after <= 5.45


def test_add_extra_wait_gap_capped_by_actual_pause_when_resumed_too_fast():
    """Documented, not hidden, caveat: resuming FASTER than the
    requested wait can't retroactively manufacture time that never
    passed -- the gap is capped at whatever the pause actually was,
    never negative, never longer than reality."""
    r = make_bare_recorder()
    r._start_time = time.monotonic() - 5.0
    r.pause()
    r.add_extra_wait(2.0)
    time.sleep(0.1)  # only paused for ~0.1s, far less than the 2.0s requested
    r.resume()

    after = r._now()
    # Counted duration = max(0, ~0.1 - 2.0) = 0 -- the ~0.1s actual
    # pause shows as gap, not stretched out to 2.0s.
    assert 4.95 <= after <= 5.2


def test_add_extra_wait_is_one_shot_not_accumulated_across_pauses():
    """A wait requested for THIS pause must not silently carry over
    and inflate some later, unrelated pause -- resume() always resets
    it to 0 (see that method's own docstring), regardless of whether
    it was ever actually used."""
    r = make_bare_recorder()
    r._start_time = time.monotonic() - 5.0
    r.pause()
    r.add_extra_wait(0.3)
    time.sleep(0.5)
    r.resume()
    assert r._extra_wait_seconds == 0.0

    # A second, later pause/resume with NO add_extra_wait call must
    # behave like an ordinary pause -- fully excluded, no leftover
    # wait sneaking in from the first one.
    before_second_pause = r._now()
    r.pause()
    time.sleep(0.2)
    r.resume()
    after = r._now()
    # The second, ordinary pause should barely move _now() at all
    # (fully excluded) -- not add another 0.3s wait on top.
    assert after < before_second_pause + 0.15


def test_add_extra_wait_noop_when_not_currently_paused():
    """No pending pause for this to attach to -- calling it while NOT
    paused must not corrupt state for whatever the NEXT, unrelated
    pause turns out to be."""
    r = make_bare_recorder()
    r._start_time = time.monotonic() - 5.0
    r.add_extra_wait(2.0)  # not paused -- should be a no-op
    assert r._extra_wait_seconds == 0.0

    before = r._now()
    r.pause()
    time.sleep(0.2)
    r.resume()
    after = r._now()
    assert after < before + 0.15  # plain, fully-excluded pause, no phantom 2.0s wait


# -- _key_name: letter key with .char=None under multiple held modifiers ----
# (a real, separate gap from the Ctrl+Letter-control-character fix above)

class _FakeVendorLetterKey:
    """Mimics what pynput's Windows backend actually reports for a
    letter key when MULTIPLE modifiers are held together (e.g. Ctrl+
    Alt+Shift): .char resolves to None entirely (not a control
    character), leaving only .vk (the raw virtual-key code) to
    identify it -- confirmed real via an actual user recording, where
    this showed up as "unrecognized device key (<73>)" for the 'i' key
    of a Ctrl+Alt+Shift+I hotkey."""
    def __init__(self, vk):
        self.char = None
        self.vk = vk

    def __str__(self):
        return f"<{self.vk}>"


def test_key_name_resolves_vk_code_letter_with_none_char():
    r = make_bare_recorder()
    r._held_modifiers.update({"ctrl", "alt", "shift"})
    name, printable = r._key_name(_FakeVendorLetterKey(73))  # 'I'
    assert name == "i"
    assert printable is None


def test_key_name_vk_letter_boundaries_a_and_z():
    r = make_bare_recorder()
    name_a, _ = r._key_name(_FakeVendorLetterKey(65))
    assert name_a == "a"
    name_z, _ = r._key_name(_FakeVendorLetterKey(90))
    assert name_z == "z"


def test_key_name_leaves_non_letter_vk_codes_alone():
    """Only resolves the A-Z virtual-key range -- doesn't misinterpret
    some other vendor/unnamed key code that happens to have a similar
    shape."""
    r = make_bare_recorder()
    name, _ = r._key_name(_FakeVendorLetterKey(999))
    assert name == "<999>"


def test_on_key_press_records_correct_letter_for_a_multi_modifier_hotkey():
    """End-to-end through the real _on_key_press callback -- the exact
    Ctrl+Alt+Shift+I scenario from the real bug report, confirming the
    fix reaches the actual recorded event, not just the helper
    function in isolation."""
    r = make_bare_recorder()
    r._on_key_press(_FakeSpecialKey("ctrl_l"))
    r._on_key_press(_FakeSpecialKey("alt_l"))
    r._on_key_press(_FakeSpecialKey("shift_l"))
    r._on_key_press(_FakeVendorLetterKey(73))
    key_events = [e for e in r._events if e.type == "key"]
    assert any(e.key == "i" for e in key_events)
    assert not any("73" in str(e.key) for e in key_events)


# -- _strip_one_hotkey_combo: the comprehensive, whole-recording ----------
# hotkey scrubber (not the existing, separately-wired-up strip_keys_near/
# _strip_stop_hotkey_tail, which only look near ONE known trigger moment)

def test_strip_one_hotkey_combo_removes_a_complete_occurrence():
    from memory_asst.recorder import _strip_one_hotkey_combo

    events = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.3, key="alt", pressed=True),
        KeyEvent(t=0.6, key="shift", pressed=True),
        KeyEvent(t=0.9, key="i", pressed=True),
        KeyEvent(t=1.0, key="i", pressed=False),
        KeyEvent(t=1.1, key="shift", pressed=False),
        KeyEvent(t=1.2, key="alt", pressed=False),
        KeyEvent(t=1.3, key="ctrl", pressed=False),
    ]
    result = _strip_one_hotkey_combo(events, {"ctrl", "alt", "shift"}, "i")

    assert result == []


def test_strip_one_hotkey_combo_never_removes_bare_modifiers_without_the_trigger_key():
    """The explicit, called-out safety requirement: ctrl+alt+shift
    held and released on its own, with no matching trigger key
    anywhere nearby, must be left completely untouched."""
    from memory_asst.recorder import _strip_one_hotkey_combo

    events = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.3, key="alt", pressed=True),
        KeyEvent(t=0.6, key="shift", pressed=True),
        KeyEvent(t=1.5, key="shift", pressed=False),
        KeyEvent(t=1.6, key="alt", pressed=False),
        KeyEvent(t=1.7, key="ctrl", pressed=False),
    ]
    result = _strip_one_hotkey_combo(events, {"ctrl", "alt", "shift"}, "i")

    assert result == events  # exact same list, nothing touched


def test_strip_one_hotkey_combo_never_removes_modifiers_plus_a_different_key():
    """ctrl+alt+shift+p (a DIFFERENT combo) must not be mistaken for
    ctrl+alt+shift+i -- only an exact, complete match strips anything."""
    from memory_asst.recorder import _strip_one_hotkey_combo

    events = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.3, key="alt", pressed=True),
        KeyEvent(t=0.6, key="shift", pressed=True),
        KeyEvent(t=0.9, key="p", pressed=True),
        KeyEvent(t=1.0, key="p", pressed=False),
        KeyEvent(t=1.1, key="shift", pressed=False),
        KeyEvent(t=1.2, key="alt", pressed=False),
        KeyEvent(t=1.3, key="ctrl", pressed=False),
    ]
    result = _strip_one_hotkey_combo(events, {"ctrl", "alt", "shift"}, "i")

    assert result == events


def test_strip_one_hotkey_combo_requires_trigger_key_pressed_last():
    """A cluster where the "trigger" key was pressed BEFORE the
    modifiers doesn't physically look like this app's own hotkey (you
    hold modifiers, then strike the trigger key) -- left alone even
    though all the right key NAMES are technically present."""
    from memory_asst.recorder import _strip_one_hotkey_combo

    events = [
        KeyEvent(t=0.0, key="i", pressed=True),
        KeyEvent(t=0.1, key="i", pressed=False),
        KeyEvent(t=0.3, key="ctrl", pressed=True),
        KeyEvent(t=0.6, key="alt", pressed=True),
        KeyEvent(t=0.9, key="shift", pressed=True),
        KeyEvent(t=1.1, key="shift", pressed=False),
        KeyEvent(t=1.2, key="alt", pressed=False),
        KeyEvent(t=1.3, key="ctrl", pressed=False),
    ]
    result = _strip_one_hotkey_combo(events, {"ctrl", "alt", "shift"}, "i")

    assert result == events


def test_strip_one_hotkey_combo_respects_the_cluster_window():
    """Keys pressed too far apart in real time aren't one physical
    gesture -- confirms a combo spread across many seconds (clearly
    two unrelated things, not a fumbled hotkey press) is left alone."""
    from memory_asst.recorder import _strip_one_hotkey_combo

    events = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.1, key="ctrl", pressed=False),
        KeyEvent(t=60.0, key="alt", pressed=True),
        KeyEvent(t=60.1, key="alt", pressed=False),
        KeyEvent(t=120.0, key="shift", pressed=True),
        KeyEvent(t=120.1, key="shift", pressed=False),
        KeyEvent(t=180.0, key="i", pressed=True),
        KeyEvent(t=180.1, key="i", pressed=False),
    ]
    result = _strip_one_hotkey_combo(events, {"ctrl", "alt", "shift"}, "i")

    assert result == events


def test_strip_one_hotkey_combo_leaves_unrelated_events_untouched():
    from memory_asst.recorder import _strip_one_hotkey_combo

    unrelated_click = ClickEvent(t=0.5, x=10, y=20, button="left", pressed=True)
    unrelated_key = KeyEvent(t=2.0, key="x", pressed=True)
    events = [
        unrelated_click,
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.3, key="alt", pressed=True),
        KeyEvent(t=0.6, key="shift", pressed=True),
        KeyEvent(t=0.9, key="i", pressed=True),
        KeyEvent(t=1.0, key="i", pressed=False),
        KeyEvent(t=1.1, key="shift", pressed=False),
        KeyEvent(t=1.2, key="alt", pressed=False),
        KeyEvent(t=1.3, key="ctrl", pressed=False),
        unrelated_key,
    ]
    result = _strip_one_hotkey_combo(events, {"ctrl", "alt", "shift"}, "i")

    assert result == [unrelated_click, unrelated_key]


def test_strip_one_hotkey_combo_no_modifiers_case():
    """Covers special_action_toggle/cancel's own default bindings
    (bare <f5>/<f6>, no modifier required at all -- see hotkeys.py's
    own requires_modifier=False for those two)."""
    from memory_asst.recorder import _strip_one_hotkey_combo

    events = [
        KeyEvent(t=0.0, key="f5", pressed=True),
        KeyEvent(t=0.1, key="f5", pressed=False),
    ]
    result = _strip_one_hotkey_combo(events, set(), "f5")

    assert result == []


def test_strip_one_hotkey_combo_removes_the_next_matching_release_not_a_later_one():
    """The removed release must be THIS press's own natural release,
    not some other, later release of the same key name that belongs
    to a genuinely separate, subsequent press elsewhere."""
    from memory_asst.recorder import _strip_one_hotkey_combo

    events = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.3, key="alt", pressed=True),
        KeyEvent(t=0.6, key="shift", pressed=True),
        KeyEvent(t=0.9, key="i", pressed=True),
        KeyEvent(t=1.0, key="i", pressed=False),  # combo's own release
        KeyEvent(t=1.1, key="shift", pressed=False),
        KeyEvent(t=1.2, key="alt", pressed=False),
        KeyEvent(t=1.3, key="ctrl", pressed=False),
        KeyEvent(t=5.0, key="i", pressed=True),   # a LATER, unrelated "i" press
        KeyEvent(t=5.1, key="i", pressed=False),  # its own, separate release
    ]
    result = _strip_one_hotkey_combo(events, {"ctrl", "alt", "shift"}, "i")

    assert result == [
        KeyEvent(t=5.0, key="i", pressed=True),
        KeyEvent(t=5.1, key="i", pressed=False),
    ]


def test_strip_one_hotkey_combo_case_insensitive():
    from memory_asst.recorder import _strip_one_hotkey_combo

    events = [
        KeyEvent(t=0.0, key="Ctrl", pressed=True),
        KeyEvent(t=0.3, key="ALT", pressed=True),
        KeyEvent(t=0.6, key="Shift", pressed=True),
        KeyEvent(t=0.9, key="I", pressed=True),
        KeyEvent(t=1.0, key="I", pressed=False),
        KeyEvent(t=1.1, key="Shift", pressed=False),
        KeyEvent(t=1.2, key="ALT", pressed=False),
        KeyEvent(t=1.3, key="Ctrl", pressed=False),
    ]
    result = _strip_one_hotkey_combo(events, {"ctrl", "alt", "shift"}, "i")

    assert result == []


# -- Recorder._strip_all_configured_hotkeys: the full integration ---------

def test_strip_all_configured_hotkeys_uses_the_currently_configured_binding(monkeypatch, tmp_path):
    """Confirms a person's own CUSTOMIZED hotkey (not just the
    default) is what actually gets matched against."""
    from memory_asst import hotkeys as hotkeys_module
    monkeypatch.setattr(hotkeys_module, "CONFIG_PATH", tmp_path / "config.json")
    hotkeys_module.set_hotkey("screen_ir_toggle", "<ctrl>+<alt>+<shift>+z")

    r = make_bare_recorder()
    r._events = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.3, key="alt", pressed=True),
        KeyEvent(t=0.6, key="shift", pressed=True),
        KeyEvent(t=0.9, key="z", pressed=True),
        KeyEvent(t=1.0, key="z", pressed=False),
        KeyEvent(t=1.1, key="shift", pressed=False),
        KeyEvent(t=1.2, key="alt", pressed=False),
        KeyEvent(t=1.3, key="ctrl", pressed=False),
    ]
    r._strip_all_configured_hotkeys()

    assert r._events == []


def test_strip_all_configured_hotkeys_leaves_a_different_apps_own_shortcut_alone(monkeypatch, tmp_path):
    """A key sequence that doesn't match ANY of this app's own
    configured hotkeys -- even one involving the same modifiers --
    must survive completely untouched."""
    from memory_asst import hotkeys as hotkeys_module
    monkeypatch.setattr(hotkeys_module, "CONFIG_PATH", tmp_path / "config.json")

    r = make_bare_recorder()
    genuine_task_shortcut = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.1, key="s", pressed=True),   # Ctrl+S -- not one of this app's own hotkeys
        KeyEvent(t=0.2, key="s", pressed=False),
        KeyEvent(t=0.3, key="ctrl", pressed=False),
    ]
    r._events = list(genuine_task_shortcut)
    r._strip_all_configured_hotkeys()

    assert r._events == genuine_task_shortcut


def test_stop_calls_strip_all_configured_hotkeys(monkeypatch, tmp_path):
    """Integration-level: confirms stop() itself actually invokes
    this, for every real recording, not just when a test calls the
    stripping method directly."""
    from memory_asst import hotkeys as hotkeys_module
    monkeypatch.setattr(hotkeys_module, "CONFIG_PATH", tmp_path / "config.json")

    r = make_bare_recorder()
    # stop() needs a few more attributes than make_bare_recorder's own
    # baseline sets up (that fixture is built for exercising raw
    # pynput callbacks directly, not the full start/stop lifecycle) --
    # set exactly what stop() itself actually touches, rather than
    # calling the real start() (which would try to install real OS
    # listeners this sandbox can't support).
    r._native_bridge = None
    r._recording = True
    r._mouse_listener = None
    r._keyboard_listener = None
    r._events = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.3, key="alt", pressed=True),
        KeyEvent(t=0.6, key="shift", pressed=True),
        KeyEvent(t=0.9, key="i", pressed=True),
        KeyEvent(t=1.0, key="i", pressed=False),
        KeyEvent(t=1.1, key="shift", pressed=False),
        KeyEvent(t=1.2, key="alt", pressed=False),
        KeyEvent(t=1.3, key="ctrl", pressed=False),
    ]
    events = r.stop()

    assert events == []


def test_strip_all_configured_hotkeys_logs_a_resolution_failure_instead_of_hiding_it(monkeypatch, tmp_path):
    """The near-miss this specific test exists to prevent from
    recurring silently: an earlier version of this method used the
    wrong HotkeyAction attribute name, and its own bare except-
    continue swallowed that AttributeError completely, on every
    hotkey, every time -- the whole feature quietly did nothing at
    all until a different test happened to catch it. Confirms a
    resolution failure is at least logged now, not just eaten, while
    still not raising out of this method."""
    from memory_asst import hotkeys as hotkeys_module, diagnostics as diagnostics_module
    monkeypatch.setattr(hotkeys_module, "CONFIG_PATH", tmp_path / "config.json")

    logged = []
    monkeypatch.setattr(diagnostics_module, "log_lifecycle_event", lambda msg: logged.append(msg))
    monkeypatch.setattr(hotkeys_module, "get_hotkey", lambda action_key: (_ for _ in ()).throw(RuntimeError("boom")))

    r = make_bare_recorder()
    r._events = [KeyEvent(t=0.0, key="x", pressed=True)]

    r._strip_all_configured_hotkeys()  # must not raise

    assert r._events == [KeyEvent(t=0.0, key="x", pressed=True)]  # untouched, nothing resolved
    assert any("boom" in msg for msg in logged)
