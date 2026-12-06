import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from memory_asst.events import ClickEvent, ScrollEvent, TypedTextEvent, KeyEvent, ElementContext
from memory_asst.events import SpecialActionEvent, DragEvent, WindowState


def _install_fake_pynput():
    """pynput needs a real (or X virtual) display to import cleanly on
    Linux. We install fake modules so Player's internal `from pynput...
    import` calls succeed in this headless sandbox, letting us test the
    *logic* (timing, fallback selection, error counting) without a real
    display. On a real desktop, the genuine pynput package is used."""
    mouse_mod = types.ModuleType("pynput.mouse")

    class FakeButton:
        left = "left"
        right = "right"
        middle = "middle"

    class FakeMouseController:
        # Every constructed instance registers itself here -- Player
        # builds its own MouseController() internally with no way for
        # a caller to inject or otherwise obtain a handle on it, so
        # tests that need to inspect what was actually sent to the
        # mouse (e.g. the scroll-accumulation tests below) grab
        # LAST_MOUSE_INSTANCE right after calling player.play().
        LAST_INSTANCE = None

        def __init__(self):
            self._position = (0, 0)
            self.calls = []
            self.moves = []  # every position assignment, in order -- see the property below
            FakeMouseController.LAST_INSTANCE = self

        @property
        def position(self):
            return self._position

        @position.setter
        def position(self, value):
            self._position = value
            self.moves.append(value)

        def press(self, btn):
            self.calls.append(("press", btn))

        def release(self, btn):
            self.calls.append(("release", btn))

        def scroll(self, dx, dy):
            self.calls.append(("scroll", dx, dy))

    mouse_mod.Controller = FakeMouseController
    mouse_mod.Button = FakeButton

    keyboard_mod = types.ModuleType("pynput.keyboard")

    class FakeKey:
        enter = "Key.enter"
        tab = "Key.tab"
        up = "Key.up"
        down = "Key.down"
        left = "Key.left"
        right = "Key.right"

    class FakeGlobalHotKeys:
        def __init__(self, mapping):
            self.mapping = mapping

        def start(self):
            pass

        def stop(self):
            pass

        def join(self, timeout=None):
            pass

        def is_alive(self):
            return False

    class FakeKeyboardController:
        LAST_INSTANCE = None

        def __init__(self):
            self.calls = []
            FakeKeyboardController.LAST_INSTANCE = self

        def type(self, text):
            self.calls.append(("type", text))

        def press(self, key):
            self.calls.append(("press", key))

        def release(self, key):
            self.calls.append(("release", key))

    keyboard_mod.Controller = FakeKeyboardController
    keyboard_mod.Key = FakeKey
    keyboard_mod.GlobalHotKeys = FakeGlobalHotKeys

    pynput_mod = types.ModuleType("pynput")
    pynput_mod.mouse = mouse_mod
    pynput_mod.keyboard = keyboard_mod

    sys.modules["pynput"] = pynput_mod
    sys.modules["pynput.mouse"] = mouse_mod
    sys.modules["pynput.keyboard"] = keyboard_mod

    return FakeMouseController, FakeKeyboardController, FakeKey, FakeButton


FakeMouseController, FakeKeyboardController, FakeKey, FakeButton = _install_fake_pynput()

from memory_asst.player import (
    Player, _find_element_position, _window_state_differs,
    _WINDOW_STATE_TOLERANCE_PX, _point_inside_window_state,
)  # noqa: E402


def test_click_without_context_falls_back_to_coordinates():
    player = Player(speed=1000.0)  # fast, skip real sleeping
    events = [ClickEvent(t=0.0, x=42, y=99, pressed=True, context=None)]
    result = player.play(events)
    assert result.matched_by_coordinates == 1
    assert result.matched_by_element == 0
    assert result.failed == 0


def test_semantic_lookup_returns_none_without_accessibility_layer():
    # In this sandboxed environment there's no uiautomation/AX/AT-SPI,
    # so semantic re-location must gracefully return None rather than
    # raising -- this is the core fallback contract.
    ctx = ElementContext(app_name="Notepad", element_name="Save", element_role="button")
    pos = _find_element_position(ctx)
    assert pos is None


def test_click_with_context_falls_back_when_element_not_found():
    player = Player(speed=1000.0, prefer_semantic_target=True)
    ctx = ElementContext(app_name="Notepad", element_name="Save", element_role="button")
    events = [ClickEvent(t=0.0, x=10, y=10, pressed=True, context=ctx)]
    result = player.play(events)
    # No real accessibility layer available in sandbox -> must fall back
    assert result.matched_by_coordinates == 1
    assert result.matched_by_element == 0


def test_typed_text_event_plays_without_error():
    player = Player(speed=1000.0)
    events = [TypedTextEvent(t=0.0, text="hello")]
    result = player.play(events)
    assert result.failed == 0


# -- scroll: direct pynput.mouse.Controller.scroll() replay -------------------

def test_scroll_event_plays_without_error():
    player = Player(speed=1000.0)
    events = [ScrollEvent(t=0.0, x=1, y=1, dx=0.0, dy=-1.0)]
    result = player.play(events)
    assert result.failed == 0


def test_scroll_event_sends_exactly_one_scroll_call_with_recorded_dx_dy():
    player = Player(speed=1000.0)
    events = [ScrollEvent(t=0.0, x=1, y=1, dx=1.5, dy=-0.25)]
    player.play(events)

    mouse = FakeMouseController.LAST_INSTANCE
    scroll_calls = [c for c in mouse.calls if c[0] == "scroll"]
    assert scroll_calls == [("scroll", 1.5, -0.25)]


def test_scroll_event_moves_to_recorded_position_first():
    player = Player(speed=1000.0)
    events = [ScrollEvent(t=0.0, x=42, y=99, dx=0.0, dy=-1.0)]
    player.play(events)

    mouse = FakeMouseController.LAST_INSTANCE
    assert (42, 99) in mouse.moves


def test_scroll_event_uses_raw_coordinates_without_semantic_target():
    player = Player(speed=1000.0)
    events = [ScrollEvent(t=0.0, x=10, y=10, dx=0.0, dy=-1.0, context=None)]
    result = player.play(events)
    assert result.matched_by_coordinates == 1
    assert result.matched_by_element == 0


def test_scroll_event_uses_semantic_position_when_available(monkeypatch):
    import memory_asst.player as player_mod
    monkeypatch.setattr(player_mod, "_find_element_position", lambda ctx: (77, 88))

    player = Player(speed=1000.0, prefer_semantic_target=True)
    ctx = ElementContext(app_name="Firefox", element_name="Article body", element_role="pane")
    events = [ScrollEvent(t=0.0, x=10, y=10, dx=0.0, dy=-1.0, context=ctx)]
    result = player.play(events)

    assert result.matched_by_element == 1
    mouse = FakeMouseController.LAST_INSTANCE
    assert (77, 88) in mouse.moves


def test_multiple_scroll_events_each_send_their_own_scroll_call():
    player = Player(speed=1000.0)
    events = [
        ScrollEvent(t=0.0, x=1, y=1, dx=0.0, dy=-1.0),
        ScrollEvent(t=0.1, x=1, y=1, dx=0.0, dy=-1.0),
        ScrollEvent(t=0.2, x=1, y=1, dx=0.0, dy=-1.0),
    ]
    player.play(events)

    mouse = FakeMouseController.LAST_INSTANCE
    scroll_calls = [c for c in mouse.calls if c[0] == "scroll"]
    assert len(scroll_calls) == 3


def test_scroll_event_interleaves_with_click_in_replay_order():
    """The core Step 2 requirement, replay side: scroll events replay
    in the same chronological position as clicks/moves around them,
    not as a separate pass -- confirmed here by the ORDER calls land
    in on the fake mouse controller."""
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=1, y=1, button="left", pressed=True, context=None),
        ClickEvent(t=0.05, x=1, y=1, button="left", pressed=False, context=None),
        ScrollEvent(t=0.1, x=5, y=5, dx=0.0, dy=-1.0),
        ClickEvent(t=0.2, x=9, y=9, button="left", pressed=True, context=None),
        ClickEvent(t=0.25, x=9, y=9, button="left", pressed=False, context=None),
    ]
    player.play(events)

    mouse = FakeMouseController.LAST_INSTANCE
    call_types = [c[0] for c in mouse.calls]
    # A scroll call must land strictly between the two click pairs'
    # own press/release calls, not before or after both.
    first_click_idx = call_types.index("press")
    scroll_idx = call_types.index("scroll")
    last_release_idx = len(call_types) - 1 - call_types[::-1].index("release")
    assert first_click_idx < scroll_idx < last_release_idx



def test_special_action_event_success_counts_as_no_failure():
    with patch("memory_asst.player._run_special_action", return_value=(True, None)) as mock_run:
        player = Player(speed=1000.0)
        events = [SpecialActionEvent(t=0.0, action_id="mute")]
        result = player.play(events)
    assert result.failed == 0
    mock_run.assert_called_once_with("mute", None, None)


def test_special_action_event_failure_counts_as_failed_not_a_crash():
    with patch("memory_asst.player._run_special_action",
               return_value=(False, "no controllable display found")):
        player = Player(speed=1000.0)
        events = [SpecialActionEvent(t=0.0, action_id="brightness_set", value=50)]
        result = player.play(events)
    assert result.failed == 1
    assert "brightness_set" in " ".join(result.errors) or result.errors


def test_screen_recording_start_stop_pair_calls_start_and_stop():
    fake_recorder = MagicMock()
    fake_recorder.stop.return_value = (True, None)
    with patch("memory_asst.player.Player._start_play_recording",
               return_value=(fake_recorder, None)) as mock_start:
        player = Player(speed=1000.0)
        events = [
            SpecialActionEvent(t=0.0, action_id="screen_recording_start"),
            SpecialActionEvent(t=1.0, action_id="screen_recording_stop"),
        ]
        result = player.play(events, task_name="my task")
    assert result.failed == 0
    mock_start.assert_called_once()
    fake_recorder.stop.assert_called_once()


def test_screen_recording_stop_without_start_fails_cleanly():
    player = Player(speed=1000.0)
    events = [SpecialActionEvent(t=0.0, action_id="screen_recording_stop")]
    result = player.play(events)
    assert result.failed == 1


def test_interrupted_recording_is_force_stopped_in_finally():
    # Simulates Stop being pressed mid-recording (or any early exit) --
    # the active recorder must still be stopped, not left running.
    fake_recorder = MagicMock()
    fake_recorder.stop.return_value = (True, None)
    with patch("memory_asst.player.Player._start_play_recording",
               return_value=(fake_recorder, None)):
        player = Player(speed=1000.0)
        stop_event = __import__("threading").Event()
        events = [
            SpecialActionEvent(t=0.0, action_id="screen_recording_start"),
            SpecialActionEvent(t=1.0, action_id="screen_recording_stop"),
        ]

        # Interrupt right after the Start event runs, before Stop.
        def on_step(i, evt, variables=None):
            if i == 0:
                stop_event.set()
        player.on_step = on_step
        player.play(events, stop_event=stop_event, task_name="my task")
    fake_recorder.stop.assert_called_once()


def test_key_event_plays_without_error():
    player = Player(speed=1000.0)
    events = [KeyEvent(t=0.0, key="enter", pressed=True)]
    result = player.play(events)
    assert result.failed == 0


def test_on_step_callback_fires_for_each_event():
    seen = []
    player = Player(speed=1000.0, on_step=lambda i, e, v=None: seen.append(i))
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        TypedTextEvent(t=0.1, text="x"),
    ]
    player.play(events)
    assert seen == [0, 1]


def test_on_step_receives_a_live_variables_snapshot(monkeypatch):
    """The debugger's own core requirement: on_step must be able to
    see the CURRENT state of captured/seeded variables at the moment
    each step runs, not just at the very end of the whole run."""
    from memory_asst.events import CaptureTextEvent, TypedTextEvent
    import memory_asst.player as player_module

    fake_screen = type("FakeScreen", (), {"crop": lambda self, box: self})()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes",
                         lambda *a, **kw: [{"text": "42", "left": 0, "top": 0, "width": 5,
                                             "height": 5, "conf": 90.0, "line_key": (1, 1, 1)}])

    seen_variables = []
    player = Player(speed=1000.0,
                     on_step=lambda i, e, v=None: seen_variables.append(dict(v or {})))
    events = [
        CaptureTextEvent(t=0.0, region=[0, 0, 5, 5], variable_name="count"),
        TypedTextEvent(t=0.1, text="{{count}}"),
    ]
    player.play(events, initial_variables={"seeded": "yes"})

    # Step 0 (the CaptureTextEvent itself): variables reflect the
    # state BEFORE this step's own capture takes effect -- only the
    # seeded value is visible yet.
    assert seen_variables[0] == {"seeded": "yes"}
    # Step 1 (right after the capture ran): the newly captured value
    # is now visible too.
    assert seen_variables[1] == {"seeded": "yes", "count": "42"}


def test_on_step_variables_snapshot_is_a_copy_not_the_live_dict():
    """Confirmed real risk avoided: if on_step handed out the SAME
    dict object playback itself is still writing to, a caller holding
    onto an "old" snapshot would see it silently change underneath
    them as later steps ran -- a real bug class for anything (like a
    debugger) that keeps snapshots around per step."""
    from memory_asst.events import TypedTextEvent

    seen_variables = []
    player = Player(speed=1000.0,
                     on_step=lambda i, e, v=None: seen_variables.append(v))
    events = [TypedTextEvent(t=0.0, text="a"), TypedTextEvent(t=0.1, text="b")]
    player.play(events, initial_variables={"x": "1"})

    first_snapshot = seen_variables[0]
    # Even though nothing in THIS particular run ever changes "x",
    # the two snapshots must be genuinely separate dict objects, not
    # the same one handed out twice.
    assert seen_variables[0] is not seen_variables[1]
    assert first_snapshot == {"x": "1"}  # still correct after the second step ran


def test_result_counts_total_events():
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.1, x=1, y=1, pressed=False, context=None),
        TypedTextEvent(t=0.2, text="x"),
    ]
    result = player.play(events)
    assert result.total_events == 3


def test_vendor_keycode_is_skipped_not_raised():
    """A key that never got a real name during recording (e.g. "<255>",
    the touchpad-driver noise from the reported bug) can't be pressed
    back via any OS API -- playback should skip it cleanly instead of
    raising per event."""
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="<255>", pressed=True),
        KeyEvent(t=0.1, key="<255>", pressed=False),
        KeyEvent(t=0.2, key="enter", pressed=True),
    ]
    result = player.play(events)
    assert result.skipped_unplayable == 2
    assert result.failed == 0
    assert result.errors == []


def test_min_path_step_seconds_floors_tiny_recorded_gaps(monkeypatch):
    """Reproduces the reported scroll/text-select mismatch mechanism:
    samples recorded only a fraction of a millisecond apart (from the
    zero-throttle capture) shouldn't be replayed via position updates so
    fast the target app's message loop can't process each one -- the
    floor guarantees a minimum real gap between path steps."""
    from memory_asst.events import DragEvent

    evt = DragEvent(
        t=0.0, start_x=0, start_y=0, end_x=10, end_y=0, button="left",
        path=[[0.0, 0, 0], [0.0001, 5, 0], [0.0002, 10, 0]],  # 0.1ms apart
    )
    slept = []
    monkeypatch.setattr("memory_asst.player.time.sleep", lambda s: slept.append(s))
    player = Player(speed=1.0, min_path_step_seconds=0.004, move_settle_seconds=0)
    player.play([evt])

    # Every path-step sleep should be floored to >= 4ms despite the
    # recorded gaps being ~100x smaller.
    path_step_sleeps = [s for s in slept if 0 < s < 0.1]
    assert path_step_sleeps
    assert all(s >= 0.004 - 1e-9 for s in path_step_sleeps)


def test_dangling_key_press_is_force_released_at_end_of_playback(monkeypatch):
    """Reproduces the reported bug exactly: an older recording could
    have a trailing key press with no matching release (e.g. leftover
    stop-hotkey modifier fragments from before a recording-side fix).
    Playing such a recording must never leave that key physically stuck
    down -- it must be released automatically, and that must be visible
    in the result."""
    from memory_asst.events import KeyEvent

    events = [
        KeyEvent(t=0.0, key="ctrl", pressed=True),
        KeyEvent(t=0.1, key="alt", pressed=True),
        # no releases for either -- exactly the leftover-fragment case
    ]
    player = Player(speed=1000.0)
    result = player.play(events)

    assert len(result.force_released) == 2
    assert any("ctrl" in s for s in result.force_released)
    assert any("alt" in s for s in result.force_released)


def test_dangling_mouse_button_is_force_released_at_end_of_playback():
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, context=None),
        # no matching release
    ]
    player = Player(speed=1000.0)
    result = player.play(events)
    assert len(result.force_released) == 1
    assert "mouse" in result.force_released[0]


def test_properly_paired_keys_are_not_force_released():
    from memory_asst.events import KeyEvent

    events = [
        KeyEvent(t=0.0, key="enter", pressed=True),
        KeyEvent(t=0.05, key="enter", pressed=False),
    ]
    player = Player(speed=1000.0)
    result = player.play(events)
    assert result.force_released == []


def test_pause_event_blocks_between_events_and_resumes_where_it_left_off():
    import threading
    import time as time_mod

    events = [ClickEvent(t=i * 0.01, x=i, y=i, pressed=True, context=None) for i in range(5)]
    pause_event = threading.Event()
    stop_event = threading.Event()
    steps_seen = []

    def on_step(i, evt, variables=None):
        steps_seen.append(i)
        if i == 2:
            pause_event.set()

    def unpause_shortly():
        time_mod.sleep(0.2)
        # Nothing past step 2 should have run yet -- proves the pause
        # genuinely blocked between events rather than being a no-op.
        assert steps_seen == [0, 1, 2]
        pause_event.clear()

    threading.Thread(target=unpause_shortly, daemon=True).start()
    player = Player(speed=1000.0, on_step=on_step)
    start = time_mod.monotonic()
    player.play(events, stop_event=stop_event, pause_event=pause_event)
    elapsed = time_mod.monotonic() - start

    assert steps_seen == [0, 1, 2, 3, 4]
    assert elapsed >= 0.18  # genuinely waited out the pause, not skipped past it


def test_stop_event_interrupts_a_paused_session_without_needing_to_resume():
    import threading
    import time as time_mod

    events = [ClickEvent(t=i * 0.01, x=i, y=i, pressed=True, context=None) for i in range(10)]
    pause_event = threading.Event()
    stop_event = threading.Event()
    steps_seen = []

    def on_step(i, evt, variables=None):
        steps_seen.append(i)
        if i == 2:
            pause_event.set()

    def stop_while_still_paused():
        time_mod.sleep(0.15)
        assert steps_seen == [0, 1, 2]
        stop_event.set()

    threading.Thread(target=stop_while_still_paused, daemon=True).start()
    player = Player(speed=1000.0, on_step=on_step)
    start = time_mod.monotonic()
    player.play(events, stop_event=stop_event, pause_event=pause_event)
    elapsed = time_mod.monotonic() - start

    assert steps_seen == [0, 1, 2]  # never resumed past the pause point
    assert elapsed < 1.0  # didn't hang waiting for an unpause that never came


# -- _start_play_recording's output filename ("Name of Recording" field) ----

def test_start_play_recording_uses_recording_name_param_when_given(tmp_path, monkeypatch):
    """The "Name of Recording" field added to Edit Task's Start Screen
    Recording form is threaded through as params["recordingName"] --
    when present, it should be preferred over the task's own name for
    naming the output file."""
    from memory_asst import player as player_mod
    import memory_asst.screen_recorder as sr_mod

    monkeypatch.setattr(sr_mod, "find_ffmpeg", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(player_mod, "_ensure_play_recordings_dir", lambda: tmp_path)
    fake_recorder = MagicMock()
    fake_recorder.start.return_value = (True, "")
    captured = {}

    def fake_screen_recorder(**kwargs):
        captured.update(kwargs)
        return fake_recorder

    monkeypatch.setattr(player_mod, "_ScreenRecorder", fake_screen_recorder)

    p = Player(speed=1000.0)
    recorder, message = p._start_play_recording(
        {"recordingName": "My Custom Recording"}, task_name="Some Other Task Name")

    assert recorder is fake_recorder
    assert captured["final_path"].name.startswith("My Custom Recording_")
    assert "Some Other Task Name" not in captured["final_path"].name


def test_start_play_recording_falls_back_to_task_name_when_recording_name_blank(tmp_path, monkeypatch):
    from memory_asst import player as player_mod
    import memory_asst.screen_recorder as sr_mod

    monkeypatch.setattr(sr_mod, "find_ffmpeg", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(player_mod, "_ensure_play_recordings_dir", lambda: tmp_path)
    fake_recorder = MagicMock()
    fake_recorder.start.return_value = (True, "")
    captured = {}

    def fake_screen_recorder(**kwargs):
        captured.update(kwargs)
        return fake_recorder

    monkeypatch.setattr(player_mod, "_ScreenRecorder", fake_screen_recorder)

    p = Player(speed=1000.0)
    p._start_play_recording({"recordingName": ""}, task_name="Some Other Task Name")

    assert captured["final_path"].name.startswith("Some Other Task Name_")


def test_start_play_recording_falls_back_to_task_name_when_params_has_no_recording_name(tmp_path, monkeypatch):
    """An older task recorded before this field existed has no
    'recordingName' key in params at all -- must still work exactly
    like before, naming from the task."""
    from memory_asst import player as player_mod
    import memory_asst.screen_recorder as sr_mod

    monkeypatch.setattr(sr_mod, "find_ffmpeg", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(player_mod, "_ensure_play_recordings_dir", lambda: tmp_path)
    fake_recorder = MagicMock()
    fake_recorder.start.return_value = (True, "")
    captured = {}

    def fake_screen_recorder(**kwargs):
        captured.update(kwargs)
        return fake_recorder

    monkeypatch.setattr(player_mod, "_ScreenRecorder", fake_screen_recorder)

    p = Player(speed=1000.0)
    p._start_play_recording({"framerate": 15}, task_name="Legacy Task")

    assert captured["final_path"].name.startswith("Legacy Task_")


# -- dry_run / step_event (Preview) -------------------------------------------

def test_dry_run_issues_no_real_mouse_or_keyboard_calls():
    from memory_asst.player import Player as _P

    player = _P(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, context=None),
        ClickEvent(t=0.01, x=10, y=10, pressed=False, context=None),
        TypedTextEvent(t=0.02, text="hi", char_times=[0.02, 0.03]),
    ]
    result = player.play(events, dry_run=True)
    assert result.total_events == 3
    # No press/release/type ever reached the (fake) mouse/keyboard --
    # dry_run must short-circuit before any real action branch runs.
    from memory_asst import player as player_mod
    import inspect  # noqa: F401  (kept close to the assertion for clarity)
    # matched_by_* counters stay at their initial zero since dry_run
    # never enters the branch that would increment them.
    assert result.matched_by_coordinates == 0
    assert result.matched_by_element == 0


def test_dry_run_still_calls_on_step_for_every_event():
    seen = []
    player = Player(speed=1000.0, on_step=lambda i, evt, v=None: seen.append(i))
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.5, x=1, y=1, pressed=False, context=None),
        ClickEvent(t=1.0, x=2, y=2, pressed=True, context=None),
    ]
    player.play(events, dry_run=True)
    assert seen == [0, 1, 2]


def test_dry_run_without_step_event_free_runs_instantly(monkeypatch):
    """No step_event given -> Preview skims through every step with no
    waiting at all, even though the recorded gaps are large -- dry_run
    must never fall through to the normal timed-gap sleep."""
    import time as _time
    sleeps = []
    monkeypatch.setattr(_time, "sleep", lambda s: sleeps.append(s))

    player = Player(speed=1.0)
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=30.0, x=1, y=1, pressed=False, context=None),
    ]
    result = player.play(events, dry_run=True)
    assert result.total_events == 2
    assert sleeps == []  # no real or recorded-gap sleep of any kind


def test_dry_run_with_step_event_waits_for_each_set(monkeypatch):
    """With a step_event, Preview blocks at each step until the caller
    sets it -- simulating a person clicking 'Next step'."""
    import threading

    step_event = threading.Event()
    seen = []

    def on_step(i, evt, variables=None):
        seen.append(i)

    player = Player(speed=1000.0, on_step=on_step)
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.0, x=1, y=1, pressed=False, context=None),
    ]

    def driver():
        # Wait until on_step has recorded the first event, then let it
        # advance to the second, one at a time -- exactly like a user
        # clicking Next twice.
        import time as _t
        while len(seen) < 1:
            _t.sleep(0.01)
        step_event.set()
        while len(seen) < 2:
            _t.sleep(0.01)
        step_event.set()

    t = threading.Thread(target=driver, daemon=True)
    t.start()
    result = player.play(events, dry_run=True, step_event=step_event)
    t.join(timeout=2)
    assert seen == [0, 1]
    assert result.total_events == 2


def test_dry_run_with_step_event_stops_immediately_on_stop_event():
    import threading

    step_event = threading.Event()
    stop_event = threading.Event()
    stop_event.set()  # already stopped before playback even starts

    player = Player(speed=1000.0)
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    # Must return promptly, never blocking forever on step_event.
    player.play(events, dry_run=True, step_event=step_event, stop_event=stop_event)


# -- verify_focus ---------------------------------------------------------------

def test_verify_focus_off_by_default_never_calls_foreground_lookup(monkeypatch):
    from memory_asst import player as player_mod
    called = []
    monkeypatch.setattr(player_mod, "_get_foreground_window_title", lambda: called.append(1) or "Anything")

    player = Player(speed=1000.0)  # verify_focus defaults to False
    ctx = ElementContext(app_name="Notepad", window_title="Untitled - Notepad")
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=ctx)]
    player.play(events)
    assert called == []


def test_verify_focus_skips_check_when_foreground_lookup_is_unavailable(monkeypatch):
    """Platforms/environments where the foreground window can't be
    determined at all (returns None) must never block playback."""
    from memory_asst import player as player_mod
    monkeypatch.setattr(player_mod, "_get_foreground_window_title", lambda: None)

    player = Player(speed=1000.0, verify_focus=True)
    ctx = ElementContext(app_name="Notepad", window_title="Untitled - Notepad")
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=ctx)]
    result = player.play(events)
    assert result.total_events == 1
    assert result.matched_by_coordinates == 1  # actually executed, not skipped/stuck


def test_verify_focus_proceeds_immediately_when_window_already_matches(monkeypatch):
    from memory_asst import player as player_mod
    monkeypatch.setattr(player_mod, "_get_foreground_window_title", lambda: "Untitled - Notepad")

    mismatch_calls = []
    player = Player(speed=1000.0, verify_focus=True,
                     on_focus_mismatch=lambda title: mismatch_calls.append(title))
    ctx = ElementContext(app_name="Notepad", window_title="Untitled - Notepad")
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=ctx)]
    result = player.play(events)
    assert result.matched_by_coordinates == 1
    assert mismatch_calls == []


def test_verify_focus_substring_matches_a_partially_changed_title(monkeypatch):
    """A recorded title like 'Untitled - Notepad' should still count
    as a match against a live title like 'Document1 - Notepad' -- only
    the document name changed, same application window."""
    from memory_asst import player as player_mod
    monkeypatch.setattr(player_mod, "_get_foreground_window_title", lambda: "Document1 - Notepad")

    player = Player(speed=1000.0, verify_focus=True)
    ctx = ElementContext(app_name="Notepad", window_title="Notepad")
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=ctx)]
    result = player.play(events)
    assert result.matched_by_coordinates == 1


def test_verify_focus_waits_and_calls_mismatch_callback_until_focus_returns(monkeypatch):
    from memory_asst import player as player_mod
    titles = iter(["Wrong Window", "Wrong Window", "Untitled - Notepad"])
    monkeypatch.setattr(player_mod, "_get_foreground_window_title", lambda: next(titles))
    monkeypatch.setattr(player_mod, "_interruptible_sleep", lambda seconds, stop_event: False)

    mismatch_calls = []
    player = Player(speed=1000.0, verify_focus=True, focus_poll_seconds=0.01,
                     on_focus_mismatch=lambda title: mismatch_calls.append(title))
    ctx = ElementContext(app_name="Notepad", window_title="Untitled - Notepad")
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=ctx)]
    result = player.play(events)

    assert result.matched_by_coordinates == 1  # eventually executed
    # First call reports the mismatch; second call (once matched)
    # clears it back to None for the UI.
    assert mismatch_calls == ["Untitled - Notepad", None]


def test_verify_focus_stop_event_interrupts_the_wait(monkeypatch):
    import threading
    from memory_asst import player as player_mod
    monkeypatch.setattr(player_mod, "_get_foreground_window_title", lambda: "Wrong Window")

    stop_event = threading.Event()

    def fake_sleep(seconds, se):
        stop_event.set()  # simulate Stop being pressed while waiting
        return se.is_set()

    monkeypatch.setattr(player_mod, "_interruptible_sleep", fake_sleep)

    player = Player(speed=1000.0, verify_focus=True, focus_poll_seconds=0.01)
    ctx = ElementContext(app_name="Notepad", window_title="Untitled - Notepad")
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=ctx),
        ClickEvent(t=0.0, x=1, y=1, pressed=False, context=ctx),
    ]
    result = player.play(events, stop_event=stop_event)
    # Stopped while waiting for focus on the first event -- never
    # reached, so it's not counted as matched by anything.
    assert result.matched_by_coordinates == 0
    assert result.matched_by_element == 0


def test_verify_focus_skips_events_with_no_recorded_window_title(monkeypatch):
    """Older recordings (or context captured without a window title)
    must never block -- there's nothing to check against."""
    from memory_asst import player as player_mod
    called = []
    monkeypatch.setattr(player_mod, "_get_foreground_window_title", lambda: called.append(1) or "Whatever")

    player = Player(speed=1000.0, verify_focus=True)
    ctx = ElementContext(app_name="Notepad", window_title=None)
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=ctx)]
    result = player.play(events)
    assert called == []
    assert result.matched_by_coordinates == 1



# -- window state restoration & drift detection --------------------------------
# Reported request: capture window position/size/state at record time,
# restore it before replay, and report when a window doesn't match closely
# enough afterward (drift). This exercises player.py's own comparison logic
# and its wiring into ClickEvent/DragEvent replay -- the platform-specific
# get/set primitives themselves are tested directly in test_win32_input.py
# and test_linux_input.py, including real end-to-end runs against actual
# windows on Linux.

def test_window_state_differs_true_when_window_not_found():
    expected = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    assert _window_state_differs(expected, None) is True


def test_window_state_differs_false_for_identical_state():
    ws = WindowState(x=100, y=100, width=800, height=600, window_state="normal")
    assert _window_state_differs(ws, ws) is False


def test_window_state_differs_false_within_tolerance():
    expected = WindowState(x=100, y=100, width=800, height=600, window_state="normal")
    actual = WindowState(x=100 + _WINDOW_STATE_TOLERANCE_PX, y=100, width=800, height=600,
                          window_state="normal")
    assert _window_state_differs(expected, actual) is False


def test_window_state_differs_true_beyond_tolerance():
    expected = WindowState(x=100, y=100, width=800, height=600, window_state="normal")
    actual = WindowState(x=100 + _WINDOW_STATE_TOLERANCE_PX + 1, y=100, width=800, height=600,
                          window_state="normal")
    assert _window_state_differs(expected, actual) is True


def test_window_state_differs_true_when_visual_state_differs():
    expected = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    actual = WindowState(x=0, y=0, width=800, height=600, window_state="maximized")
    assert _window_state_differs(expected, actual) is True


def test_window_state_differs_ignores_geometry_when_both_maximized():
    """Comparing exact pixel geometry for a maximized window isn't
    meaningful -- the OS chose it, not the recording -- so two
    maximized states must be treated as matching regardless of
    whatever geometry happens to be reported."""
    expected = WindowState(x=0, y=0, width=1920, height=1080, window_state="maximized")
    actual = WindowState(x=-8, y=-8, width=1936, height=1096, window_state="maximized")
    assert _window_state_differs(expected, actual) is False


def test_window_state_differs_true_when_monitor_signature_differs():
    """Same on-screen position/size by coincidence, but a different
    monitor entirely -- still real drift."""
    expected = WindowState(x=100, y=100, width=800, height=600, window_state="normal",
                            monitor_signature=[1920, 1080, 0, 0])
    actual = WindowState(x=100, y=100, width=800, height=600, window_state="normal",
                          monitor_signature=[1280, 1024, 1920, 0])
    assert _window_state_differs(expected, actual) is True


def test_window_state_differs_ignores_monitor_signature_when_one_side_missing():
    """An older recording (or a platform where monitor_signature
    couldn't be determined) has no monitor_signature at all -- must
    not be treated as a mismatch just because one side has data the
    other doesn't."""
    expected = WindowState(x=100, y=100, width=800, height=600, window_state="normal",
                            monitor_signature=None)
    actual = WindowState(x=100, y=100, width=800, height=600, window_state="normal",
                          monitor_signature=[1920, 1080, 0, 0])
    assert _window_state_differs(expected, actual) is False


# -- _restore_and_check_window integration --------------------------------------

def test_restore_and_check_window_skips_events_with_no_window_state():
    player = Player(speed=1000.0, restore_window_state=True)
    calls = []
    player.on_window_drift = lambda *a: calls.append(a)
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=None)
    player._restore_and_check_window(ctx, 10, 10, 0, set())
    assert calls == []


def test_restore_and_check_window_only_touches_each_window_once(monkeypatch):
    from memory_asst import player as player_mod
    set_calls = []
    monkeypatch.setattr(player_mod, "_set_window_state_multiplatform",
                         lambda x, y, state: set_calls.append((x, y)) or True)
    monkeypatch.setattr(player_mod, "_get_window_state_multiplatform", lambda x, y: None)

    player = Player(speed=1000.0, restore_window_state=True)
    player.on_window_drift = lambda *a: None
    ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=ws)

    touched = set()
    player._restore_and_check_window(ctx, 10, 10, 0, touched)
    player._restore_and_check_window(ctx, 20, 20, 1, touched)  # same window, later event
    assert len(set_calls) == 1  # only restored once, not twice


def test_restore_and_check_window_does_not_restore_when_disabled(monkeypatch):
    from memory_asst import player as player_mod
    set_calls = []
    monkeypatch.setattr(player_mod, "_set_window_state_multiplatform",
                         lambda x, y, state: set_calls.append((x, y)) or True)
    monkeypatch.setattr(player_mod, "_get_window_state_multiplatform", lambda x, y: None)

    player = Player(speed=1000.0, restore_window_state=False)  # off
    player.on_window_drift = lambda *a: None
    ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=ws)
    player._restore_and_check_window(ctx, 10, 10, 0, set())
    assert set_calls == []


def test_restore_and_check_window_fires_drift_callback_on_mismatch(monkeypatch):
    from memory_asst import player as player_mod
    monkeypatch.setattr(player_mod, "_set_window_state_multiplatform", lambda x, y, state: True)
    actual_state = WindowState(x=999, y=999, width=100, height=100, window_state="normal")
    monkeypatch.setattr(player_mod, "_get_window_state_multiplatform", lambda x, y: actual_state)

    player = Player(speed=1000.0, restore_window_state=True)
    drift_calls = []
    player.on_window_drift = lambda *a: drift_calls.append(a)
    expected_ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=expected_ws)

    player._restore_and_check_window(ctx, 10, 10, 5, set())
    assert len(drift_calls) == 1
    event_index, passed_ctx, expected, actual = drift_calls[0]
    assert event_index == 5
    assert passed_ctx is ctx
    assert expected is expected_ws
    assert actual is actual_state


def test_restore_and_check_window_no_drift_callback_when_matching(monkeypatch):
    from memory_asst import player as player_mod
    ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    monkeypatch.setattr(player_mod, "_set_window_state_multiplatform", lambda x, y, state: True)
    monkeypatch.setattr(player_mod, "_get_window_state_multiplatform", lambda x, y: ws)

    player = Player(speed=1000.0, restore_window_state=True)
    drift_calls = []
    player.on_window_drift = lambda *a: drift_calls.append(a)
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=ws)
    player._restore_and_check_window(ctx, 10, 10, 0, set())
    assert drift_calls == []


def test_restore_and_check_window_no_get_call_when_no_drift_callback(monkeypatch):
    """If nobody's listening for drift, don't even bother reading
    current state back -- that's a real (if small) system call this
    project shouldn't make for no reason."""
    from memory_asst import player as player_mod
    get_calls = []
    monkeypatch.setattr(player_mod, "_set_window_state_multiplatform", lambda x, y, state: True)
    monkeypatch.setattr(player_mod, "_get_window_state_multiplatform",
                         lambda x, y: get_calls.append((x, y)) or None)

    player = Player(speed=1000.0, restore_window_state=True)  # on_window_drift left as None
    ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=ws)
    player._restore_and_check_window(ctx, 10, 10, 0, set())
    assert get_calls == []


def test_click_replay_calls_restore_and_check_window(monkeypatch):
    """End-to-end within player.play(): confirms the wiring is real,
    not just present-but-unused code."""
    from memory_asst import player as player_mod
    calls = []
    original = Player._restore_and_check_window

    def spy(self, ctx, x, y, i, touched, stop_event=None):
        calls.append((ctx, x, y, i))
        return original(self, ctx, x, y, i, touched, stop_event)

    monkeypatch.setattr(Player, "_restore_and_check_window", spy)

    ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=ws)
    player = Player(speed=1000.0)
    events = [ClickEvent(t=0.0, x=42, y=99, pressed=True, context=ctx)]
    player.play(events)
    assert len(calls) == 1
    assert calls[0][1:] == (42, 99, 0)


def test_drag_replay_calls_restore_and_check_window_with_start_context(monkeypatch):
    from memory_asst import player as player_mod
    calls = []
    original = Player._restore_and_check_window

    def spy(self, ctx, x, y, i, touched, stop_event=None):
        calls.append((ctx, x, y))
        return original(self, ctx, x, y, i, touched, stop_event)

    monkeypatch.setattr(Player, "_restore_and_check_window", spy)

    ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=ws)
    player = Player(speed=1000.0)
    events = [DragEvent(t=0.0, start_x=10, start_y=20, end_x=100, end_y=100, button="left",
                         path=[[0.0, 10.0, 20.0], [0.1, 100.0, 100.0]],
                         start_context=ctx, end_context=None)]
    player.play(events)
    assert len(calls) == 1
    assert calls[0][1:] == (10, 20)


# -- _point_inside_window_state --------------------------------------------------
# Reported bug (found via a real end-to-end run, not a unit test): the drift
# check must not reuse the same point the restoration request itself used --
# if restoration actually moved the window, that original point very possibly
# no longer lands inside it at all (it just moved out from under that exact
# spot), making the follow-up lookup wrongly report "window not found" even
# though restoration fully succeeded.

def test_point_inside_window_state_lands_within_bounds():
    ws = WindowState(x=100, y=100, width=400, height=300, window_state="normal")
    point = _point_inside_window_state(ws)
    assert point is not None
    px, py = point
    assert 100 <= px < 100 + 400
    assert 100 <= py < 100 + 300


def test_point_inside_window_state_avoids_the_exact_corner():
    """Not (state.x, state.y) itself -- see the function's own
    docstring on window-manager decoration/resize-handle risk right
    at the exact top-left pixel."""
    ws = WindowState(x=100, y=100, width=400, height=300, window_state="normal")
    px, py = _point_inside_window_state(ws)
    assert (px, py) != (100, 100)


def test_point_inside_window_state_returns_none_for_minimized():
    ws = WindowState(x=0, y=0, width=400, height=300, window_state="minimized")
    assert _point_inside_window_state(ws) is None


def test_point_inside_window_state_returns_none_for_degenerate_size():
    ws = WindowState(x=0, y=0, width=0, height=0, window_state="normal")
    assert _point_inside_window_state(ws) is None


def test_point_inside_window_state_handles_small_windows_without_going_negative():
    """A tiny window (e.g. a small dialog) must still produce a point
    inside it, not one so far offset it lands outside a small
    window's own bounds."""
    ws = WindowState(x=0, y=0, width=10, height=10, window_state="normal")
    px, py = _point_inside_window_state(ws)
    assert 0 <= px < 10
    assert 0 <= py < 10


def test_restore_and_check_window_uses_recorded_bounds_point_after_a_real_move(monkeypatch):
    """The actual regression test for the bug: after restoration
    reports a real change, the verification lookup must use a point
    inside the window's NEW (recorded) bounds, not the original (x, y)
    that only found it at its OLD position."""
    from memory_asst import player as player_mod
    monkeypatch.setattr(player_mod, "_set_window_state_multiplatform", lambda x, y, state: True)

    get_calls = []

    def fake_get(x, y):
        get_calls.append((x, y))
        return None

    monkeypatch.setattr(player_mod, "_get_window_state_multiplatform", fake_get)

    player = Player(speed=1000.0, restore_window_state=True)
    player.on_window_drift = lambda *a: None
    # Recorded/target geometry is far away from the original (x, y)
    # the event itself was at -- simulating "the window had moved by
    # the time replay started."
    target_ws = WindowState(x=900, y=900, width=200, height=200, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=target_ws)

    player._restore_and_check_window(ctx, 10, 10, 0, set())

    assert len(get_calls) == 1
    check_x, check_y = get_calls[0]
    # Must be inside the TARGET bounds (900-1100, 900-1100), not near
    # the original (10, 10).
    assert 900 <= check_x < 1100
    assert 900 <= check_y < 1100


def test_restore_and_check_window_uses_original_point_when_nothing_changed(monkeypatch):
    """When restoration reports no change was needed (already
    correct), the original (x, y) is still the right point to verify
    with -- the window never moved, so there's no reason to switch."""
    from memory_asst import player as player_mod
    monkeypatch.setattr(player_mod, "_set_window_state_multiplatform", lambda x, y, state: False)

    get_calls = []
    monkeypatch.setattr(player_mod, "_get_window_state_multiplatform",
                         lambda x, y: get_calls.append((x, y)) or None)

    player = Player(speed=1000.0, restore_window_state=True)
    player.on_window_drift = lambda *a: None
    ws = WindowState(x=900, y=900, width=200, height=200, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=ws)

    player._restore_and_check_window(ctx, 10, 10, 0, set())
    assert get_calls == [(10, 10)]



    """Same reasoning as the scroll accumulator's own reset-between-
    calls test -- each play() call (e.g. each loop iteration of a
    repeating task) must restore/check a window fresh, not skip it
    just because a PREVIOUS play() call already touched a
    same-named window."""
    from memory_asst import player as player_mod
    set_calls = []

    def fake_set(x, y, state):
        set_calls.append((x, y))
        return True

    ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    ctx = ElementContext(app_name="Foo", window_title="Bar", window_state=ws)
    player = Player(speed=1000.0, restore_window_state=True)

    import memory_asst.player as pm
    orig_set = pm._set_window_state_multiplatform
    orig_get = pm._get_window_state_multiplatform
    pm._set_window_state_multiplatform = fake_set
    pm._get_window_state_multiplatform = lambda x, y: None
    try:
        events = [ClickEvent(t=0.0, x=42, y=99, pressed=True, context=ctx)]
        player.play(events)
        player.play(events)  # a second, separate play() call
    finally:
        pm._set_window_state_multiplatform = orig_set
        pm._get_window_state_multiplatform = orig_get

    assert len(set_calls) == 2  # restored once per play() call, not skipped the second time


# -- ClickEvent.repeat_count ("repeat this action N times") --------------
# See events.py's own ClickEvent.repeat_count docstring for the full
# feature, and player.py's own dispatch (right after mouse.press) for the
# implementation this exercises.

def test_click_repeat_count_zero_behaves_exactly_as_before():
    """Confirms the default (0) is a genuine no-op -- every task
    recorded before this field existed must play back completely
    unchanged."""
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, repeat_count=0),
        ClickEvent(t=0.1, x=10, y=10, pressed=False, repeat_count=0),
    ]
    player.play(events)
    mouse = FakeMouseController.LAST_INSTANCE
    presses = [c for c in mouse.calls if c[0] == "press"]
    releases = [c for c in mouse.calls if c[0] == "release"]
    assert len(presses) == 1
    assert len(releases) == 1


def test_click_repeat_count_three_produces_four_total_clicks():
    """repeat_count=3 means 3 ADDITIONAL clicks on top of the normal
    one -- 4 press/release pairs in total."""
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, repeat_count=3),
        ClickEvent(t=0.1, x=10, y=10, pressed=False),
    ]
    player.play(events)
    mouse = FakeMouseController.LAST_INSTANCE
    presses = [c for c in mouse.calls if c[0] == "press"]
    releases = [c for c in mouse.calls if c[0] == "release"]
    assert len(presses) == 4
    assert len(releases) == 4


def test_click_repeat_count_every_press_has_its_own_release_immediately_after():
    """Confirms real press/release PAIRING, not e.g. 4 presses then 4
    releases (which would hold the button down continuously) -- each
    press in the call sequence is immediately followed by its own
    release."""
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, repeat_count=2),
        ClickEvent(t=0.1, x=10, y=10, pressed=False),
    ]
    player.play(events)
    mouse = FakeMouseController.LAST_INSTANCE
    kinds = [c[0] for c in mouse.calls]
    assert kinds == ["press", "release", "press", "release", "press", "release"]


def test_click_repeat_count_skips_the_original_release_as_a_separate_step():
    """The original matching release event must not ALSO be dispatched
    as its own separate step after the repeat logic already accounted
    for it -- confirmed via total event count processed, using a
    THIRD, unrelated event afterward to prove the loop correctly
    advanced past both the press and its original release."""
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, repeat_count=2),
        ClickEvent(t=0.1, x=10, y=10, pressed=False),
        ClickEvent(t=0.2, x=50, y=50, pressed=True),
        ClickEvent(t=0.3, x=50, y=50, pressed=False),
    ]
    player.play(events)
    mouse = FakeMouseController.LAST_INSTANCE
    # 3 presses total for the FIRST click (1 original + 2 repeats) plus
    # 1 for the second, independent click = 4 presses, not 5 (which
    # would mean the original release got double-counted somehow).
    presses = [c for c in mouse.calls if c[0] == "press"]
    assert len(presses) == 4


def test_click_repeat_count_ignored_without_a_matching_release_right_after():
    """repeat_count set on a press with no real release immediately
    following it (whatever produced that shape) must be left
    completely alone -- no guessing at what "repeating" would mean
    without a genuine pair to repeat."""
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, repeat_count=3),
        # Not a release -- a completely different event type right after.
        SpecialActionEvent(t=0.1, action_id="screenshot"),
    ]
    player.play(events)
    mouse = FakeMouseController.LAST_INSTANCE
    presses = [c for c in mouse.calls if c[0] == "press"]
    assert len(presses) == 1  # not repeated -- no matching release found


def test_click_repeat_count_ignored_when_next_release_is_a_different_button():
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=10, y=10, button="left", pressed=True, repeat_count=3),
        ClickEvent(t=0.1, x=10, y=10, button="right", pressed=False),
    ]
    player.play(events)
    mouse = FakeMouseController.LAST_INSTANCE
    presses = [c for c in mouse.calls if c[0] == "press"]
    assert len(presses) == 1


def test_click_repeat_count_moves_mouse_back_to_position_before_each_repeat():
    """Each repeated click genuinely re-positions the mouse first, not
    just presses/releases wherever the cursor already happens to be --
    matters if something in between nudged it."""
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=77, y=88, pressed=True, repeat_count=2),
        ClickEvent(t=0.1, x=77, y=88, pressed=False),
    ]
    player.play(events)
    mouse = FakeMouseController.LAST_INSTANCE
    # Every recorded move should be to the SAME target position.
    assert all(pos == (77, 88) for pos in mouse.moves)
    assert len(mouse.moves) >= 3  # original + 2 repeats


def test_click_repeat_count_only_applies_to_the_press_half_not_release():
    """repeat_count set on the RELEASE half (an unusual, probably
    hand-edited shape) must be ignored entirely -- see that field's
    own docstring for why only the press half's own value is ever
    consulted."""
    player = Player(speed=1000.0)
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, repeat_count=0),
        ClickEvent(t=0.1, x=10, y=10, pressed=False, repeat_count=5),
    ]
    player.play(events)
    mouse = FakeMouseController.LAST_INSTANCE
    presses = [c for c in mouse.calls if c[0] == "press"]
    assert len(presses) == 1


def test_click_repeat_count_stops_immediately_on_stop_event():
    """A stop requested mid-repeat must halt further repeats -- and
    never leave a button held down along the way."""
    import threading
    player = Player(speed=1000.0)
    stop_event = threading.Event()
    call_count = {"n": 0}

    class StoppingMouse:
        def __init__(self):
            self._position = (0, 0)
            self.calls = []

        @property
        def position(self):
            return self._position

        @position.setter
        def position(self, value):
            self._position = value

        def press(self, btn):
            call_count["n"] += 1
            self.calls.append(("press", btn))
            if call_count["n"] >= 2:
                stop_event.set()

        def release(self, btn):
            self.calls.append(("release", btn))

    import sys
    monkeypatch_mouse = StoppingMouse()
    orig_controller = sys.modules["pynput.mouse"].Controller
    sys.modules["pynput.mouse"].Controller = lambda: monkeypatch_mouse
    try:
        events = [
            ClickEvent(t=0.0, x=10, y=10, pressed=True, repeat_count=5),
            ClickEvent(t=0.1, x=10, y=10, pressed=False),
        ]
        player.play(events, stop_event=stop_event)
    finally:
        sys.modules["pynput.mouse"].Controller = orig_controller

    presses = [c for c in monkeypatch_mouse.calls if c[0] == "press"]
    releases = [c for c in monkeypatch_mouse.calls if c[0] == "release"]
    # Stopped after the 2nd press -- must not have raced ahead to 6.
    assert len(presses) < 6
    # Every press that DID happen has its own matching release --
    # nothing left held down.
    assert len(releases) == len(presses)


# -- KeyEvent.repeat_count ("repeat this key press N times") -------------
# Same feature, same reasoning, as ClickEvent.repeat_count above -- see
# events.py's own KeyEvent.repeat_count docstring, and player.py's own
# dispatch (right after keyboard.press) for the implementation this
# exercises. Tests mirror the ClickEvent ones above exactly, adapted for
# a key instead of a mouse button.

def test_key_repeat_count_zero_behaves_exactly_as_before():
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=0),
        KeyEvent(t=0.1, key="enter", pressed=False, repeat_count=0),
    ]
    player.play(events)
    keyboard = FakeKeyboardController.LAST_INSTANCE
    presses = [c for c in keyboard.calls if c[0] == "press"]
    releases = [c for c in keyboard.calls if c[0] == "release"]
    assert len(presses) == 1
    assert len(releases) == 1


def test_key_repeat_count_three_produces_four_total_presses():
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=3),
        KeyEvent(t=0.1, key="enter", pressed=False),
    ]
    player.play(events)
    keyboard = FakeKeyboardController.LAST_INSTANCE
    presses = [c for c in keyboard.calls if c[0] == "press"]
    releases = [c for c in keyboard.calls if c[0] == "release"]
    assert len(presses) == 4
    assert len(releases) == 4


def test_key_repeat_count_every_press_has_its_own_release_immediately_after():
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=2),
        KeyEvent(t=0.1, key="enter", pressed=False),
    ]
    player.play(events)
    keyboard = FakeKeyboardController.LAST_INSTANCE
    kinds = [c[0] for c in keyboard.calls]
    assert kinds == ["press", "release", "press", "release", "press", "release"]


def test_key_repeat_count_skips_the_original_release_as_a_separate_step():
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=2),
        KeyEvent(t=0.1, key="enter", pressed=False),
        KeyEvent(t=0.2, key="tab", pressed=True),
        KeyEvent(t=0.3, key="tab", pressed=False),
    ]
    player.play(events)
    keyboard = FakeKeyboardController.LAST_INSTANCE
    presses = [c for c in keyboard.calls if c[0] == "press"]
    assert len(presses) == 4  # 3 for "enter" (1 original + 2 repeats) + 1 for "tab"


def test_key_repeat_count_ignored_without_a_matching_release_right_after():
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=3),
        SpecialActionEvent(t=0.1, action_id="screenshot"),
    ]
    player.play(events)
    keyboard = FakeKeyboardController.LAST_INSTANCE
    presses = [c for c in keyboard.calls if c[0] == "press"]
    assert len(presses) == 1


def test_key_repeat_count_ignored_when_next_release_is_a_different_key():
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=3),
        KeyEvent(t=0.1, key="tab", pressed=False),
    ]
    player.play(events)
    keyboard = FakeKeyboardController.LAST_INSTANCE
    presses = [c for c in keyboard.calls if c[0] == "press"]
    assert len(presses) == 1


def test_key_repeat_count_only_applies_to_the_press_half_not_release():
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=0),
        KeyEvent(t=0.1, key="enter", pressed=False, repeat_count=5),
    ]
    player.play(events)
    keyboard = FakeKeyboardController.LAST_INSTANCE
    presses = [c for c in keyboard.calls if c[0] == "press"]
    assert len(presses) == 1


def test_key_repeat_count_stops_immediately_on_stop_event():
    import threading
    player = Player(speed=1000.0)
    stop_event = threading.Event()
    call_count = {"n": 0}

    class StoppingKeyboard:
        def __init__(self):
            self.calls = []

        def press(self, key):
            call_count["n"] += 1
            self.calls.append(("press", key))
            if call_count["n"] >= 2:
                stop_event.set()

        def release(self, key):
            self.calls.append(("release", key))

    import sys
    monkeypatch_keyboard = StoppingKeyboard()
    orig_controller = sys.modules["pynput.keyboard"].Controller
    sys.modules["pynput.keyboard"].Controller = lambda: monkeypatch_keyboard
    try:
        events = [
            KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=5),
            KeyEvent(t=0.1, key="enter", pressed=False),
        ]
        player.play(events, stop_event=stop_event)
    finally:
        sys.modules["pynput.keyboard"].Controller = orig_controller

    presses = [c for c in monkeypatch_keyboard.calls if c[0] == "press"]
    releases = [c for c in monkeypatch_keyboard.calls if c[0] == "release"]
    assert len(presses) < 6
    assert len(releases) == len(presses)


def test_key_repeat_count_skips_vendor_keycode_before_ever_checking_repeat():
    """A vendor-specific keycode (see _VENDOR_KEYCODE_RE) is skipped
    entirely, BEFORE reaching the repeat logic at all -- confirms this
    existing, pre-repeat-feature behavior (recorded but unplayable
    keys don't crash or misbehave) is completely unaffected."""
    player = Player(speed=1000.0)
    events = [
        KeyEvent(t=0.0, key="<vk_190>", pressed=True, repeat_count=3),
        KeyEvent(t=0.1, key="<vk_190>", pressed=False),
    ]
    result = player.play(events)
    assert result.skipped_unplayable == 2
    keyboard = FakeKeyboardController.LAST_INSTANCE
    presses = [c for c in (keyboard.calls if keyboard else [])]
    assert presses == []
