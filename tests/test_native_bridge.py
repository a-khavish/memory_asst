import time

from memory_asst.events import ClickEvent, DragEvent, ScrollEvent, KeyEvent, TypedTextEvent
from memory_asst.native_bridge import NativeCaptureBridge, is_available, NATIVE_EXE


def make_bare_bridge():
    b = NativeCaptureBridge.__new__(NativeCaptureBridge)
    b.capture_context = False
    b.capture_mouse_events = True
    b.capture_keyboard_events = True
    b._events = []
    b._lock = __import__("threading").Lock()
    b._t0 = time.monotonic()
    b._held_modifiers = set()
    b._held_nonprintable_key = None
    b._pending_move_path = []
    b._pending_press = {}
    b._drag_paths = {}
    b._pending_text = []
    b._pending_text_start_t = None
    b._pending_text_times = []
    return b


def test_is_available_false_when_binary_missing():
    # In this test environment (Linux, no compiled exe) this must be False;
    # the real value on a prepared Windows machine depends on whether
    # native/capture.exe has been built.
    assert is_available() in (True, False)  # doesn't crash either way
    if not NATIVE_EXE.exists():
        assert is_available() is False


def test_drag_beyond_threshold_produces_drag_event():
    b = make_bare_bridge()
    b._handle_mouse_button({"x": 100, "y": 100, "button": "left", "pressed": True})
    b._handle_mouse_button({"x": 300, "y": 250, "button": "left", "pressed": False})

    assert len(b._events) == 1
    evt = b._events[0]
    assert isinstance(evt, DragEvent)
    assert (evt.start_x, evt.start_y) == (100, 100)
    assert (evt.end_x, evt.end_y) == (300, 250)


def test_small_movement_produces_click_pair():
    b = make_bare_bridge()
    b._handle_mouse_button({"x": 100, "y": 100, "button": "left", "pressed": True})
    b._handle_mouse_button({"x": 101, "y": 100, "button": "left", "pressed": False})

    assert len(b._events) == 2
    assert all(isinstance(e, ClickEvent) for e in b._events)


def test_scroll_message_becomes_scroll_event():
    """A "scroll" wire message from capture.cpp's own RI_MOUSE_WHEEL/
    RI_MOUSE_HWHEEL reporting becomes a real ScrollEvent, the same way
    recorder.py's own _on_scroll (pynput path) does -- both capture
    backends produce the identical event shape for the identical
    physical scroll, so a task recorded either way is indistinguishable
    to everything downstream (player.py, describe.py, task.py)."""
    b = make_bare_bridge()
    b._handle_message({"type": "scroll", "x": 10, "y": 20, "dx": 1.5, "dy": -0.25})

    assert len(b._events) == 1
    evt = b._events[0]
    assert isinstance(evt, ScrollEvent)
    assert (evt.x, evt.y) == (10, 20)
    assert evt.dx == 1.5 and evt.dy == -0.25


def test_multiple_scroll_messages_each_become_their_own_event():
    b = make_bare_bridge()
    b._handle_message({"type": "scroll", "x": 50, "y": 50, "dx": 0.0, "dy": -1.0})
    b._handle_message({"type": "scroll", "x": 50, "y": 50, "dx": 0.0, "dy": -1.0})
    assert len(b._events) == 2
    assert all(isinstance(e, ScrollEvent) for e in b._events)


# -- capture_mouse_events / capture_keyboard_events master switches ---------
# Same two flags, same semantics, as recorder.py's own Recorder class --
# see that module's test_capture_mouse_events_false_records_no_mouse_events_at_all
# and friends for the pynput-path equivalents of these.

def test_capture_mouse_events_false_suppresses_scroll_message():
    b = make_bare_bridge()
    b.capture_mouse_events = False
    b._handle_message({"type": "scroll", "x": 50, "y": 50, "dx": 0.0, "dy": -1.0})
    assert b._events == []


def test_capture_mouse_events_false_suppresses_mouse_button_message():
    b = make_bare_bridge()
    b.capture_mouse_events = False
    b._handle_message({"type": "mouse_button", "x": 50, "y": 50, "button": "left",
                        "pressed": True, "t": 0.0})
    b._handle_message({"type": "mouse_button", "x": 50, "y": 50, "button": "left",
                        "pressed": False, "t": 0.05})
    assert b._events == []


def test_capture_mouse_events_false_does_not_affect_keyboard_message():
    b = make_bare_bridge()
    b.capture_mouse_events = False
    b._handle_message({"type": "key", "vk": 0x0D, "pressed": True, "t": 0.0})
    assert any(isinstance(e, KeyEvent) for e in b._events)


def test_capture_keyboard_events_false_suppresses_key_message():
    b = make_bare_bridge()
    b.capture_keyboard_events = False
    b._handle_message({"type": "key", "vk": 0x0D, "pressed": True, "t": 0.0})
    b._handle_message({"type": "key", "vk": 0x0D, "pressed": False, "t": 0.05})
    assert b._events == []


def test_capture_keyboard_events_false_does_not_affect_mouse_message():
    b = make_bare_bridge()
    b.capture_keyboard_events = False
    b._handle_message({"type": "mouse_button", "x": 50, "y": 50, "button": "left",
                        "pressed": True, "t": 0.0})
    b._handle_message({"type": "mouse_button", "x": 50, "y": 50, "button": "left",
                        "pressed": False, "t": 0.05})
    assert any(isinstance(e, ClickEvent) for e in b._events)


def test_native_bridge_defaults_both_capture_flags_to_true():
    b = NativeCaptureBridge.__new__(NativeCaptureBridge)
    NativeCaptureBridge.__init__(b)
    assert b.capture_mouse_events is True
    assert b.capture_keyboard_events is True


def test_middle_click_drag_is_an_ordinary_drag_event():
    """Middle click is no longer a special "autoscroll gesture" --
    now that scroll is captured directly via _handle_scroll, a
    middle-button press-move-release is just an ordinary DragEvent,
    the same as left/right."""
    b = make_bare_bridge()
    b._handle_mouse_button({"x": 50, "y": 60, "button": "middle", "pressed": True})
    b._handle_mouse_move({"x": 50, "y": 120})
    b._handle_mouse_move({"x": 50, "y": 200})
    b._handle_mouse_button({"x": 50, "y": 200, "button": "middle", "pressed": False})

    assert len(b._events) == 1
    evt = b._events[0]
    assert isinstance(evt, DragEvent)
    assert evt.button == "middle"
    assert (evt.start_x, evt.start_y) == (50, 60)
    assert (evt.end_x, evt.end_y) == (50, 200)


def test_middle_click_with_no_movement_becomes_click_pair():
    """Same treatment as left/right now -- a middle press-release with
    no real movement is an ordinary click pair, not a forced gesture."""
    b = make_bare_bridge()
    b._handle_mouse_button({"x": 50, "y": 60, "button": "middle", "pressed": True})
    b._handle_mouse_button({"x": 50, "y": 60, "button": "middle", "pressed": False})

    assert len(b._events) == 2
    assert all(isinstance(e, ClickEvent) for e in b._events)
    assert all(e.button == "middle" for e in b._events)


def test_middle_click_orphan_release_produces_a_release_only_click():
    """The middle button was already down when capture started (no
    matching press) -- treated the same generic way an orphan
    left/right release is: logged as a release-only ClickEvent."""
    b = make_bare_bridge()
    b._handle_mouse_button({"x": 50, "y": 60, "button": "middle", "pressed": False})
    assert len(b._events) == 1
    assert b._events[0].type == "click"
    assert b._events[0].button == "middle"
    assert b._events[0].pressed is False


def test_left_click_unaffected_by_middle_click_handling():
    """Confirms ordinary click/drag handling for other buttons is
    unaffected by middle now going through the same generic path."""
    b = make_bare_bridge()
    b._handle_mouse_button({"x": 10, "y": 10, "button": "left", "pressed": True})
    b._handle_mouse_button({"x": 10, "y": 10, "button": "left", "pressed": False})
    assert len(b._events) == 2
    assert all(isinstance(e, ClickEvent) for e in b._events)


def test_still_held_middle_button_at_stop_flushes_as_click():
    """stop()'s own still-held-at-capture-end flush loop treats a
    still-held middle button the same generic way it treats any other
    still-held button now -- logged as a press-only ClickEvent, same
    as recorder.py's own Recorder.stop() does for the pynput path."""
    b = make_bare_bridge()
    b._handle_mouse_button({"x": 50, "y": 60, "button": "middle", "pressed": True})

    b._proc = None
    b._reader_thread = None
    events = b.stop()

    assert len(events) == 1
    assert events[0].type == "click"
    assert events[0].button == "middle"
    assert events[0].pressed is True
    assert (events[0].x, events[0].y) == (50, 60)


def test_letter_key_becomes_typed_text():
    b = make_bare_bridge()
    b._handle_key({"vk": 0x48, "pressed": True})   # 'h'
    b._handle_key({"vk": 0x48, "pressed": False})
    b._handle_key({"vk": 0x49, "pressed": True})   # 'i'
    b._handle_key({"vk": 0x49, "pressed": False})
    b._flush_pending_text()

    typed = [e for e in b._events if isinstance(e, TypedTextEvent)]
    assert len(typed) == 1
    assert typed[0].text == "hi"


def test_ctrl_plus_letter_is_combo_not_typed_text():
    b = make_bare_bridge()
    b._handle_key({"vk": 0x11, "pressed": True})   # ctrl down
    b._handle_key({"vk": 0x53, "pressed": True})   # 's' down, while ctrl held
    b._handle_key({"vk": 0x53, "pressed": False})
    b._handle_key({"vk": 0x11, "pressed": False})

    assert not any(isinstance(e, TypedTextEvent) for e in b._events)
    combos = [e for e in b._events if isinstance(e, KeyEvent) and e.modifiers]
    # Press AND release of the combo key must both be recorded -- a
    # release-less combo would leave the key "stuck down" on playback.
    assert len(combos) == 2
    assert combos[0].key == "s" and combos[0].pressed is True
    assert combos[1].key == "s" and combos[1].pressed is False
    assert combos[0].modifiers == ["ctrl"]
    assert combos[1].modifiers == ["ctrl"]


def test_unmapped_vk_falls_back_to_bracket_format():
    b = make_bare_bridge()
    b._handle_key({"vk": 255, "pressed": True})
    b._handle_key({"vk": 255, "pressed": False})

    keys = [e for e in b._events if isinstance(e, KeyEvent)]
    assert keys[0].key == "<vk_255>"


def test_held_real_key_autorepeat_is_not_collapsed():
    """Same fix as recorder.py's: a held real key must record every
    individual press, not collapse to one. Only unresolvable vendor
    codes (see test_unmapped_vk_falls_back_to_bracket_format) collapse."""
    b = make_bare_bridge()
    for _ in range(10):
        b._handle_key({"vk": 0x26, "pressed": True})  # up arrow, repeated
    b._handle_key({"vk": 0x26, "pressed": False})

    presses = [e for e in b._events if isinstance(e, KeyEvent) and e.pressed]
    assert len(presses) == 10


def test_vendor_keycode_burst_collapses_to_one_event():
    b = make_bare_bridge()
    for _ in range(10):
        b._handle_key({"vk": 255, "pressed": True})  # unresolvable -- <vk_255>
    b._handle_key({"vk": 255, "pressed": False})

    keys = [e for e in b._events if isinstance(e, KeyEvent)]
    assert len(keys) == 2  # one press, one release -- the burst collapsed
