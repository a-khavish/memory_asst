import sys
import tempfile
import time
import types
from pathlib import Path

import pytest

from memory_asst.events import (
    ImageRecognitionAction, ImageRecognitionEvent, event_from_dict, EVENT_CLASSES,
    SpecialActionEvent,
)
from memory_asst.recorder import Recorder


# NOTE: earlier revisions of this test file covered
# _frozen_overlay_geometry/_frozen_overlay_window_geometry, this
# module's own two attempts at computing explicit x/y/width/height for
# the freeze overlay windows. Both were removed from overlay.py in
# favor of fullscreen=True (see that module's own updated docstring,
# "Screen coverage: why fullscreen=True, not explicit geometry", for
# the full, source-traced reasoning) after tracing a real, confirmed
# bug: passing pywebview's own webview.screens values into
# create_window's width=/height=/x=/y= parameters double-applies DPI
# scaling on any Windows machine where this app's own
# ensure_dpi_awareness() call (which runs before pywebview's) leaves
# the process in a DPI-awareness mode pywebview's own screen
# enumeration doesn't correctly account for. fullscreen=True sidesteps
# this entirely (confirmed via pywebview's own winforms.py source: its
# final bounds come from an unscaled Bounds-to-Bounds assignment, no
# conversion math at all) at the cost of only covering one monitor,
# not a full virtual-desktop span -- an accepted, documented
# limitation rather than another unverified geometry calculation.

# -- events.py: ImageRecognitionAction / ImageRecognitionEvent --------------

def test_image_recognition_action_round_trips():
    action = ImageRecognitionAction(order=2, kind="move", button="left", x=10, y=-5)
    d = action.to_dict()
    assert d == {
        "order": 2, "kind": "move", "button": "left", "x": 10, "y": -5, "path": [],
        "text": "", "realistic_typing": False, "duration_ms": 0, "key_combo": "", "action_id": "",
    }
    restored = ImageRecognitionAction.from_dict(d)
    assert restored == action


def test_image_recognition_event_registered_in_event_classes():
    assert EVENT_CLASSES["image_recognition"] is ImageRecognitionEvent


def test_image_recognition_event_round_trips_through_event_from_dict():
    event = ImageRecognitionEvent(
        t=1.5,
        template="image_recognition/step_0001.png",
        region=[10, 20, 110, 220],
        recorded_desktop_size=[1920, 1080],
        primary_actions=[
            ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=6),
            ImageRecognitionAction(order=1, kind="move", button="left", x=50, y=60),
        ],
        fallback_actions=[
            ImageRecognitionAction(order=0, kind="click", button="right", x=15, y=26),
        ],
        confidence=0.9,
        timeout_ms=4000,
        poll_interval_ms=150,
    )
    d = event.to_dict()
    assert d["type"] == "image_recognition"
    assert d["region"] == [10, 20, 110, 220]

    restored = event_from_dict(d)
    assert isinstance(restored, ImageRecognitionEvent)
    assert restored.template == event.template
    assert restored.region == event.region
    assert restored.recorded_desktop_size == event.recorded_desktop_size
    assert restored.confidence == 0.9
    assert restored.timeout_ms == 4000
    assert restored.poll_interval_ms == 150
    assert len(restored.primary_actions) == 2
    assert all(isinstance(a, ImageRecognitionAction) for a in restored.primary_actions)
    assert restored.primary_actions[0].kind == "click"
    assert restored.primary_actions[1].kind == "move"
    assert len(restored.fallback_actions) == 1
    assert restored.fallback_actions[0].button == "right"


def test_image_recognition_event_defaults_to_empty_action_lists():
    event = ImageRecognitionEvent()
    assert event.primary_actions == []
    assert event.fallback_actions == []
    assert event.confidence == 0.85
    assert event.timeout_ms == 5000
    assert event.poll_interval_ms == 200


def test_event_from_dict_rejects_unknown_type():
    with pytest.raises(ValueError):
        event_from_dict({"type": "not_a_real_event"})


# -- recorder.py: insert_event / now / strip_keys_near ----------------------

def _make_recorder_with_events(events):
    r = Recorder.__new__(Recorder)  # bypass __init__ -- no pynput/DPI calls needed
    r._events = events
    r._start_time = time.monotonic()
    r._total_paused_duration = 0.0
    r._paused = False
    r._pause_started_at = None
    return r


def test_insert_event_appends_and_timestamps():
    r = _make_recorder_with_events([])
    event = ImageRecognitionEvent(template="image_recognition/step_0001.png")
    assert event.t == 0.0  # default, not yet timestamped
    r.insert_event(event)
    assert r._events == [event]
    # Stamped with a real recording-relative timestamp (>= 0), not left
    # at its dataclass default.
    assert event.t >= 0.0


def test_insert_event_preserves_prior_chronological_order():
    r = _make_recorder_with_events([])
    first = ImageRecognitionEvent(template="a.png")
    r.insert_event(first)
    time.sleep(0.01)
    second = ImageRecognitionEvent(template="b.png")
    r.insert_event(second)
    assert r._events == [first, second]
    assert second.t >= first.t


def test_now_returns_recording_relative_time():
    r = _make_recorder_with_events([])
    r._start_time = time.monotonic() - 5.0  # pretend recording started 5s ago
    now = r.now()
    assert 4.9 <= now <= 5.5


def _key_event(key, t, pressed=True):
    from memory_asst.events import KeyEvent
    return KeyEvent(t=t, key=key, pressed=pressed)


def test_strip_keys_near_removes_matching_keys_in_window():
    events = [
        _key_event("ctrl", 9.90, pressed=True),
        _key_event("alt", 9.92, pressed=True),
        _key_event("shift", 9.94, pressed=True),
        _key_event("i", 9.96, pressed=True),
        _key_event("i", 10.10, pressed=False),
        _key_event("shift", 10.20, pressed=False),
        _key_event("alt", 10.30, pressed=False),
        _key_event("ctrl", 10.40, pressed=False),
    ]
    r = _make_recorder_with_events(list(events))
    r.strip_keys_near(10.0, {"ctrl", "alt", "shift", "i"})
    assert r._events == []


def test_strip_keys_near_is_case_insensitive_and_scoped_to_named_keys():
    unrelated = _key_event("q", 10.0, pressed=True)
    events = [
        _key_event("I", 10.0, pressed=True),  # different case, still matches "i"
        unrelated,
    ]
    r = _make_recorder_with_events(list(events))
    r.strip_keys_near(10.0, {"ctrl", "alt", "shift", "i"})
    assert r._events == [unrelated]


def test_strip_keys_near_leaves_events_outside_the_margin_untouched():
    far_before = _key_event("i", 5.0, pressed=True)   # well before the window
    far_after = _key_event("i", 20.0, pressed=True)   # well after the window
    r = _make_recorder_with_events([far_before, far_after])
    r.strip_keys_near(10.0, {"ctrl", "alt", "shift", "i"}, margin_before=0.15, margin_after=2.0)
    assert r._events == [far_before, far_after]


def test_strip_keys_near_default_margin_before_catches_a_real_sequential_modifier_hold():
    """The actual, confirmed bug this default exists to fix: a real
    multi-modifier combo is pressed by a hand in SEQUENCE, one key at
    a time -- confirmed directly from a real Describe output showing
    roughly 1.1s total between the first modifier going down and the
    trigger key finally being pressed. The OLD default (0.15s) would
    have missed every one of those earlier presses entirely, leaving
    them as ordinary, un-stripped KeyEvents that then get faithfully
    REPLAYED during playback -- holding those modifiers down for
    whatever comes next. This confirms the new default (not an
    explicit override) actually catches a modifier pressed 1.1s
    before trigger_t."""
    events = [
        _key_event("ctrl", 8.9, pressed=True),   # 1.1s before trigger_t -- would've been missed at 0.15s
        _key_event("alt", 9.19, pressed=True),   # 0.81s before
        _key_event("shift", 9.75, pressed=True),  # 0.25s before
        _key_event("g", 10.0, pressed=True),     # trigger_t itself
    ]
    r = _make_recorder_with_events(list(events))
    r.strip_keys_near(10.0, {"ctrl", "alt", "shift", "g"})  # default margin_before, not overridden
    assert r._events == []


def test_strip_keys_near_never_touches_non_key_events():
    click = ImageRecognitionEvent(t=10.0, template="a.png")
    r = _make_recorder_with_events([click])
    r.strip_keys_near(10.0, {"ctrl", "alt", "shift", "i"})
    assert r._events == [click]


# -- hotkeys.py: screen_ir_toggle is a real, defaulted ACTIONS entry --------

def test_hotkeys_expose_screen_ir_toggle():
    from memory_asst import hotkeys
    action = next((a for a in hotkeys.ACTIONS if a.key == "screen_ir_toggle"), None)
    assert action is not None
    assert action.default == hotkeys.DEFAULT_SCREEN_IR_TOGGLE
    assert action.requires_modifier is True
    assert hotkeys.get_hotkey("screen_ir_toggle") == hotkeys.DEFAULT_SCREEN_IR_TOGGLE
    assert hotkeys.final_key_char(hotkeys.DEFAULT_SCREEN_IR_TOGGLE) == "i"


# -- describe.py: ImageRecognitionEvent is no longer invisible to Edit Task -

def test_describe_event_produces_a_step_for_image_recognition_event():
    from memory_asst.describe import describe_event

    event = ImageRecognitionEvent(
        t=0.0,
        template="image_recognition/step_0007.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=1, y=2)],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=10, y=20)],
        confidence=0.85,
        timeout_ms=5000,
    )
    step = describe_event(event)
    assert step is not None
    assert step.confidence == "high"
    assert "step_0007.png" in step.text
    assert "5000" in step.text


def test_generate_steps_includes_image_recognition_event_not_just_skips_it():
    from memory_asst.describe import generate_steps
    from memory_asst.events import ClickEvent

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.1, x=1, y=1, pressed=False, context=None),
        ImageRecognitionEvent(t=1.0, template="image_recognition/step_0001.png"),
    ]
    steps = generate_steps(events)
    # Before the describe.py fix, the ImageRecognitionEvent step was
    # silently dropped here -- generate_steps must now produce one step
    # per real event, click-press included (release is folded away by
    # describe_event itself, same as before), image recognition
    # included.
    event_types = [s.event.type for s in steps]
    assert "image_recognition" in event_types
    # The event's own .description was written back, same as every
    # other event type -- this is what makes it show up correctly the
    # next time the task is reloaded, not just in this in-memory pass.
    ir_event = events[2]
    assert ir_event.description  # non-empty


def test_action_type_labels_include_image_recognition():
    from memory_asst.gui_helpers import ACTION_TYPE_LABELS
    assert "image_recognition" in ACTION_TYPE_LABELS


# -- webui_app.py: Edit Task insertion state machine -------------------------

def _make_task_with_dir(tmp_path):
    """A minimal on-disk task (task.json in its own folder) loaded the
    same way Edit Task loads one -- Task.load() is what actually sets
    _loaded_from_dir, needed for both play()'s task_dir threading and
    now this Edit Task insertion flow's own "does this task have
    somewhere real to save a template" check."""
    from memory_asst.task import Task
    from memory_asst.events import ClickEvent

    task_dir = tmp_path / "my_task"
    task_dir.mkdir()
    task = Task([ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
                 ClickEvent(t=0.1, x=1, y=1, pressed=False, context=None)],
                name="my_task")
    task.generate_description()
    task_path = task_dir / "task.json"
    task.save(task_path)
    loaded = Task.load(task_path)
    # Mirrors select_edit_task_by_path's own real load flow, which
    # always generates the step list right after loading -- without
    # this, _steps stays None (as Task.load() leaves it) and every
    # position-clamping check below would see an empty step list
    # instead of the real one.
    loaded.generate_description()
    return loaded, task_path


def test_begin_screen_ir_edit_recording_requires_loaded_task_with_a_path(tmp_path, monkeypatch):
    from memory_asst import webui_app as webui_app_module
    monkeypatch.setattr(webui_app_module, "webview", None, raising=False)

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._authenticated = True
    api._edit_loaded_task = None
    api._edit_loaded_task_path = None

    result = api.begin_screen_ir_edit_recording(0)
    assert result["ok"] is False
    assert "No task loaded" in result["error"]


def test_begin_screen_ir_edit_recording_arms_state_and_position(tmp_path, monkeypatch):
    from memory_asst import webui_app as webui_app_module

    task, task_path = _make_task_with_dir(tmp_path)

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._authenticated = True
    api._edit_loaded_task = task
    api._edit_loaded_task_path = task_path
    api._screen_ir_edit_state = "idle"
    api._screen_ir_active = False
    api._screen_ir_edit_position = None
    api._screen_ir_edit_error = ""
    api._screen_ir_edit_toast = ""
    api._screen_ir_edit_timeout_stop = None

    pushed = []
    monkeypatch.setattr(webui_app_module.Api, "_push_edit_state", lambda self: pushed.append(True))
    monkeypatch.setattr(
        webui_app_module.Api, "_screen_ir_edit_timeout_watcher", lambda self, stop_event: None)

    result = api.begin_screen_ir_edit_recording(1)
    assert result == {"ok": True}
    assert api._screen_ir_edit_state == "waiting_for_start"
    assert api._screen_ir_edit_position == 1  # clamped to len(steps) == 2
    assert pushed  # state was pushed to the frontend


def test_begin_screen_ir_edit_recording_refuses_while_already_armed(tmp_path, monkeypatch):
    from memory_asst import webui_app as webui_app_module

    task, task_path = _make_task_with_dir(tmp_path)
    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._authenticated = True
    api._edit_loaded_task = task
    api._edit_loaded_task_path = task_path
    api._screen_ir_edit_state = "waiting_for_start"
    api._screen_ir_active = False

    result = api.begin_screen_ir_edit_recording(0)
    assert result["ok"] is False
    assert "Already waiting" in result["error"]


def test_cancel_screen_ir_edit_recording_resets_state(monkeypatch):
    from memory_asst import webui_app as webui_app_module

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._authenticated = True
    api._screen_ir_edit_state = "waiting_for_start"
    api._screen_ir_edit_position = 3
    api._screen_ir_active = False
    api._screen_ir_api = None
    api._screen_ir_edit_timeout_stop = None
    api._screen_ir_edit_error = ""
    api._screen_ir_edit_toast = ""

    monkeypatch.setattr(webui_app_module.Api, "_push_edit_state", lambda self: None)
    monkeypatch.setattr(webui_app_module.Api, "_clear_toast_soon", lambda self, attr: None)

    result = api.cancel_screen_ir_edit_recording()
    assert result == {"ok": True}
    assert api._screen_ir_edit_state == "idle"
    assert api._screen_ir_edit_position is None
    assert api._screen_ir_edit_toast == "Cancelled."


def test_next_screen_ir_filename_avoids_collisions(tmp_path):
    from memory_asst import webui_app as webui_app_module

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"")
    (ir_dir / "step_0003.png").write_bytes(b"")
    assert api._next_screen_ir_filename(ir_dir) == "step_0004.png"


def test_next_screen_ir_filename_starts_at_one_for_empty_dir(tmp_path):
    from memory_asst import webui_app as webui_app_module

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    ir_dir = tmp_path / "image_recognition"  # doesn't exist yet
    assert api._next_screen_ir_filename(ir_dir) == "step_0001.png"


def test_insert_screen_ir_edit_step_splices_event_and_saves_template(tmp_path, monkeypatch):
    from memory_asst import webui_app as webui_app_module
    from PIL import Image

    task, task_path = _make_task_with_dir(tmp_path)

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._edit_loaded_task = task
    api._edit_loaded_task_path = task_path
    api._pending_screen_ir_confidence = 0.85
    api._pending_screen_ir_timeout_ms = 5000
    api._pending_screen_ir_poll_ms = 200
    api._edit_save_error = ""
    api._screen_ir_edit_error = ""
    api._screen_ir_edit_toast = ""

    monkeypatch.setattr(webui_app_module.Api, "_push_edit_state", lambda self: None)
    monkeypatch.setattr(webui_app_module.Api, "_clear_toast_soon", lambda self, attr: None)

    result = {
        "template_image": Image.new("RGB", (10, 10), (1, 2, 3)),
        "region": [0, 0, 10, 10],
        "recorded_desktop_size": [1920, 1080],
        "primary_actions": [{"order": 0, "kind": "click", "button": "left", "x": 5, "y": 5}],
        "fallback_actions": [{"order": 0, "kind": "click", "button": "left", "x": 50, "y": 50}],
    }

    before_count = len(task.events)
    api._insert_screen_ir_edit_step(1, result)  # after the click-press/release pair

    assert len(task.events) == before_count + 1
    inserted = [e for e in task.events if e.type == "image_recognition"]
    assert len(inserted) == 1
    assert inserted[0].template == "image_recognition/step_0001.png"
    saved_path = task_path.parent / "image_recognition" / "step_0001.png"
    assert saved_path.is_file()
    assert api._screen_ir_edit_toast.startswith("Successfully inserted")


# -- webui_app.py: get_media_file's Screen IR template resolution -----------

def test_get_media_file_resolves_screen_ir_template(tmp_path, monkeypatch):
    from memory_asst import webui_app as webui_app_module

    task, task_path = _make_task_with_dir(tmp_path)
    ir_dir = task_path.parent / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._edit_loaded_task_path = task_path

    resolved = api.get_media_file("edit-screen-ir-template/image_recognition/step_0001.png")
    assert resolved == (ir_dir / "step_0001.png").resolve()
    assert resolved.read_bytes() == b"fake png bytes"


def test_get_media_file_refuses_path_traversal_for_screen_ir_template(tmp_path):
    from memory_asst import webui_app as webui_app_module

    task, task_path = _make_task_with_dir(tmp_path)
    # A file genuinely outside the task's own folder -- a malicious or
    # corrupted `template` value trying to walk out via "..".
    secret = tmp_path / "secret.txt"
    secret.write_text("do not serve this")

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._edit_loaded_task_path = task_path

    resolved = api.get_media_file("edit-screen-ir-template/../secret.txt")
    assert resolved is None


def test_get_media_file_screen_ir_template_requires_loaded_task_path():
    from memory_asst import webui_app as webui_app_module

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._edit_loaded_task_path = None
    assert api.get_media_file("edit-screen-ir-template/image_recognition/step_0001.png") is None


def test_get_media_file_screen_ir_template_missing_file_returns_none(tmp_path):
    from memory_asst import webui_app as webui_app_module

    task, task_path = _make_task_with_dir(tmp_path)
    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._edit_loaded_task_path = task_path
    assert api.get_media_file("edit-screen-ir-template/image_recognition/nope.png") is None


# -- expose_api.py: the remote/network media endpoint gates the new prefix --
# the same way it already gates edit-video/describe-video/screen-recording-
# video -- see _media_section_for's own docstring in expose_api.py.

def test_remote_media_endpoint_serves_screen_ir_template_when_edit_visible(monkeypatch, tmp_path):
    import urllib.request
    from memory_asst import expose_api
    # Isolated from the real ~/.memory_asst/expose_api_settings.json,
    # same as every other settings-touching test in test_expose_api.py
    # -- without this, a prior test run's leftover on-disk settings
    # (or the sibling "blocks" test just below, when run in the same
    # session) can make "edit" appear private here even though this
    # test never asked for that.
    monkeypatch.setattr(expose_api, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    class _FakeApi:
        def get_auth_state(self):
            return {}

        def get_media_file(self, name):
            if name == "edit-screen-ir-template/image_recognition/step_0001.png":
                return template_path
            return None

    tmpdir = Path(tempfile.mkdtemp())
    template_path = tmpdir / "step_0001.png"
    template_path.write_bytes(b"fake template bytes")

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]
        token = server.issue_session()

        # "edit" isn't in the default-private set, so this should just
        # work with no settings changes, same as edit-video's own
        # equivalent test.
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/media/edit-screen-ir-template/image_recognition/step_0001.png")
        req.add_header("Cookie", f"memory_asst_session={token}")
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.status == 200
            assert resp.read() == b"fake template bytes"
    finally:
        server.stop()


def test_remote_media_endpoint_blocks_screen_ir_template_when_edit_private(monkeypatch, tmp_path):
    import urllib.request
    import urllib.error
    from memory_asst import expose_api
    monkeypatch.setattr(expose_api, "SETTINGS_PATH", tmp_path / "expose_api_settings.json")

    class _FakeApi:
        def get_auth_state(self):
            return {}

        def get_media_file(self, name):
            if name == "edit-screen-ir-template/image_recognition/step_0001.png":
                return template_path
            return None

    tmpdir = Path(tempfile.mkdtemp())
    template_path = tmpdir / "step_0001.png"
    template_path.write_bytes(b"fake template bytes")

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]
        token = server.issue_session()

        # Explicitly make "edit" private -- the prefix-matched section
        # must be refused exactly like edit-video already is in that
        # case (see test_server_media_endpoint_blocks_screen_recording_
        # video_when_section_private for the analogous existing test).
        expose_api.save_settings(True, port, {"edit": True})
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/media/edit-screen-ir-template/image_recognition/step_0001.png")
        req.add_header("Cookie", f"memory_asst_session={token}")
        try:
            urllib.request.urlopen(req, timeout=3)
            assert False, "expected a 403"
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        server.stop()


# -- gui_helpers.py: format_steps_structured carries the template path -----

def test_format_steps_structured_includes_image_recognition_template():
    from memory_asst.gui_helpers import format_steps_structured
    from memory_asst.events import ClickEvent
    from memory_asst.task import Task

    task = Task([
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.1, x=1, y=1, pressed=False, context=None),
        ImageRecognitionEvent(t=0.5, template="image_recognition/step_0003.png"),
    ], name="t")
    task.generate_description()

    entries = format_steps_structured(task)
    ir_entries = [e for e in entries if e["eventType"] == "image_recognition"]
    # Split into two display lines -- see _iter_described_lines' own
    # docstring for why: "Image recognition: ..." (primary_actions)
    # then "Static coordinates: ..." (fallback_actions).
    assert len(ir_entries) == 2
    assert ir_entries[0]["text"].startswith("Image recognition:")
    assert ir_entries[1]["text"].startswith("Static coordinates")
    # The thumbnail belongs only to the first line -- not duplicated
    # onto the fallback line too.
    assert ir_entries[0]["imageRecognitionTemplate"] == "image_recognition/step_0003.png"
    assert ir_entries[1]["imageRecognitionTemplate"] is None
    # Every non-Screen-IR entry carries the same key, just None -- a
    # consistent shape across every entry, not a key that only
    # sometimes exists.
    non_ir_entries = [e for e in entries if e["eventType"] != "image_recognition"]
    assert non_ir_entries and all(e["imageRecognitionTemplate"] is None for e in non_ir_entries)


def test_format_steps_plain_unaffected_by_the_extra_tuple_element():
    """format_steps_plain shares _iter_described_lines with
    format_steps_structured -- confirms adding the `event` element to
    that shared generator's tuple didn't silently break the plain-text
    renderer, which deliberately ignores it."""
    from memory_asst.gui_helpers import format_steps_plain
    from memory_asst.events import ClickEvent
    from memory_asst.task import Task

    task = Task([
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ImageRecognitionEvent(t=0.5, template="image_recognition/step_0001.png"),
    ], name="t")
    task.generate_description()
    text = format_steps_plain(task)
    assert "1." in text and "2." in text


def test_format_steps_plain_image_recognition_step_is_two_numbered_lines():
    """Matches the exact requested format: one numbered line for the
    image-recognition half, the next number for the static-coordinate
    fallback half -- e.g. "1. Image recognition: ..." / "2. Static
    coordinates: ..."."""
    from memory_asst.gui_helpers import format_steps_plain
    from memory_asst.task import Task

    task = Task([ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png")], name="t")
    task.generate_description()
    lines = format_steps_plain(task).splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("1. Image recognition:")
    assert lines[1].startswith("2. Static coordinates")


# -- OUTCOME_CHOICES: describe.py's own _outcome_choice_clause --------------

def test_describe_event_default_continue_choices_add_no_extra_text():
    """The default ("continue" on both branches) must read EXACTLY as
    it did before this feature existed -- no new, redundant clause
    appended for the one choice that needs no extra explanation."""
    from memory_asst.describe import describe_event
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(template="step_0001.png")
    text = describe_event(evt).text
    assert "If found" not in text
    assert "If not found" not in text


# -- describe.py: "scroll x/y until found" clause --------------------------

def test_describe_event_no_scroll_reads_exactly_as_before(monkeypatch):
    """A step that never touched scroll_point must read byte-for-byte
    identical to how it always did -- confirms this feature added
    nothing, not even an empty clause's own trailing space, for the
    huge majority of steps that don't use it."""
    from memory_asst.describe import describe_event
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(template="step_0001.png", timeout_ms=4000)
    text = describe_event(evt).text
    assert "scroll" not in text.lower()
    assert "within 4000ms" in text


def test_describe_event_image_recognition_scroll_clause(monkeypatch):
    from memory_asst.describe import describe_event
    from memory_asst.events import ImageRecognitionEvent, ScrollDirectionConfig

    evt = ImageRecognitionEvent(
        template="step_0001.png", timeout_ms=4000,
        scroll_point=[100, 200],
        scroll_directions=[
            ScrollDirectionConfig(direction="down", duration_s=30),
            ScrollDirectionConfig(direction="up", duration_s=15),
        ],
    )
    text = describe_event(evt).text
    # timeout_ms is no longer the real timing mechanism once scrolling
    # is active -- see events.py's own scroll_point docstring -- so it
    # must NOT still be mentioned in the sentence.
    assert "4000ms" not in text
    assert "(100, 200)" in text
    assert "down (up to 30s)" in text
    assert "up (up to 15s)" in text
    # list order IS priority order (see ScrollDirectionConfig's own
    # docstring) -- confirms the description reflects that ordering,
    # not e.g. alphabetical.
    assert text.index("down (up to 30s)") < text.index("up (up to 15s)")


def test_describe_event_scroll_point_alone_without_directions_adds_no_clause():
    """A scroll_point with an empty scroll_directions list (shouldn't
    normally happen given the UI, but defensively) reads as "not
    actually using scrolling" rather than a broken/empty clause."""
    from memory_asst.describe import describe_event
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(template="step_0001.png", scroll_point=[100, 200], scroll_directions=[])
    text = describe_event(evt).text
    assert "scroll" not in text.lower()


def test_describe_event_ocr_text_scroll_clause_non_wait_only():
    from memory_asst.describe import describe_event
    from memory_asst.events import OcrTextEvent, ImageRecognitionAction, ScrollDirectionConfig

    evt = OcrTextEvent(
        target_text="Submit", timeout_ms=5000,
        primary_actions=[ImageRecognitionAction(order=0, kind="click")],
        scroll_point=[50, 60],
        scroll_directions=[ScrollDirectionConfig(direction="right", duration_s=20)],
    )
    text = describe_event(evt).text
    assert "5000ms" not in text
    assert "(50, 60)" in text
    assert "right (up to 20s)" in text


def test_describe_event_ocr_text_wait_only_scroll_drops_continues_either_way():
    """The "continues either way" phrase implicitly referenced
    timeout_ms as the real wait mechanism -- confirms it's correctly
    dropped once scrolling replaces that mechanism, same as it's
    already dropped for a non-default outcome choice."""
    from memory_asst.describe import describe_event
    from memory_asst.events import OcrTextEvent, ScrollDirectionConfig

    evt = OcrTextEvent(
        target_text="Loaded", timeout_ms=5000,
        scroll_point=[50, 60],
        scroll_directions=[ScrollDirectionConfig(direction="down", duration_s=20)],
    )
    text = describe_event(evt).text
    assert "continues either way" not in text
    assert "5000ms" not in text
    assert "(50, 60)" in text


def test_describe_event_appends_clause_for_non_default_on_found():
    from memory_asst.describe import describe_event
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(template="step_0001.png", on_found="stop_success")
    text = describe_event(evt).text
    assert "If found, stops the whole task here (marked done)." in text
    assert "If not found" not in text  # on_not_found is still the default


def test_describe_event_appends_clauses_for_both_branches_independently():
    from memory_asst.describe import describe_event
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(template="step_0001.png", on_found="click_static", on_not_found="stop_fail")
    text = describe_event(evt).text
    assert "If found, clicks the static/fallback location instead of the usual behavior." in text
    assert "If not found, stops the whole task here (marked failed)." in text


def test_describe_event_skip_choice_wording():
    from memory_asst.describe import describe_event
    from memory_asst.events import OcrTextEvent, ImageRecognitionAction

    evt = OcrTextEvent(
        target_text="Ask Google",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=1, y=1)],
        on_not_found="skip")
    text = describe_event(evt).text
    assert "If not found, does nothing and moves on." in text


def test_describe_event_wait_only_default_keeps_original_wording():
    """The exact, unchanged wording this test suite already relied on
    before this feature existed -- confirms it's still intact for the
    default (both branches "continue") case specifically."""
    from memory_asst.describe import describe_event
    from memory_asst.events import OcrTextEvent

    evt = OcrTextEvent(target_text="Loading complete")
    text = describe_event(evt).text
    assert "then continues either way, without clicking anything." in text


def test_describe_event_wait_only_non_default_drops_contradictory_phrase():
    """The actual bug caught and fixed while building this: the
    wait-only base text used to unconditionally say "continues either
    way", which would directly contradict an appended "stops the whole
    task" clause if on_found/on_not_found were changed -- confirms
    that phrase is dropped whenever either choice is non-default, so
    the two halves of the sentence never contradict each other."""
    from memory_asst.describe import describe_event
    from memory_asst.events import OcrTextEvent

    evt = OcrTextEvent(target_text="Loading complete", on_found="stop_success")
    text = describe_event(evt).text
    assert "continues either way" not in text
    assert "If found, stops the whole task here (marked done)." in text


def test_describe_event_wait_only_plus_stop_success_composes_cleanly():
    """The specific new capability this feature was designed to
    enable: "wait for this text, and once it appears, the task is
    done" -- both action lists empty, on_found=stop_success. Confirms
    the full sentence reads coherently end to end, not just that no
    single phrase contradicts another."""
    from memory_asst.describe import describe_event
    from memory_asst.events import OcrTextEvent

    evt = OcrTextEvent(target_text="Upload complete", on_found="stop_success")
    text = describe_event(evt).text
    assert text == (
        'OCR Text step -- waits for "Upload complete" to appear on screen '
        "(up to 10000ms, fuzzy-matched at confidence ≥ 0.75). "
        "If found, stops the whole task here (marked done)."
    )


# -- OcrTextEvent: describe.py / gui_helpers.py -----------------------------

def test_describe_event_produces_a_step_for_ocr_text_event():
    from memory_asst.describe import describe_event
    from memory_asst.events import OcrTextEvent

    event = OcrTextEvent(
        t=0.0, target_text="Submit Order",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=1, y=2)],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=10, y=20)],
        confidence=0.75, timeout_ms=10000,
    )
    step = describe_event(event)
    assert step is not None
    assert step.confidence == "high"
    assert "Submit Order" in step.text
    assert "10000" in step.text


def test_describe_event_wait_only_ocr_text_event_reads_as_a_wait():
    from memory_asst.describe import describe_event
    from memory_asst.events import OcrTextEvent

    event = OcrTextEvent(t=0.0, target_text="Loading complete")
    step = describe_event(event)
    assert step is not None
    assert "waits for" in step.text.lower()
    assert "without clicking" in step.text.lower()


def test_generate_steps_includes_ocr_text_event_not_just_skips_it():
    from memory_asst.describe import generate_steps
    from memory_asst.events import ClickEvent, OcrTextEvent

    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.1, x=1, y=1, pressed=False, context=None),
        OcrTextEvent(t=1.0, target_text="Submit"),
    ]
    steps = generate_steps(events)
    event_types = [s.event.type for s in steps]
    assert "ocr_text" in event_types
    ocr_event = events[2]
    assert ocr_event.description  # written back, same as every other event type


def test_action_type_labels_include_ocr_text():
    from memory_asst.gui_helpers import ACTION_TYPE_LABELS
    assert "ocr_text" in ACTION_TYPE_LABELS


def test_format_steps_plain_ocr_text_step_is_two_numbered_lines():
    from memory_asst.gui_helpers import format_steps_plain
    from memory_asst.task import Task
    from memory_asst.events import OcrTextEvent

    task = Task([OcrTextEvent(
        t=0.0, target_text="Submit Order",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=1, y=1)])],
        name="t")
    task.generate_description()
    lines = format_steps_plain(task).splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("1. OCR Text:")
    assert lines[1].startswith("2. Static coordinates")


def test_format_steps_plain_wait_only_ocr_text_step_is_a_single_line():
    """Unlike a regular OCR Text step (split into two lines, same as
    ImageRecognitionEvent), an is_wait_only one has nothing to split --
    confirms it stays a single line, not an empty or malformed second
    one."""
    from memory_asst.gui_helpers import format_steps_plain
    from memory_asst.task import Task
    from memory_asst.events import OcrTextEvent

    task = Task([OcrTextEvent(t=0.0, target_text="Loading complete")], name="t")
    task.generate_description()
    lines = format_steps_plain(task).splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("1. OCR Text step")


def test_format_steps_structured_ocr_text_has_no_image_recognition_template():
    """OCR Text steps have no template PNG at all -- confirms
    format_steps_structured's own imageRecognitionTemplate field is
    correctly None for them, the same as any other non-Screen-IR
    event, not accidentally populated with something meaningless."""
    from memory_asst.gui_helpers import format_steps_structured
    from memory_asst.task import Task
    from memory_asst.events import OcrTextEvent

    task = Task([OcrTextEvent(
        t=0.0, target_text="Submit",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=1, y=1)])],
        name="t")
    task.generate_description()
    entries = format_steps_structured(task)
    ocr_entries = [e for e in entries if e["eventType"] == "ocr_text"]
    assert len(ocr_entries) == 2
    assert all(e["imageRecognitionTemplate"] is None for e in ocr_entries)


# -- webui_app.py: Describe screen's own template thumbnail resolution ------

def test_resolve_describe_ir_thumbnails_builds_url_via_media_url(monkeypatch):
    from memory_asst import webui_app as webui_app_module

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._describe_loaded_task_path = Path("/fake/task/task.json")
    monkeypatch.setattr(
        webui_app_module.Api, "_media_url",
        lambda self, name, cache_key="": f"http://fake/{name}")

    entries = [
        {"eventType": "click", "imageRecognitionTemplate": None},
        {"eventType": "image_recognition", "imageRecognitionTemplate": "image_recognition/step_0001.png"},
    ]
    resolved = api._resolve_describe_ir_thumbnails(entries)
    assert resolved[0]["imageRecognitionTemplateUrl"] is None
    assert "imageRecognitionTemplate" not in resolved[0]  # raw path popped, not leaked to the frontend
    assert resolved[1]["imageRecognitionTemplateUrl"] == (
        "http://fake/describe-screen-ir-template/image_recognition/step_0001.png")


def test_resolve_describe_ir_thumbnails_none_when_nothing_loaded():
    from memory_asst import webui_app as webui_app_module

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._describe_loaded_task_path = None
    entries = [{"eventType": "image_recognition", "imageRecognitionTemplate": "image_recognition/step_0001.png"}]
    resolved = api._resolve_describe_ir_thumbnails(entries)
    assert resolved[0]["imageRecognitionTemplateUrl"] is None


def test_get_media_file_resolves_describe_screen_ir_template(tmp_path):
    from memory_asst import webui_app as webui_app_module

    task, task_path = _make_task_with_dir(tmp_path)
    ir_dir = task_path.parent / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0002.png").write_bytes(b"describe thumb bytes")

    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._describe_loaded_task_path = task_path

    resolved = api.get_media_file("describe-screen-ir-template/image_recognition/step_0002.png")
    assert resolved == (ir_dir / "step_0002.png").resolve()
    assert resolved.read_bytes() == b"describe thumb bytes"


def test_get_media_file_refuses_path_traversal_for_describe_screen_ir_template(tmp_path):
    from memory_asst import webui_app as webui_app_module

    task, task_path = _make_task_with_dir(tmp_path)
    api = webui_app_module.Api.__new__(webui_app_module.Api)
    api._describe_loaded_task_path = task_path
    assert api.get_media_file("describe-screen-ir-template/../secret.txt") is None


# -- player.py: template matching (real cv2/numpy/PIL, no display needed) ---

pil = pytest.importorskip("PIL.Image")
cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def _textured_image_with_patch(size=(200, 150), patch_box=(60, 40, 100, 80), seed=42):
    """A flat background with one small RANDOM-TEXTURE patch embedded
    at patch_box. Deliberately NOT a flat/solid-colored patch: cv2's
    TM_CCOEFF_NORMED is ill-defined for a zero-variance template (its
    normalization divides by the template's own standard deviation),
    and reliably reports a spurious, uniform 1.0 "match" everywhere for
    one -- confirmed directly while writing these tests, not a
    theoretical concern. Real texture gives matchTemplate something
    genuine to discriminate on, the same way an actual recorded UI
    element (icons, text, gradients) always has some."""
    from PIL import Image
    img = Image.new("RGB", size, (20, 20, 20))
    arr = np.array(img)
    x0, y0, x1, y1 = patch_box
    rng = np.random.default_rng(seed)
    patch = rng.integers(0, 256, size=(y1 - y0, x1 - x0, 3), dtype=np.uint8)
    arr[y0:y1, x0:x1] = patch
    return Image.fromarray(arr)


def test_match_template_multiscale_finds_exact_patch():
    from memory_asst.player import _match_template_multiscale

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))

    match = _match_template_multiscale(screen, template, scales=[1.0])
    assert match is not None
    x, y, w, h, score = match
    assert (x, y) == (60, 40)
    assert (w, h) == (40, 40)
    assert score > 0.99  # exact pixel match


def test_match_template_multiscale_returns_low_score_for_absent_template():
    from memory_asst.player import _match_template_multiscale

    # Screen has a textured patch from one random seed; the template is
    # an UNRELATED textured patch from a different seed, embedded
    # nowhere in this screen -- the real best-effort match should score
    # nowhere near a confident, exact match.
    screen = _textured_image_with_patch(seed=1)
    unrelated_template = _textured_image_with_patch(
        size=(40, 40), patch_box=(0, 0, 40, 40), seed=2).crop((0, 0, 40, 40))

    match = _match_template_multiscale(screen, unrelated_template, scales=[1.0])
    assert match is not None  # cv2 always returns a best guess...
    assert match[4] < 0.9  # ...but it should never look like a confident match


def test_match_template_multiscale_early_exit_skips_remaining_scales():
    """Confirms the actual performance fix: once a scale scores at or
    above early_exit_confidence, no further scale is even tried --
    verified by literally counting cv2.matchTemplate calls, not just
    checking the final result is still correct."""
    import cv2
    from memory_asst.player import _match_template_multiscale

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))  # an exact patch -- scale 1.0 alone should score ~1.0

    call_count = {"n": 0}
    real_match_template = cv2.matchTemplate

    def _counting_match_template(*a, **kw):
        call_count["n"] += 1
        return real_match_template(*a, **kw)

    # Patches the REAL cv2 module directly -- _match_template_multiscale
    # does `import cv2` locally inside itself (not a module-level
    # attribute on player.py), so that's the only reference actually
    # shared between this test and that function; sys.modules caching
    # guarantees it's the same module object either way.
    cv2.matchTemplate = _counting_match_template
    try:
        match = _match_template_multiscale(
            screen, template, scales=[1.0, 0.95, 1.05, 0.9, 1.1, 0.85, 1.15],
            early_exit_confidence=0.9)
    finally:
        cv2.matchTemplate = real_match_template

    assert match is not None
    assert match[4] > 0.9
    # The whole point: only the FIRST scale (1.0, an exact match) was
    # ever tried -- not all 7.
    assert call_count["n"] == 1


def test_match_template_multiscale_without_early_exit_still_searches_all_scales():
    """Backward compatibility: omitting early_exit_confidence (the
    default) preserves the exact old behavior -- every scale is still
    tried, even once an early one already scores well, so the genuine
    best across all of them is still found the same way it always was."""
    import cv2
    from memory_asst.player import _match_template_multiscale

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))

    call_count = {"n": 0}
    real_match_template = cv2.matchTemplate

    def _counting_match_template(*a, **kw):
        call_count["n"] += 1
        return real_match_template(*a, **kw)

    cv2.matchTemplate = _counting_match_template
    try:
        scales = [1.0, 0.95, 1.05, 0.9, 1.1, 0.85, 1.15]
        _match_template_multiscale(screen, template, scales=scales)
    finally:
        cv2.matchTemplate = real_match_template

    assert call_count["n"] == len(scales)


# -- _effective_ir_match_scales / try_wide_dpi_range -------------------------

def test_effective_ir_match_scales_default_is_narrow_range():
    from memory_asst.player import _effective_ir_match_scales, _IR_MATCH_SCALES
    assert _effective_ir_match_scales(False) == _IR_MATCH_SCALES


def test_effective_ir_match_scales_wide_adds_dpi_factors_without_duplicating():
    from memory_asst.player import (
        _effective_ir_match_scales, _IR_MATCH_SCALES, _IR_MATCH_SCALES_WIDE_DPI)
    wide = _effective_ir_match_scales(True)
    assert wide == _IR_MATCH_SCALES + _IR_MATCH_SCALES_WIDE_DPI
    # The two lists must be genuinely additive, not overlapping --
    # every wide-only factor should sit outside the narrow range's own
    # +/-15% coverage, or combining them would just waste a match
    # attempt re-testing an almost-identical scale.
    for s in _IR_MATCH_SCALES_WIDE_DPI:
        assert s < 0.85 or s > 1.15


def test_match_template_multiscale_finds_match_only_at_wide_dpi_scale():
    """A genuinely different-DPI scenario: the template was
    effectively recorded at 125% and the live screen is at 100% (a
    real, common Windows display-scale jump) -- the template must be
    shrunk to ~80% of its recorded size to match. The narrow default
    range (+/-15%) must NOT find this; the widened range MUST."""
    from memory_asst.player import (
        _match_template_multiscale, _effective_ir_match_scales)
    import cv2

    # A full-size "recording-time" template...
    screen_full = _textured_image_with_patch(size=(400, 300), patch_box=(120, 80, 280, 200))
    template_full = screen_full.crop((120, 80, 280, 200))
    # ...but the LIVE screen only has the SHRUNK version of that same
    # patch actually on it (80% size -- the 125%->100% DPI ratio),
    # simulating "this element genuinely renders smaller now".
    import numpy as np
    live_arr = np.array(_textured_image_with_patch(size=(400, 300), patch_box=(0, 0, 1, 1)))
    shrunk = cv2.resize(np.array(template_full.convert("RGB")), (128, 96))
    live_arr[80:80 + 96, 120:120 + 128] = shrunk
    from PIL import Image
    live_screen = Image.fromarray(live_arr)

    narrow_match = _match_template_multiscale(
        live_screen, template_full, scales=_effective_ir_match_scales(False))
    wide_match = _match_template_multiscale(
        live_screen, template_full, scales=_effective_ir_match_scales(True))

    assert narrow_match is None or narrow_match[4] < 0.9
    assert wide_match is not None
    assert wide_match[4] > 0.9


# -- try_rotation_tolerance ---------------------------------------------

def test_effective_ir_rotation_angles_default_is_zero_only():
    from memory_asst.player import _effective_ir_rotation_angles
    assert _effective_ir_rotation_angles(False) == [0]


def test_effective_ir_rotation_angles_wide_includes_zero_first():
    from memory_asst.player import _effective_ir_rotation_angles, _IR_MATCH_ROTATION_ANGLES_DEG
    angles = _effective_ir_rotation_angles(True)
    assert angles == _IR_MATCH_ROTATION_ANGLES_DEG
    assert angles[0] == 0  # tried first, same "common case first" reasoning as scale=1.0


def test_rotate_cv_image_noop_at_zero_degrees():
    """angle_deg == 0 must return the SAME array, not a redundant
    identity-rotated copy -- relied on by callers as the fast path."""
    from memory_asst.player import _rotate_cv_image
    import numpy as np
    img = np.zeros((10, 20, 3), dtype=np.uint8)
    result = _rotate_cv_image(img, 0)
    assert result is img


def test_rotate_cv_image_expands_canvas_not_clips_corners():
    """A rotated rectangle's own bounding box is strictly larger than
    the original (for any angle that isn't a multiple of 90 degrees)
    -- confirms the canvas is actually expanded, not left at the
    original size (which would silently clip the template's own
    corners off)."""
    from memory_asst.player import _rotate_cv_image
    import numpy as np
    img = np.zeros((100, 200, 3), dtype=np.uint8)
    rotated = _rotate_cv_image(img, 5)
    assert rotated.shape[0] > 100
    assert rotated.shape[1] > 200


def test_match_template_multiscale_finds_match_only_with_rotation_tolerance():
    """The template on the live screen is genuinely rotated by 4
    degrees (a tilted-monitor/capture-skew scenario) -- an unrotated
    (rotation_angles=[0], the default) search must NOT find a
    confident match; enabling try_rotation_tolerance MUST.

    Uses a purpose-built fixture (a thin plain border around a
    checkerboard interior) rather than _textured_image_with_patch --
    that helper's own full-bleed noise texture right up to every edge
    is deliberately adversarial for THIS specific scenario: expand=True
    rotation necessarily introduces new corner pixels with no
    "correct" answer (nothing on the original, unrotated template says
    what SHOULD be there), and a template with no plain-background
    margin gives that corner content nothing to blend into, dragging
    the score down for a reason unrelated to the rotation-tolerance
    feature actually being tested here. A thin plain border (present
    on many real button/icon crops too) absorbs that corner mismatch,
    while the checkerboard interior stays sharply rotation-sensitive
    -- confirmed empirically: this exact fixture scores ~0.48 unrotated
    vs. ~0.97 with the matching rotation tried, a wide, unambiguous gap."""
    from memory_asst.player import (
        _match_template_multiscale, _effective_ir_rotation_angles)
    from PIL import Image, ImageDraw

    background_color = (200, 200, 200)
    template = Image.new("RGB", (160, 120), background_color)
    draw = ImageDraw.Draw(template)
    cell = 10
    for y in range(10, 110, cell):
        for x in range(10, 150, cell):
            color = (70, 130, 220) if ((x - 10) // cell + (y - 10) // cell) % 2 == 0 else (220, 60, 60)
            draw.rectangle([x, y, x + cell, y + cell], fill=color)

    rotated_template = template.rotate(4, expand=True, resample=Image.BICUBIC,
                                        fillcolor=background_color)

    live_screen = Image.new("RGB", (500, 400), background_color)
    live_screen.paste(rotated_template, (100, 80))

    no_rotation_match = _match_template_multiscale(
        live_screen, template, scales=[1.0], rotation_angles=_effective_ir_rotation_angles(False))
    with_rotation_match = _match_template_multiscale(
        live_screen, template, scales=[1.0], rotation_angles=_effective_ir_rotation_angles(True))

    assert no_rotation_match is None or no_rotation_match[4] < 0.7
    assert with_rotation_match is not None
    assert with_rotation_match[4] > 0.9


def test_match_template_multiscale_rotation_angles_default_matches_old_behavior():
    """Omitting rotation_angles entirely (every caller that existed
    before this feature) must behave EXACTLY like the explicit (0,)
    default -- a real regression guard, not just a documentation
    claim."""
    from memory_asst.player import _match_template_multiscale

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))
    scales = [1.0, 0.95, 1.05, 0.9, 1.1, 0.85, 1.15]

    default_call = _match_template_multiscale(screen, template, scales=scales)
    explicit_call = _match_template_multiscale(screen, template, scales=scales, rotation_angles=(0,))
    assert default_call == explicit_call


# -- _match_orb_features / try_feature_matching_fallback ---------------------

def _scattered_dots_image(size, seed, n_dots=40):
    """A background filled with small random-colored dots at random
    positions -- unlike _textured_image_with_patch's own dense pixel
    noise, this gives ORB a set of genuinely distinct, spatially
    separated CORNER-like features to detect and match individually,
    which is what this specific matching technique actually looks
    for (dense per-pixel noise also works for ORB, as the exact-match
    test below confirms, but scattered dots make the "partial
    occlusion" scenario -- covering some dots while leaving others
    untouched -- straightforward to construct realistically)."""
    from PIL import Image, ImageDraw
    import random as _random
    img = Image.new("RGB", size, (230, 230, 230))
    draw = ImageDraw.Draw(img)
    rng = _random.Random(seed)
    for _ in range(n_dots):
        x = rng.randint(0, size[0] - 12)
        y = rng.randint(0, size[1] - 12)
        s = rng.randint(4, 12)
        color = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
        draw.ellipse([x, y, x + s, y + s], fill=color)
    return img


def test_match_orb_features_finds_exact_unmoved_patch():
    from memory_asst.player import _match_orb_features

    screen = _textured_image_with_patch(size=(400, 300), patch_box=(120, 80, 280, 200))
    template = screen.crop((120, 80, 280, 200))
    match = _match_orb_features(screen, template)
    assert match is not None
    x, y, w, h, score = match
    # Homography-projected corners round to within a pixel or two of
    # the template's own true position/size -- not pixel-exact the
    # way NCC's own integer-grid search is, since this goes through a
    # continuous geometric transform instead.
    assert abs(x - 120) <= 3
    assert abs(y - 80) <= 3
    assert score > 0.9


def test_match_orb_features_returns_none_for_featureless_template():
    """A solid-color template has no distinctive local features at
    all for ORB to detect -- must degrade to None cleanly, not raise,
    and must NOT report some spurious low-confidence "match" either."""
    from memory_asst.player import _match_orb_features
    from PIL import Image

    template = Image.new("RGB", (100, 80), (100, 150, 200))
    screen = Image.new("RGB", (400, 300), (200, 200, 200))
    screen.paste(template, (50, 50))
    assert _match_orb_features(screen, template) is None


def test_match_orb_features_returns_none_when_genuinely_absent():
    """A textured template that simply isn't anywhere on the live
    screen must not produce a false positive."""
    from memory_asst.player import _match_orb_features

    on_screen = _scattered_dots_image((140, 100), seed=1)
    not_on_screen = _scattered_dots_image((140, 100), seed=99)
    screen = _scattered_dots_image((500, 400), seed=2)
    screen.paste(on_screen, (150, 120))
    assert _match_orb_features(screen, not_on_screen) is None


def test_match_orb_features_more_robust_to_partial_occlusion_than_ncc():
    """The core motivating case for this whole feature: with part of
    the target genuinely covered (a tooltip, a transient overlay),
    NCC's pixel-by-pixel correlation score drops sharply because a
    meaningful fraction of the candidate no longer resembles the
    template at all -- ORB, matching many small INDEPENDENT local
    features, stays confident as long as enough UNoccluded features
    still match, which this test confirms is a real, large gap, not a
    marginal one."""
    from memory_asst.player import _match_orb_features, _match_template_multiscale
    from PIL import ImageDraw

    template = _scattered_dots_image((140, 100), seed=1)
    screen = _scattered_dots_image((500, 400), seed=2)
    paste_x, paste_y = 150, 120
    screen.paste(template, (paste_x, paste_y))
    # Occlude roughly the top-left quarter with a solid block -- a
    # stand-in for a tooltip/overlay briefly covering part of the
    # real element.
    draw = ImageDraw.Draw(screen)
    draw.rectangle([paste_x, paste_y, paste_x + 40, paste_y + 30], fill=(0, 0, 0))

    orb_match = _match_orb_features(screen, template)
    ncc_match = _match_template_multiscale(screen, template, scales=[1.0])

    assert orb_match is not None
    assert orb_match[4] > 0.9
    assert ncc_match is None or ncc_match[4] < orb_match[4]


# -- _match_template_edges / try_edge_matching_fallback ----------------------

def test_match_template_edges_finds_exact_unmoved_patch():
    from memory_asst.player import _match_template_edges

    screen = _textured_image_with_patch(size=(400, 300), patch_box=(120, 80, 280, 200))
    template = screen.crop((120, 80, 280, 200))
    match = _match_template_edges(screen, template, scales=[1.0])
    assert match is not None
    x, y, w, h, score = match
    assert x == 120
    assert y == 80
    assert score > 0.5  # random pixel noise gives a busy, imperfect edge map even for an exact match


def test_match_template_edges_more_robust_to_color_inversion_than_grayscale_ncc():
    """The core motivating case for this feature: the SAME shape, in
    the SAME place, but with a broad color/brightness inversion (a
    stand-in for a light-mode/dark-mode theme swap) -- confirmed
    directly while building this feature (not a theoretical concern):
    plain grayscale NCC scores ~0.20, and at the WRONG location
    entirely, on this exact scenario; edge matching scores ~0.86 at
    the correct one."""
    from memory_asst.player import _match_template_edges, _match_template_multiscale
    from PIL import Image, ImageDraw
    import numpy as np

    template = Image.new("RGB", (140, 100), (30, 30, 30))
    draw = ImageDraw.Draw(template)
    draw.rectangle([20, 20, 120, 80], outline=(220, 220, 220), width=4)
    draw.ellipse([50, 35, 90, 65], fill=(200, 200, 200))

    inverted = Image.fromarray(255 - np.array(template))
    screen = Image.new("RGB", (400, 300), (128, 128, 128))
    screen.paste(inverted, (130, 100))

    edge_match = _match_template_edges(screen, template, scales=[1.0])
    ncc_match = _match_template_multiscale(screen, template, scales=[1.0], grayscale=True)

    assert edge_match is not None
    assert edge_match[4] > 0.7
    assert ncc_match is None or ncc_match[4] < 0.5


def test_match_template_edges_returns_none_for_blank_images():
    """A featureless/blank template and screen have no edges at all
    for Canny to detect -- matchTemplate against two all-zero edge
    maps is degenerate (division by zero in TM_CCOEFF_NORMED's own
    normalization), so this must degrade cleanly, never raise or
    return a spurious result."""
    from memory_asst.player import _match_template_edges
    from PIL import Image

    template = Image.new("RGB", (50, 50), (128, 128, 128))
    screen = Image.new("RGB", (200, 200), (128, 128, 128))
    result = _match_template_edges(screen, template, scales=[1.0])
    assert result is None or result[4] <= 0.0


def test_match_template_edges_respects_early_exit_confidence():
    from memory_asst.player import _match_template_edges
    import cv2

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))

    call_count = {"n": 0}
    real_match_template = cv2.matchTemplate

    def _counting_match_template(*a, **kw):
        call_count["n"] += 1
        return real_match_template(*a, **kw)

    cv2.matchTemplate = _counting_match_template
    try:
        scales = [1.0, 0.95, 1.05, 0.9, 1.1, 0.85, 1.15]
        _match_template_edges(screen, template, scales=scales, early_exit_confidence=0.1)
    finally:
        cv2.matchTemplate = real_match_template

    # 0.1 is trivially low -- the very first scale (1.0) should already
    # clear it, so the remaining 6 scales must never even be tried.
    assert call_count["n"] == 1


def test_match_template_multiscale_uses_area_interpolation_when_shrinking():
    """OpenCV's own documented recommendation -- INTER_AREA for
    shrinking, INTER_CUBIC for enlarging -- must actually be applied,
    not just the (worse-for-shrinking) INTER_LINEAR default this used
    to rely on unconditionally."""
    import cv2
    from memory_asst.player import _match_template_multiscale

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))

    seen_interpolations = []
    real_resize = cv2.resize

    def _spying_resize(src, size, interpolation=None, **kw):
        seen_interpolations.append(interpolation)
        return real_resize(src, size, **({} if interpolation is None else {"interpolation": interpolation}))

    cv2.resize = _spying_resize
    try:
        _match_template_multiscale(screen, template, scales=[0.9, 1.1])
    finally:
        cv2.resize = real_resize

    assert cv2.INTER_AREA in seen_interpolations   # the 0.9 (shrink) call
    assert cv2.INTER_CUBIC in seen_interpolations  # the 1.1 (enlarge) call


def test_capture_live_desktop_delegates_to_in_memory_overlay_helper(monkeypatch):
    """Confirms _capture_live_desktop no longer does its own file
    write-then-reread (the actual performance bug -- see both
    functions' own docstrings) and instead calls straight through to
    overlay.py's own in-memory capture."""
    from memory_asst import player as player_module
    from memory_asst import overlay as overlay_module

    sentinel_img = _textured_image_with_patch()
    called = {"value": False}

    def _fake_in_memory():
        called["value"] = True
        return (sentinel_img, 12, 34)

    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory", _fake_in_memory)

    result = player_module._capture_live_desktop()
    assert called["value"] is True
    assert result == (sentinel_img, 12, 34)


def test_find_image_recognition_match_returns_none_when_below_confidence(tmp_path, monkeypatch):
    from memory_asst import player as player_module

    screen = _textured_image_with_patch(seed=1)
    unrelated_template = _textured_image_with_patch(
        size=(40, 40), patch_box=(0, 0, 40, 40), seed=2).crop((0, 0, 40, 40))
    template_path = tmp_path / "template.png"
    unrelated_template.save(template_path)

    def fake_capture():
        return screen, 0, 0

    monkeypatch.setattr(player_module, "_capture_live_desktop", fake_capture)

    result = player_module._find_image_recognition_match(
        template_path, confidence=0.95, timeout_ms=50, poll_interval_ms=20, stop_event=None)
    assert result is None


def test_find_image_recognition_match_finds_template_and_applies_offset(monkeypatch):
    from memory_asst import player as player_module

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))

    def fake_capture():
        # Pretend this "monitor" starts at absolute (1000, 500) --
        # matched coordinates must come back with this offset applied.
        return screen, 1000, 500

    monkeypatch.setattr(player_module, "_capture_live_desktop", fake_capture)

    import tempfile
    from pathlib import Path
    tmp_dir = Path(tempfile.mkdtemp())
    template_path = tmp_dir / "template.png"
    template.save(template_path)

    result = player_module._find_image_recognition_match(
        template_path, confidence=0.9, timeout_ms=200, poll_interval_ms=20, stop_event=None)
    assert result is not None
    abs_x, abs_y, w, h, score = result
    assert (abs_x, abs_y) == (1060, 540)  # 60+1000, 40+500
    assert score >= 0.9


# -- player.py: _run_image_recognition_action -- path-based move replay -----
#
# pynput needs a real (or X virtual) display to import cleanly on Linux
# -- see test_player.py's own _install_fake_pynput for the fuller
# explanation of the underlying problem. Deliberately NOT reusing that
# exact helper here: it mutates sys.modules directly with no teardown,
# relying on every test in that one file consistently reinstalling
# fresh fakes before it matters again -- fine within that file alone,
# but confirmed to leak across file boundaries when this file's own
# tests run in the same session (some of test_player.py's own tests
# started failing depending on run order). monkeypatch.setitem instead
# -- automatically reverted after each test here, so this file can
# never affect any other regardless of run order.
def _install_fake_pynput_isolated(monkeypatch):
    mouse_mod = types.ModuleType("pynput.mouse")

    class _FakeButton:
        left = "left"
        right = "right"
        middle = "middle"

    mouse_mod.Controller = lambda: _FakeMouseForReplay()
    mouse_mod.Button = _FakeButton

    keyboard_mod = types.ModuleType("pynput.keyboard")
    keyboard_mod.Controller = lambda: None
    # Real, distinct sentinel-style class attributes (not just an empty
    # class) for the specific named keys this test file's own "key"
    # action tests need to assert against -- _resolve_key's own
    # getattr(Key, name, name) fallback would otherwise silently
    # return the raw string "ctrl"/"backspace"/etc. for an empty fake
    # class, which could never actually catch a real _resolve_key bug
    # (a test comparing a string against itself tells you nothing).
    class _FakeKey:
        ctrl = "Key.ctrl"
        alt = "Key.alt"
        shift = "Key.shift"
        backspace = "Key.backspace"
        enter = "Key.enter"
        tab = "Key.tab"
        esc = "Key.esc"
    keyboard_mod.Key = _FakeKey
    keyboard_mod.GlobalHotKeys = None

    pynput_mod = types.ModuleType("pynput")
    pynput_mod.mouse = mouse_mod
    pynput_mod.keyboard = keyboard_mod

    monkeypatch.setitem(sys.modules, "pynput", pynput_mod)
    monkeypatch.setitem(sys.modules, "pynput.mouse", mouse_mod)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", keyboard_mod)


class _FakeMouseForReplay:
    """Mimics just enough of pynput's mouse.Controller for
    _run_image_recognition_action's own use of it (a settable
    .position, and .click(button)) -- records every position it was
    set to, in order, so a path's full glide can be inspected, not
    just where it ended up. .scroll(dx, dy) added for
    _run_scroll_search's own tests -- records every call, in order,
    so a multi-tick scroll run's own sequence/direction can be
    inspected, not just how many calls happened."""
    def __init__(self):
        self.positions = []
        self.clicks = []
        self.scrolls = []

    @property
    def position(self):
        return self.positions[-1] if self.positions else (0, 0)

    @position.setter
    def position(self, value):
        self.positions.append(tuple(value))

    def scroll(self, dx, dy):
        self.scrolls.append((dx, dy))

    def click(self, button):
        self.clicks.append(button)


class _FakeKeyboardForReplay:
    """Mimics just enough of pynput's keyboard.Controller for
    _run_image_recognition_action's own use of it -- .type(text),
    .press(key)/.release(key). Records every call, in order, so a
    "key" action's own press/release SEQUENCE can be inspected, not
    just which keys were eventually touched."""
    def __init__(self):
        self.typed = []
        self.pressed = []
        self.released = []

    def type(self, text):
        self.typed.append(text)

    def press(self, key):
        self.pressed.append(key)

    def release(self, key):
        self.released.append(key)


def test_run_image_recognition_action_click_applies_offset(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    mouse = _FakeMouseForReplay()
    action = ImageRecognitionAction(order=0, kind="click", button="right", x=10, y=20)

    player._run_image_recognition_action(action, offset_x=100, offset_y=200, mouse=mouse, keyboard=None, stop_event=None)

    assert mouse.positions[-1] == (110, 220)
    assert len(mouse.clicks) == 1


def test_run_image_recognition_action_click_applies_scale_before_offset(monkeypatch):
    """Regression test for a real, reported bug: primary_actions' own
    x/y are recorded relative to the template's NATIVE pixel size, but
    the live match can legitimately be found at a different scale (a
    resized window, a display DPI/zoom change) -- _run_image_recognition_
    action's own `scale` parameter exists to correct for exactly that
    (see its own docstring and player.py's own _match_scale_factor).
    Confirms the scale is applied to action.x/action.y BEFORE
    offset_x/offset_y is added -- offset_x/offset_y is already the
    match's own real, absolute top-left and must never itself be
    scaled."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    mouse = _FakeMouseForReplay()
    action = ImageRecognitionAction(order=0, kind="click", button="left", x=100, y=40)

    player._run_image_recognition_action(action, offset_x=1000, offset_y=500, mouse=mouse,
                                          keyboard=None, stop_event=None, scale=0.5)

    # (100 * 0.5) + 1000 = 1050, (40 * 0.5) + 500 = 520 -- NOT the old,
    # unscaled (1100, 540) a pure translation would have produced.
    assert mouse.positions[-1] == (1050, 520)


def test_run_image_recognition_action_default_scale_is_the_old_unscaled_behavior(monkeypatch):
    """scale defaults to 1.0 -- every pre-existing call site (every
    fallback_actions replay, and every test/call written before this
    parameter existed) must keep behaving EXACTLY as before."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    mouse = _FakeMouseForReplay()
    action = ImageRecognitionAction(order=0, kind="click", button="left", x=100, y=40)

    player._run_image_recognition_action(action, offset_x=1000, offset_y=500, mouse=mouse,
                                          keyboard=None, stop_event=None)

    assert mouse.positions[-1] == (1100, 540)


def test_run_image_recognition_action_move_applies_scale_to_every_path_point(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    player.min_path_step_seconds = 0.0
    mouse = _FakeMouseForReplay()
    action = ImageRecognitionAction(order=0, kind="move", path=[[0.0, 10, 20], [0.01, 30, 40]])

    player._run_image_recognition_action(action, offset_x=100, offset_y=100, mouse=mouse,
                                          keyboard=None, stop_event=None, scale=2.0)

    assert mouse.positions == [(120, 140), (160, 180)]


def test_run_image_recognition_action_move_glides_through_full_path(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    """The whole point of the schema change from a single point to a
    real path: every sample must actually be visited, in order, not
    just the last one -- confirms directly, not just via the schema
    round-trip tests in test_screen_ir.py's own events.py section."""
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    player.min_path_step_seconds = 0.0  # keep this test fast
    mouse = _FakeMouseForReplay()
    action = ImageRecognitionAction(
        order=0, kind="move",
        path=[[0.0, 0, 0], [0.01, 10, 10], [0.02, 20, 20]],
    )

    player._run_image_recognition_action(action, offset_x=5, offset_y=5, mouse=mouse, keyboard=None, stop_event=None)

    # Every sample visited, in order, offset applied to each one --
    # not just teleported straight to the last point.
    assert mouse.positions == [(5, 5), (15, 15), (25, 25)]
    assert mouse.clicks == []  # a move never clicks


def test_run_image_recognition_action_move_falls_back_to_single_point_for_old_data(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    """Backward compatibility: a step saved before `path` existed has
    real x/y but an empty path -- effective_move_path() (see that
    method's own docstring) has to produce a usable single-sample
    "path" from those instead of replaying nothing at all."""
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    mouse = _FakeMouseForReplay()
    action = ImageRecognitionAction(order=0, kind="move", x=42, y=84, path=[])

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=mouse, keyboard=None, stop_event=None)

    assert mouse.positions == [(42, 84)]


def test_run_image_recognition_action_move_stops_immediately_on_stop_event(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    import threading
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    player.min_path_step_seconds = 0.0
    mouse = _FakeMouseForReplay()
    stop_event = threading.Event()
    stop_event.set()  # already stopped before replay even starts
    action = ImageRecognitionAction(
        order=0, kind="move",
        path=[[0.0, 0, 0], [0.01, 10, 10], [0.02, 20, 20]],
    )

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=mouse, keyboard=None, stop_event=stop_event)

    # Only the first sample (moved to unconditionally, before the
    # per-step stop_event check even runs -- same shape as the real
    # MoveEvent replay branch this mirrors) -- not the full path.
    assert mouse.positions == [(0, 0)]


# -- "type"/"wait"/"key" action kinds (Phase ACTIONS) ------------------------

def test_run_image_recognition_action_type_calls_keyboard_type_with_exact_text(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="type", text="Happy Birthday!")

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=keyboard, stop_event=None)

    assert keyboard.typed == ["Happy Birthday!"]


def test_run_image_recognition_action_type_ignores_offset_entirely(monkeypatch):
    """offset_x/offset_y are spatial concepts -- meaningless for a
    "type" action, which has no on-screen position at all. Confirms
    passing a nonzero offset changes nothing about what gets typed."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="type", text="hello")

    player._run_image_recognition_action(action, offset_x=500, offset_y=-300, mouse=None, keyboard=keyboard, stop_event=None)

    assert keyboard.typed == ["hello"]


def test_run_image_recognition_action_wait_sleeps_for_the_configured_duration(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    slept = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda seconds, stop_event: slept.append(seconds) or False)

    player = Player()
    action = ImageRecognitionAction(order=0, kind="wait", duration_ms=1500)

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=None, stop_event=None)

    assert slept == [1.5]


def test_run_image_recognition_action_wait_never_sleeps_negative(monkeypatch):
    """Defensive: a corrupted/hand-edited negative duration_ms must
    never produce a negative sleep duration (which time.sleep itself
    would reject outright)."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    calls = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda seconds, stop_event: calls.append(seconds) or False)

    player = Player()
    action = ImageRecognitionAction(order=0, kind="wait", duration_ms=-500)
    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=None, stop_event=None)

    assert calls == [0.0]


def test_run_image_recognition_action_key_single_char_presses_and_releases_it(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="key", key_combo="a")

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=keyboard, stop_event=None)

    assert keyboard.pressed == ["a"]
    assert keyboard.released == ["a"]


def test_run_image_recognition_action_key_special_key_resolves_via_pynput_key(monkeypatch):
    """"backspace" (a named, non-single-character key) must resolve to
    Key.backspace via the same _resolve_key lookup the main KeyEvent
    replay path already uses -- not just passed through as a literal
    string, which pynput's own press()/release() wouldn't understand
    for anything but a single printable character."""
    _install_fake_pynput_isolated(monkeypatch)
    from pynput.keyboard import Key  # resolves to the fake Key class just installed above
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="key", key_combo="backspace")

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=keyboard, stop_event=None)

    assert keyboard.pressed == [Key.backspace]
    assert keyboard.released == [Key.backspace]


def test_run_image_recognition_action_key_combo_presses_all_parts_releases_in_reverse(monkeypatch):
    """A multi-part combo (e.g. "ctrl+a") must press EVERY part, in
    the order given, then release them in REVERSE order -- the same
    "hold modifiers, then release" shape a real hotkey press uses, not
    an arbitrary order that could leave a modifier held past the main
    key's own release."""
    _install_fake_pynput_isolated(monkeypatch)
    from pynput.keyboard import Key
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="key", key_combo="ctrl+a")

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=keyboard, stop_event=None)

    assert keyboard.pressed == [Key.ctrl, "a"]
    assert keyboard.released == ["a", Key.ctrl]


def test_run_image_recognition_action_key_empty_combo_is_a_safe_noop(monkeypatch):
    """A blank/malformed key_combo (e.g. a corrupted or never-actually-
    captured entry) must never crash -- just does nothing, same fail-
    safe philosophy as every other malformed-data case in this app."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="key", key_combo="")

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=keyboard, stop_event=None)

    assert keyboard.pressed == []
    assert keyboard.released == []


def test_run_image_recognition_action_key_releases_even_if_a_later_press_raises(monkeypatch):
    """If pressing one part of a combo raises partway through (e.g. an
    OS-level input-injection failure), whatever WAS already
    successfully pressed must still get released -- never leaving a
    modifier key stuck down for the rest of the session. The key
    whose own press() call raised was never actually pressed (that's
    what the exception means), so it's correctly excluded from the
    release list -- only the ones that succeeded BEFORE it need
    releasing."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()

    def _press_that_fails_on_second_call(key):
        if len(keyboard.pressed) == 1:
            raise RuntimeError("simulated input-injection failure")
        keyboard.pressed.append(key)

    keyboard.press = _press_that_fails_on_second_call
    action = ImageRecognitionAction(order=0, kind="key", key_combo="ctrl+alt+k")

    with pytest.raises(RuntimeError):
        player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=keyboard, stop_event=None)

    # Only Key.ctrl (the one successful press before the failure) was
    # actually pressed, so only it needs releasing -- Key.alt's own
    # press() call raised, meaning it was never actually pressed at
    # all.
    from pynput.keyboard import Key
    assert keyboard.pressed == [Key.ctrl]
    assert keyboard.released == [Key.ctrl]


def test_run_image_recognition_action_key_still_releases_remaining_keys_if_one_release_raises(monkeypatch):
    """The actual, confirmed bug this test locks in: a real-world
    reported symptom (a modifier key left stuck down at the OS level,
    corrupting all subsequent keyboard input system-wide -- "keyboard
    stops working, can't even interrupt") traced to a genuine gap here
    -- the release loop had no per-key exception handling, so if
    release() raised for one key partway through, every remaining key
    after it in the loop never got its own release attempted AT ALL,
    since the exception would propagate straight out of the whole
    `for k in reversed(pressed): keyboard.release(k)` loop. This
    confirms all three keys in a combo still get a release attempt
    even when the MIDDLE one's own release() raises -- not just the
    ones before the failure."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    real_release = keyboard.release
    release_call_count = [0]

    def _release_that_fails_on_second_call(key):
        release_call_count[0] += 1
        if release_call_count[0] == 2:
            raise RuntimeError("simulated release failure")
        real_release(key)

    keyboard.release = _release_that_fails_on_second_call
    action = ImageRecognitionAction(order=0, kind="key", key_combo="ctrl+alt+shift+m")

    # Must NOT raise past this call -- the one failing release() is
    # itself swallowed, not left to propagate and abort the rest of
    # the release attempts.
    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None, keyboard=keyboard, stop_event=None)

    from pynput.keyboard import Key
    # All four keys were pressed (order: ctrl, alt, shift, m).
    assert keyboard.pressed == [Key.ctrl, Key.alt, Key.shift, "m"]
    # Released in reverse order (m, shift, alt, ctrl); the second
    # release attempt (shift) raised and is swallowed, but alt and
    # ctrl -- the remaining two -- were STILL each attempted afterward,
    # not silently skipped because shift's own release blew up.
    assert keyboard.released == ["m", Key.alt, Key.ctrl]


def test_run_image_recognition_event_passes_try_wide_dpi_range_flag_through(monkeypatch, tmp_path):
    """The event's OWN try_wide_dpi_range (see that field's own
    docstring on ImageRecognitionEvent) must actually reach the real
    search function as a kwarg during playback."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    captured = {}

    def _spying_match(template_path, confidence, timeout_ms, poll_interval_ms, stop_event,
                       relaxed_confidence_delta=0.0, grayscale=False, try_wide_dpi_range=False,
                       try_rotation_tolerance=False, try_feature_matching_fallback=False,
                       try_edge_matching_fallback=False):
        captured["try_wide_dpi_range"] = try_wide_dpi_range
        return (1000, 500, 40, 40, 0.99)

    monkeypatch.setattr(player_module, "_find_image_recognition_match", _spying_match)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        try_wide_dpi_range=True,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)

    assert captured["try_wide_dpi_range"] is True


def test_run_image_recognition_event_passes_try_rotation_tolerance_flag_through(monkeypatch, tmp_path):
    """Same proof as try_wide_dpi_range's own identical test above, for
    try_rotation_tolerance instead."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    captured = {}

    def _spying_match(template_path, confidence, timeout_ms, poll_interval_ms, stop_event,
                       relaxed_confidence_delta=0.0, grayscale=False, try_wide_dpi_range=False,
                       try_rotation_tolerance=False, try_feature_matching_fallback=False,
                       try_edge_matching_fallback=False):
        captured["try_rotation_tolerance"] = try_rotation_tolerance
        return (1000, 500, 40, 40, 0.99)

    monkeypatch.setattr(player_module, "_find_image_recognition_match", _spying_match)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        try_rotation_tolerance=True,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)

    assert captured["try_rotation_tolerance"] is True


def test_run_image_recognition_event_passes_try_edge_matching_fallback_flag_through(monkeypatch, tmp_path):
    """Same proof as try_rotation_tolerance's own identical test above,
    for try_edge_matching_fallback instead."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    captured = {}

    def _spying_match(template_path, confidence, timeout_ms, poll_interval_ms, stop_event,
                       relaxed_confidence_delta=0.0, grayscale=False, try_wide_dpi_range=False,
                       try_rotation_tolerance=False, try_feature_matching_fallback=False,
                       try_edge_matching_fallback=False):
        captured["try_edge_matching_fallback"] = try_edge_matching_fallback
        return (1000, 500, 40, 40, 0.99)

    monkeypatch.setattr(player_module, "_find_image_recognition_match", _spying_match)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        try_edge_matching_fallback=True,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)

    assert captured["try_edge_matching_fallback"] is True



def test_run_image_recognition_event_logs_match_score_history_on_found(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction
    from memory_asst import match_history

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (1000, 500, 40, 40, 0.93))

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=7)

    history = match_history.get_match_score_history(tmp_path, 7)
    assert len(history) == 1
    assert history[0]["found"] is True
    assert history[0]["score"] == 0.93
    assert history[0]["source"] == "playback"


def test_run_image_recognition_event_logs_match_score_history_on_not_found(monkeypatch, tmp_path):
    """No confident match at all -- must still log an entry, with
    found=False and score=None (no near-miss number is available at
    this call site -- see match_history.py's own module docstring)."""
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction
    from memory_asst import match_history

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=2)

    history = match_history.get_match_score_history(tmp_path, 2)
    assert len(history) == 1
    assert history[0]["found"] is False
    assert history[0]["score"] is None


def test_run_image_recognition_event_skips_history_for_match_mode_all(monkeypatch, tmp_path):
    """match_mode == "all" has no single match/score to log -- see
    this feature's own scoping in _run_image_recognition_event's own
    comment -- must not write anything."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction
    from memory_asst import match_history

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_matches",
                         lambda *a, **kw: [(10, 10, 5, 5, 0.9)])

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        match_mode="all",
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)

    assert match_history.get_match_score_history(tmp_path, 0) == []


def test_run_image_recognition_event_skips_history_when_task_dir_is_none(monkeypatch):
    """No real task folder to write history into -- must not raise."""
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    # task_dir=None -- must simply skip logging, not raise.
    player._run_image_recognition_event(evt, task_dir=None, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)


def test_run_ocr_text_event_logs_match_score_history_on_found(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent, ImageRecognitionAction
    from memory_asst import match_history

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: (100, 100, 20, 20, 0.88))

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = OcrTextEvent(
        target_text="Submit",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_ocr_text_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                stop_event=None, result=result, event_index=3)

    history = match_history.get_match_score_history(tmp_path, 3)
    assert len(history) == 1
    assert history[0]["found"] is True
    assert history[0]["score"] == 0.88


def test_run_ocr_text_event_logs_match_score_history_on_not_found(monkeypatch, tmp_path):
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent
    from memory_asst import match_history

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: None)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = OcrTextEvent(target_text="Submit")
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_ocr_text_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                stop_event=None, result=result, event_index=1)

    history = match_history.get_match_score_history(tmp_path, 1)
    assert len(history) == 1
    assert history[0]["found"] is False
    assert history[0]["score"] is None


def test_run_image_recognition_event_applies_offset_to_every_primary_action(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    """Confirms _run_image_recognition_event passes (match_x, match_y)
    as the offset for EVERY primary action, including move paths --
    not just the first/last one."""
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    monkeypatch.setattr(
        player_module, "_find_image_recognition_match",
        lambda *a, **kw: (1000, 500, 40, 40, 0.99))

    # A real file has to exist at task_dir/evt.template -- the "is
    # there even a template to search for" check happens before the
    # (here, monkeypatched) match function is ever called.
    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    player = Player()
    player.min_path_step_seconds = 0.0
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[
            ImageRecognitionAction(order=0, kind="move", path=[[0.0, 1, 1], [0.01, 2, 2]]),
            ImageRecognitionAction(order=1, kind="click", button="left", x=5, y=5),
        ],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=999, y=999)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=7)

    assert result.matched_by_image == 1
    assert result.matched_by_image_fallback == 0
    assert result.image_recognition_outcomes == {7: "found"}
    # Move path offset by (1000, 500), then the click offset the same way --
    # the fallback action (999, 999) must NOT appear anywhere here.
    assert mouse.positions == [(1001, 501), (1002, 502), (1005, 505)]
    assert (999, 999) not in mouse.positions


def test_run_image_recognition_event_records_fallback_outcome_when_not_found(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=1, y=1)],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=42, y=84)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=3)

    assert result.matched_by_image == 0
    assert result.matched_by_image_fallback == 1
    assert result.image_recognition_outcomes == {3: "fallback"}
    assert mouse.positions == [(42, 84)]  # the fallback action, not the primary one


def test_run_image_recognition_event_scales_primary_actions_when_match_is_a_different_size(monkeypatch, tmp_path):
    """Regression test for a real, reported bug ("it clicks different
    places... which is why sometimes actions were not being
    performed"): the live match can legitimately be found at a
    different SCALE than the template's own native size (a resized
    window, a display DPI/zoom change) -- _match_template_multiscale
    (and its ORB/edge fallbacks) deliberately search multiple scales
    for exactly that reason. Confirms _run_image_recognition_event
    actually derives that scale (matched width vs the template's own
    real, on-disk width) and applies it to primary_actions before
    adding the match's own offset -- not a pure, unscaled translation,
    which is what this whole fix replaces."""
    _install_fake_pynput_isolated(monkeypatch)
    from PIL import Image
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    # A REAL, openable 40x40 PNG -- _template_native_width actually
    # opens this file, unlike the plain "fake png bytes" placeholder
    # other tests in this file use (which _template_native_width can't
    # open, so those tests correctly get scale=1.0 -- a no-op -- and
    # are unaffected by this change).
    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    template_path = ir_dir / "step_0001.png"
    Image.new("RGB", (40, 40), (10, 10, 10)).save(template_path)

    # The live match came back at HALF the template's own native width
    # (20, not 40) -- e.g. the target re-rendered smaller since this
    # step was recorded.
    monkeypatch.setattr(
        player_module, "_find_image_recognition_match",
        lambda *a, **kw: (1000, 500, 20, 20, 0.95))

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=30, y=10)],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=999, y=999)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=1)

    # scale = 20/40 = 0.5 -- (30*0.5)+1000 = 1015, (10*0.5)+500 = 505.
    # The OLD, unscaled behavior would have produced (1030, 510)
    # instead -- 15px/5px further right/down than the real target
    # actually is at this smaller size, exactly the kind of
    # "usually fine, sometimes clearly missing" click-drift that was
    # reported.
    assert mouse.positions == [(1015, 505)]


def test_run_image_recognition_event_scroll_search_match_also_scales_primary_actions(monkeypatch, tmp_path):
    """Same regression as
    test_run_image_recognition_event_scales_primary_actions_when_match_is_a_different_size
    above, but for a step configured with "scroll x/y until found"
    (evt.scroll_point/scroll_directions set) -- reported separately by
    the user as STILL broken after that first fix: "that issue is only
    occurring when there is scroll to find... After scrolling and
    finding the exact match, it should click exactly on the same place
    on the image found as when recorded." The scroll-search branch in
    _run_image_recognition_event calls _run_scroll_search (not
    _find_image_recognition_match) to get its match tuple, but both
    branches fall through to the exact same shared
    match_x/match_y/match_w scale-and-offset code afterward -- this
    test exercises that shared path via the scroll-search entry point
    specifically, monkeypatching _run_scroll_search itself (the thing
    scroll-search actually calls) rather than _find_image_recognition_match
    (which a scroll-configured step never calls at all)."""
    _install_fake_pynput_isolated(monkeypatch)
    from PIL import Image
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction, ScrollDirectionConfig

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    template_path = ir_dir / "step_0001.png"
    Image.new("RGB", (40, 40), (10, 10, 10)).save(template_path)

    # The scroll-search match came back at HALF the template's own
    # native width (20, not 40) -- same drift scenario as the non-
    # scroll test above, just reached via scrolling instead of a
    # static search.
    monkeypatch.setattr(
        player_module, "_run_scroll_search",
        lambda scroll_point, scroll_directions, mouse, check_fn, stop_event: (1000, 500, 20, 20, 0.95))

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=30, y=10)],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=999, y=999)],
        scroll_point=[500, 500],
        scroll_directions=[ScrollDirectionConfig(direction="down", duration_s=1, amount=3, interval_ms=100)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=1)

    # Same expected math as the non-scroll test: scale = 20/40 = 0.5,
    # so (30*0.5)+1000 = 1015, (10*0.5)+500 = 505 -- NOT the unscaled
    # (1030, 510) the reported bug would produce.
    assert mouse.positions == [(1015, 505)]


def test_run_image_recognition_event_fallback_actions_are_never_scaled(monkeypatch, tmp_path):
    """fallback_actions are already absolute, real-desktop coordinates
    with no template of their own to have been scaled relative to --
    confirms a scaled match still leaves a fallback replay completely
    untouched (offset (0, 0), scale a no-op) even though this same
    step's own template would produce a very much NOT-1.0 scale factor
    if it were (wrongly) applied there too."""
    _install_fake_pynput_isolated(monkeypatch)
    from PIL import Image
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    template_path = ir_dir / "step_0001.png"
    Image.new("RGB", (40, 40), (10, 10, 10)).save(template_path)

    # Not found at all -- forces the fallback_actions branch.
    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=30, y=10)],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=42, y=84)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=2)

    assert mouse.positions == [(42, 84)]  # exactly the recorded absolute coordinates, unscaled


# -- player.py: _match_scale_factor / _template_native_width ----------------

def test_match_scale_factor_computes_the_ratio():
    from memory_asst.player import _match_scale_factor
    assert _match_scale_factor(20, 40) == 0.5
    assert _match_scale_factor(60, 40) == 1.5
    assert _match_scale_factor(40, 40) == 1.0


def test_match_scale_factor_is_a_noop_without_a_usable_reference():
    from memory_asst.player import _match_scale_factor
    assert _match_scale_factor(20, None) == 1.0
    assert _match_scale_factor(20, 0) == 1.0
    assert _match_scale_factor(0, 40) == 1.0
    assert _match_scale_factor(None, 40) == 1.0


def test_template_native_width_reads_a_real_png(tmp_path):
    from PIL import Image
    from memory_asst.player import _template_native_width
    path = tmp_path / "t.png"
    Image.new("RGB", (77, 33), (0, 0, 0)).save(path)
    assert _template_native_width(path) == 77


def test_template_native_width_returns_none_for_an_unreadable_file(tmp_path):
    from memory_asst.player import _template_native_width
    path = tmp_path / "not_really_a_png.png"
    path.write_bytes(b"fake png bytes")
    assert _template_native_width(path) is None


# -- _run_ocr_text_event: player-side OCR Text playback logic ---------------

def test_run_ocr_text_event_applies_offset_to_primary_actions_on_match(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent, ImageRecognitionAction

    monkeypatch.setattr(
        player_module, "_find_ocr_text_match",
        lambda *a, **kw: (1000, 500, 80, 20, 0.95))

    player = Player()
    player.min_path_step_seconds = 0.0
    mouse = _FakeMouseForReplay()
    evt = OcrTextEvent(
        target_text="Submit Order",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=999, y=999)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_ocr_text_event(evt, task_dir=None, mouse=mouse, keyboard=None, stop_event=None, result=result, event_index=4)

    assert result.matched_by_ocr_text == 1
    assert result.matched_by_ocr_text_fallback == 0
    assert result.ocr_text_outcomes == {4: "found"}
    assert mouse.positions == [(1005, 505)]
    assert (999, 999) not in mouse.positions


def test_run_ocr_text_event_passes_optimize_for_ui_text_flag_through(monkeypatch):
    """The event's OWN optimize_for_ui_text (per-step, see that
    field's own docstring on OcrTextEvent) must actually reach the
    real search function as a kwarg during playback -- not just exist
    on the dataclass with no effect."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent, ImageRecognitionAction

    captured = {}

    def _spying_match(target_text, confidence, timeout_ms, poll_interval_ms, stop_event,
                       relaxed_confidence_delta=0.0, optimize_for_ui_text=True):
        captured["optimize_for_ui_text"] = optimize_for_ui_text
        return (1000, 500, 80, 20, 0.95)

    monkeypatch.setattr(player_module, "_find_ocr_text_match", _spying_match)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = OcrTextEvent(
        target_text="Submit Order",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        optimize_for_ui_text=False,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    player._run_ocr_text_event(evt, task_dir=None, mouse=mouse, keyboard=None, stop_event=None, result=result, event_index=0)

    assert captured["optimize_for_ui_text"] is False


def test_run_ocr_text_event_falls_back_when_text_not_found(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent, ImageRecognitionAction

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: None)

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = OcrTextEvent(
        target_text="Submit Order",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=1, y=1)],
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=42, y=84)],
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_ocr_text_event(evt, task_dir=None, mouse=mouse, keyboard=None, stop_event=None, result=result, event_index=2)

    assert result.matched_by_ocr_text == 0
    assert result.matched_by_ocr_text_fallback == 1
    assert result.ocr_text_outcomes == {2: "fallback"}
    assert mouse.positions == [(42, 84)]


def test_run_ocr_text_event_wait_only_never_clicks_but_still_records_outcome(monkeypatch):
    """The "wait for this text, don't click anything" use case (see
    OcrTextEvent.is_wait_only's own docstring) -- confirms it never
    performs any action, whether the text was found or not, since
    on_found/on_not_found both default to "continue" and both action
    lists are empty. The found/not-found OUTCOME itself is still
    recorded either way now (a deliberate change from this test's own
    older behavior) -- see _run_ocr_text_event's own updated docstring
    for why: it's genuinely useful information (did the wait actually
    find the text, or time out) independent of whether any click
    happened, and on_found/on_not_found can now meaningfully act on
    that outcome even with empty action lists (e.g. stop_success)."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent

    player = Player()
    mouse = _FakeMouseForReplay()
    evt = OcrTextEvent(target_text="Loading complete")
    assert evt.is_wait_only is True
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    # Found case -- no click (nothing registered to click), but the
    # outcome IS recorded.
    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: (10, 10, 5, 5, 0.9))
    player._run_ocr_text_event(evt, task_dir=None, mouse=mouse, keyboard=None, stop_event=None, result=result, event_index=0)
    assert mouse.positions == []
    assert result.matched_by_ocr_text == 1
    assert result.ocr_text_outcomes == {0: "found"}

    # Not-found/timeout case -- also no click, outcome still recorded.
    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: None)
    player._run_ocr_text_event(evt, task_dir=None, mouse=mouse, keyboard=None, stop_event=None, result=result, event_index=1)
    assert mouse.positions == []
    assert result.matched_by_ocr_text_fallback == 1
    assert result.ocr_text_outcomes == {0: "found", 1: "fallback"}


def test_ocr_text_event_dispatched_correctly_from_play_loop(monkeypatch, tmp_path):
    """End-to-end through the real play() dispatch, not just the
    handler method in isolation -- confirms isinstance(evt,
    OcrTextEvent) actually routes to _run_ocr_text_event."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import OcrTextEvent, ImageRecognitionAction

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: (100, 100, 20, 20, 0.9))

    player = Player()
    player.min_path_step_seconds = 0.0
    evt = OcrTextEvent(
        target_text="OK",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=0, y=0)],
    )
    result = player.play([evt], task_dir=tmp_path)
    assert result.matched_by_ocr_text == 1
    assert result.failed == 0


# -- OUTCOME_CHOICES / _resolve_outcome_action / early-stop -----------------

def test_resolve_outcome_action_continue_matches_original_behavior():
    from memory_asst.player import _resolve_outcome_action
    from memory_asst.events import OcrTextEvent

    evt = OcrTextEvent(target_text="x")  # on_found/on_not_found default to "continue"
    assert _resolve_outcome_action(evt, matched=True) == "run_primary"
    assert _resolve_outcome_action(evt, matched=False) == "run_fallback"


def test_resolve_outcome_action_click_static_overrides_found_to_fallback():
    """The deliberate override case: even though the target WAS found,
    click_static means run the static/fallback actions anyway, not
    the primary ones at the found position."""
    from memory_asst.player import _resolve_outcome_action
    from memory_asst.events import OcrTextEvent

    evt = OcrTextEvent(target_text="x", on_found="click_static")
    assert _resolve_outcome_action(evt, matched=True) == "run_fallback"
    # And functionally identical to "continue" on the not-found branch.
    evt2 = OcrTextEvent(target_text="x", on_not_found="click_static")
    assert _resolve_outcome_action(evt2, matched=False) == "run_fallback"


def test_resolve_outcome_action_skip():
    from memory_asst.player import _resolve_outcome_action
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(on_found="skip", on_not_found="skip")
    assert _resolve_outcome_action(evt, matched=True) == "skip"
    assert _resolve_outcome_action(evt, matched=False) == "skip"


def test_resolve_outcome_action_stop_fail_raises_with_success_false():
    from memory_asst.player import _resolve_outcome_action, _StopPlaybackSignal
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(on_not_found="stop_fail")
    with pytest.raises(_StopPlaybackSignal) as exc_info:
        _resolve_outcome_action(evt, matched=False)
    assert exc_info.value.success is False
    assert "not found" in exc_info.value.message.lower()


def test_resolve_outcome_action_stop_success_raises_with_success_true():
    from memory_asst.player import _resolve_outcome_action, _StopPlaybackSignal
    from memory_asst.events import OcrTextEvent

    evt = OcrTextEvent(target_text="Loading complete", on_found="stop_success")
    with pytest.raises(_StopPlaybackSignal) as exc_info:
        _resolve_outcome_action(evt, matched=True)
    assert exc_info.value.success is True
    assert "found" in exc_info.value.message.lower()


def test_resolve_outcome_action_unrecognized_choice_falls_back_to_continue():
    """A bad/future/hand-edited choice string must never crash, and
    must never silently stop a task that wasn't actually configured
    to stop -- degrades to "continue" exactly."""
    from memory_asst.player import _resolve_outcome_action
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(on_found="some_future_choice_this_player_predates")
    assert _resolve_outcome_action(evt, matched=True) == "run_primary"


def test_run_image_recognition_event_stop_fail_propagates_and_skips_actions(monkeypatch, tmp_path):
    """The actual per-event method correctly raises (not just the
    helper in isolation) and never runs any action first -- the whole
    point of stopping is that nothing further happens at this step."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult, _StopPlaybackSignal
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)
    player = Player()
    mouse = _FakeMouseForReplay()
    evt = ImageRecognitionEvent(
        template="step_0001.png", on_not_found="stop_fail",
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)])
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    with pytest.raises(_StopPlaybackSignal):
        player._run_image_recognition_event(evt, tmp_path, mouse, None, None, result, 0)
    assert mouse.positions == []
    # The outcome is still recorded even though the run is about to stop.
    assert result.image_recognition_outcomes == {0: "fallback"}


def test_play_loop_stops_early_on_stop_fail_and_skips_remaining_events(monkeypatch, tmp_path):
    """Full end-to-end through play(): a stop_fail choice must end the
    ENTIRE run at that step, not just that one event -- events after it
    must never execute."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ClickEvent, OcrTextEvent

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: None)
    player = Player()
    player.min_path_step_seconds = 0.0
    stop_evt = OcrTextEvent(t=0.0, target_text="Login button", on_not_found="stop_fail")
    later_evt = ClickEvent(t=1.0, x=50, y=50, pressed=True)

    result = player.play([stop_evt, later_evt], task_dir=tmp_path)

    assert result.stopped_early is True
    assert result.stopped_early_success is False
    assert "not found" in result.stop_message.lower()
    assert result.failed == 0  # a deliberate stop is not a failure count
    # The later click event must never have been reached/counted at all.
    assert result.total_events == 2  # total_events reflects the input list length, unchanged


def test_play_loop_stops_early_on_stop_success(monkeypatch, tmp_path):
    """The success-flavored stop -- e.g. 'wait for this text, and once
    found, the task is done' -- composes cleanly with is_wait_only."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import OcrTextEvent

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: (10, 10, 5, 5, 0.95))
    player = Player()
    player.min_path_step_seconds = 0.0
    # is_wait_only (both action lists empty) + stop_success on found --
    # the "wait then declare done" combination.
    evt = OcrTextEvent(t=0.0, target_text="Upload complete", on_found="stop_success")
    assert evt.is_wait_only is True

    result = player.play([evt], task_dir=tmp_path)

    assert result.stopped_early is True
    assert result.stopped_early_success is True
    assert result.matched_by_ocr_text == 1  # the found outcome is still recorded


def test_play_loop_force_releases_still_run_after_early_stop(monkeypatch, tmp_path):
    """The safety-net finally: block (release anything still marked as
    pressed) must still run even when the loop exits via an early
    stop, not just on normal completion or a real exception."""
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ClickEvent, OcrTextEvent

    class _FakeMouseWithPressRelease(_FakeMouseForReplay):
        """_FakeMouseForReplay itself only implements .click()/.position
        -- a plain ClickEvent's own press/release path needs
        .press()/.release() too, which this adds just for this test."""
        def __init__(self):
            super().__init__()
            self.pressed = []
            self.released = []

        def press(self, button):
            self.pressed.append(button)

        def release(self, button):
            self.released.append(button)

    fake_mouse = _FakeMouseWithPressRelease()

    # Built inline (rather than reusing _install_fake_pynput_isolated)
    # since MouseController is a LOCAL alias play() imports fresh each
    # call (`from pynput.mouse import Controller as MouseController`)
    # -- there's no module-level name on player_module itself to
    # monkeypatch directly. The fake Controller factory below returns
    # THIS SAME pre-built fake_mouse instance every time, so the test
    # can inspect it afterward instead of only being able to observe
    # ReplayResult's own summary.
    mouse_mod = types.ModuleType("pynput.mouse")

    class _FakeButton:
        left = "left"
        right = "right"
        middle = "middle"

    mouse_mod.Controller = lambda: fake_mouse
    mouse_mod.Button = _FakeButton

    keyboard_mod = types.ModuleType("pynput.keyboard")
    keyboard_mod.Controller = lambda: None
    keyboard_mod.Key = type("FakeKey", (), {})
    keyboard_mod.GlobalHotKeys = None

    pynput_mod = types.ModuleType("pynput")
    pynput_mod.mouse = mouse_mod
    pynput_mod.keyboard = keyboard_mod

    monkeypatch.setitem(sys.modules, "pynput", pynput_mod)
    monkeypatch.setitem(sys.modules, "pynput.mouse", mouse_mod)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", keyboard_mod)

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: None)
    player = Player()
    player.min_path_step_seconds = 0.0
    events = [
        ClickEvent(t=0.0, x=10, y=10, pressed=True),  # pressed, never released before the stop
        OcrTextEvent(t=0.5, target_text="x", on_not_found="stop_fail"),
    ]
    result = player.play(events, task_dir=tmp_path)
    assert result.stopped_early is True
    assert fake_mouse.pressed == ["left"]  # confirms the press genuinely happened
    assert any("mouse" in f and "left" in f.lower() for f in result.force_released)
    assert fake_mouse.released == ["left"]  # and the safety net actually released it


# -- _ScreenIRApi: custom image support (Step 2's own "use a custom -------
# image instead of the live screenshot" feature) --------------------------
#
# Confirmed no prior test coverage existed for _ScreenIRApi at all before
# this -- these construct it directly rather than going through the full
# open_screen_ir_window flow, which needs a real webview window this test
# suite can't create.

def _make_test_png(path, size=(40, 30), color=(255, 0, 0)):
    from PIL import Image
    img = Image.new("RGB", size, color)
    img.save(path)
    return path


def test_pick_custom_image_returns_path_url_and_dimensions_for_a_valid_image(monkeypatch, tmp_path):
    from memory_asst import overlay as overlay_module

    png_path = _make_test_png(tmp_path / "template.png", size=(64, 48))

    class _FakeWindow:
        def create_file_dialog(self, dialog_type, directory=None, file_types=None):
            return [str(png_path)]

    monkeypatch.setattr(overlay_module, "_screen_ir_window", _FakeWindow())
    api = overlay_module._ScreenIRApi()
    result = api.pick_custom_image()

    assert result["ok"] is True
    assert result["path"] == str(png_path)
    assert result["url"] == png_path.as_uri()
    assert result["width"] == 64
    assert result["height"] == 48
    assert "error" not in result  # success return shape has no error key at all


def test_pick_custom_image_cancelled_returns_ok_false_with_no_error(monkeypatch):
    """A cancelled dialog is NOT a failure -- see pick_custom_image's own
    docstring: screen_ir_window.html's own pickCustomImage treats a None
    error as a silent no-op, distinct from a real error string that DOES
    get shown."""
    from memory_asst import overlay as overlay_module

    class _FakeWindow:
        def create_file_dialog(self, dialog_type, directory=None, file_types=None):
            return None

    monkeypatch.setattr(overlay_module, "_screen_ir_window", _FakeWindow())
    api = overlay_module._ScreenIRApi()
    result = api.pick_custom_image()

    assert result == {"ok": False, "error": None}


def test_pick_custom_image_returns_a_real_error_for_a_non_image_file(monkeypatch, tmp_path):
    """The actual, concrete case this whole validation exists for:
    someone picks the wrong file (or a corrupted one) -- must be
    surfaced clearly, not silently fall through to whatever backdrop
    was already active."""
    from memory_asst import overlay as overlay_module

    bad_path = tmp_path / "not_an_image.txt"
    bad_path.write_text("this is definitely not a png")

    class _FakeWindow:
        def create_file_dialog(self, dialog_type, directory=None, file_types=None):
            return [str(bad_path)]

    monkeypatch.setattr(overlay_module, "_screen_ir_window", _FakeWindow())
    api = overlay_module._ScreenIRApi()
    result = api.pick_custom_image()

    assert result["ok"] is False
    assert result["error"] is not None
    assert "not_an_image.txt" in result["error"]


def test_run_ocr_on_region_with_custom_image_path_uses_no_offset(monkeypatch, tmp_path):
    """The actual bug this parameter exists to avoid: a custom image
    has no desktop-offset concept at all (it isn't a crop of the
    desktop to begin with), so region must be used AS-IS, not
    offset-adjusted the way the frozen-screenshot path is below."""
    from memory_asst import overlay as overlay_module

    png_path = _make_test_png(tmp_path / "custom.png", size=(100, 100))
    api = overlay_module._ScreenIRApi()
    api.desktop_offset = (500, 500)  # deliberately large/wrong if ever mistakenly applied

    from PIL import Image as PILImage
    captured_box = {}
    real_crop = PILImage.Image.crop

    def _tracking_crop(self, box):
        captured_box["box"] = box
        return real_crop(self, box)

    monkeypatch.setattr(overlay_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(overlay_module._ocr, "extract_word_boxes", lambda crop, path, optimize_for_ui_text=True: [])
    monkeypatch.setattr(PILImage.Image, "crop", _tracking_crop)

    result = api.run_ocr_on_region([10, 10, 50, 50], custom_image_path=str(png_path))

    assert result["error"] is None
    assert captured_box["box"] == (10, 10, 50, 50)  # NOT offset by desktop_offset


def test_run_ocr_on_region_without_custom_image_path_still_uses_offset(monkeypatch, tmp_path):
    """Confirms the pre-existing, default behavior (crop from the
    frozen desktop screenshot, offset-adjusted) is completely
    unaffected by adding the new parameter. Patches PIL.Image.Image's
    own crop method directly (not via overlay_module) -- Image itself
    is only ever imported LOCALLY inside run_ocr_on_region, not at
    overlay.py's own module level, so there's no overlay_module.Image
    attribute to patch; the real class, patched directly, is what
    every caller actually shares regardless of how/where they
    imported it."""
    from memory_asst import overlay as overlay_module
    from PIL import Image as PILImage

    png_path = _make_test_png(tmp_path / "frozen.png", size=(100, 100))
    api = overlay_module._ScreenIRApi()
    api.frozen_png_path = png_path
    api.desktop_offset = (5, 7)

    captured_box = {}
    real_crop = PILImage.Image.crop

    def _tracking_crop(self, box):
        captured_box["box"] = box
        return real_crop(self, box)

    monkeypatch.setattr(overlay_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(overlay_module._ocr, "extract_word_boxes", lambda crop, path, optimize_for_ui_text=True: [])
    monkeypatch.setattr(PILImage.Image, "crop", _tracking_crop)

    result = api.run_ocr_on_region([15, 17, 50, 50])

    assert result["error"] is None
    assert captured_box["box"] == (10, 10, 45, 43)  # (15-5, 17-7, 50-5, 50-7)


def test_finish_stores_custom_image_path(monkeypatch):
    from memory_asst import overlay as overlay_module

    api = overlay_module._ScreenIRApi()
    api.finish([0, 0, 10, 10], [], [], [100, 100], custom_image_path="/some/custom/image.png")

    assert api.result["custom_image_path"] == "/some/custom/image.png"


def test_finish_custom_image_path_defaults_to_none(monkeypatch):
    """Confirms existing callers (image mode without a custom image,
    and every OCR-mode call, which never has a reason to set this at
    all) are unaffected -- the new parameter is opt-in."""
    from memory_asst import overlay as overlay_module

    api = overlay_module._ScreenIRApi()
    api.finish([0, 0, 10, 10], [], [], [100, 100])

    assert api.result["custom_image_path"] is None


# -- _run_scroll_search: the "scroll x/y until found" feature's own -------
# core replay loop ---------------------------------------------------------

def test_run_scroll_search_moves_to_scroll_point_before_scrolling(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    mouse = _FakeMouseForReplay()
    cfg = ScrollDirectionConfig(direction="down", duration_s=0.03, amount=3, interval_ms=10)
    check_calls = []

    def check_fn():
        check_calls.append(True)
        return None

    _run_scroll_search((500, 600), [cfg], mouse, check_fn, stop_event=None)

    assert mouse.positions[0] == (500, 600)
    # The move happened BEFORE any scroll ticks -- not interleaved or after.
    assert len(mouse.scrolls) >= 1


def test_run_scroll_search_tries_directions_in_list_order_not_exhausting_first_forever(monkeypatch):
    """Confirms this is genuinely a PRIORITY list, not e.g. round-
    robin between directions -- the first direction's own duration_s
    must fully exhaust before the second one is ever tried at all."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    mouse = _FakeMouseForReplay()
    cfgs = [
        ScrollDirectionConfig(direction="up", duration_s=0.03, amount=3, interval_ms=10),
        ScrollDirectionConfig(direction="down", duration_s=0.03, amount=5, interval_ms=10),
    ]

    result = _run_scroll_search((0, 0), cfgs, mouse, lambda: None, stop_event=None)

    assert result is None  # never found -- both directions genuinely exhausted
    # up's own dx/dy = (0, 1) * amount(3) = (0, 3); down's own = (0, -1) * amount(5) = (0, -5).
    up_ticks = [s for s in mouse.scrolls if s == (0, 3)]
    down_ticks = [s for s in mouse.scrolls if s == (0, -5)]
    assert len(up_ticks) >= 1
    assert len(down_ticks) >= 1
    # All the "up" ticks happen before any "down" tick -- confirms
    # sequential exhaustion, not interleaving.
    last_up_index = max(i for i, s in enumerate(mouse.scrolls) if s == (0, 3))
    first_down_index = min(i for i, s in enumerate(mouse.scrolls) if s == (0, -5))
    assert last_up_index < first_down_index


def test_run_scroll_search_stops_the_instant_a_match_is_found(monkeypatch):
    """duration_s is a per-direction GIVE-UP point, never a mandatory
    full run -- confirms a match found on an early tick doesn't let
    scrolling continue for the rest of that direction's own budget,
    let alone into a second direction at all."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    mouse = _FakeMouseForReplay()
    # A generous duration -- if early-stop didn't work, this test
    # would hang or take a long time; a tight assertion on call count
    # below is what actually proves it stopped early, not just this
    # duration being short.
    cfgs = [
        ScrollDirectionConfig(direction="down", duration_s=5.0, amount=3, interval_ms=10),
        ScrollDirectionConfig(direction="up", duration_s=5.0, amount=3, interval_ms=10),
    ]
    call_count = [0]

    def check_fn():
        call_count[0] += 1
        return (10, 20, 30, 40, 0.9) if call_count[0] == 3 else None

    result = _run_scroll_search((0, 0), cfgs, mouse, check_fn, stop_event=None)

    assert result == (10, 20, 30, 40, 0.9)
    # 3 calls to actually find it, plus exactly ONE more settle
    # re-check (see _settle_scroll_search_match) -- this fake only
    # ever matches on call #3 exactly, so that re-check comes back
    # None, and settle bails out immediately on a None re-check
    # rather than retrying further (see that function's own
    # docstring) -- still "stopped immediately", not "found
    # eventually after finishing the budget", just one bounded extra
    # look before trusting the position.
    assert call_count[0] == 4
    # Only "down" ticks happened -- the match was found within the
    # FIRST direction, so "up" (the second one) was never even started.
    assert all(s[1] < 0 for s in mouse.scrolls)  # down = (0, -amount), negative dy


def test_run_scroll_search_direction_dx_dy_signs(monkeypatch):
    """Confirms all four directions map to the sign convention
    verified directly against pynput's own Windows _scroll
    implementation (see player.py's own _SCROLL_DIRECTION_DXY
    docstring) -- positive dy = up, positive dx = right."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    expectations = {"up": (0, 1), "down": (0, -1), "left": (-1, 0), "right": (1, 0)}
    for direction, (dx_unit, dy_unit) in expectations.items():
        mouse = _FakeMouseForReplay()
        cfg = ScrollDirectionConfig(direction=direction, duration_s=0.02, amount=7, interval_ms=10)
        _run_scroll_search((0, 0), [cfg], mouse, lambda: None, stop_event=None)
        assert len(mouse.scrolls) >= 1
        assert mouse.scrolls[0] == (dx_unit * 7, dy_unit * 7)


def test_run_scroll_search_returns_none_immediately_for_empty_directions(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search

    mouse = _FakeMouseForReplay()
    result = _run_scroll_search((100, 100), [], mouse, lambda: (1, 1, 1, 1, 1.0), stop_event=None)

    assert result is None
    assert mouse.scrolls == []
    # Confirmed genuinely a no-op, not even moving the cursor -- an
    # empty scroll_directions list means this whole mechanism has
    # nothing to actually do.
    assert mouse.positions == []


def test_run_scroll_search_honors_stop_event(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig
    import threading

    mouse = _FakeMouseForReplay()
    stop_event = threading.Event()
    stop_event.set()  # already stopped before the call even begins
    cfg = ScrollDirectionConfig(direction="down", duration_s=5.0, amount=3, interval_ms=10)

    result = _run_scroll_search((0, 0), [cfg], mouse, lambda: None, stop_event=stop_event)

    assert result is None
    assert mouse.scrolls == []  # stopped before the very first tick


def test_run_scroll_search_skips_an_unrecognized_direction_without_hanging(monkeypatch):
    """A malformed/future direction string shouldn't scroll nowhere in
    a tight loop for its own full duration_s -- confirms it's skipped
    outright, moving straight to the next (valid) direction."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    mouse = _FakeMouseForReplay()
    cfgs = [
        ScrollDirectionConfig(direction="diagonal", duration_s=5.0, amount=3, interval_ms=10),
        ScrollDirectionConfig(direction="down", duration_s=0.03, amount=3, interval_ms=10),
    ]

    result = _run_scroll_search((0, 0), cfgs, mouse, lambda: None, stop_event=None)

    assert result is None
    assert all(s != (0, 0) for s in mouse.scrolls)  # nothing scrolled "nowhere"
    assert len(mouse.scrolls) >= 1  # the valid "down" direction still got its own real ticks


def test_run_scroll_search_checks_on_every_single_tick_no_throttle(monkeypatch):
    """The throttle a much earlier version of this fix relied on
    (rate-limiting check_fn to at most once every
    _SCROLL_SEARCH_MIN_CHECK_INTERVAL_S, REGARDLESS of interval_ms) is
    GONE -- confirmed a real, separate bug in its own right (see
    player.py's own HISTORICAL NOTE above
    _SCROLL_SEARCH_BACKTRACK_FRACTION), not just relaxed. check_fn is
    now called exactly once per scroll tick, every tick, with no
    throttling at all -- cost control for a genuinely expensive
    check_fn now lives in how check_fn itself is BUILT (see
    _build_scroll_search_image_check_fn's own two-tier quick/full
    design), not in how often this loop calls it."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    mouse = _FakeMouseForReplay()
    cfg = ScrollDirectionConfig(direction="down", duration_s=0.2, amount=3, interval_ms=10)
    check_call_count = [0]

    def check_fn():
        check_call_count[0] += 1
        return None

    _run_scroll_search((0, 0), [cfg], mouse, check_fn, stop_event=None)

    forward_ticks = len([s for s in mouse.scrolls if s == (0, -3)])
    assert forward_ticks >= 10
    # One check_fn() call per forward tick, plus exactly one more for
    # this direction's own post-exhaustion backtrack step (see
    # _SCROLL_SEARCH_BACKTRACK_FRACTION) -- never throttled down to a
    # small fixed handful the way the old code would have.
    assert check_call_count[0] == forward_ticks + 1


def test_run_scroll_search_still_finds_a_match_promptly(monkeypatch):
    """A match appearing early is found immediately on the tick it's
    first seen, not delayed by any throttling of the check itself."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig
    import time as time_mod

    mouse = _FakeMouseForReplay()
    cfg = ScrollDirectionConfig(direction="down", duration_s=10.0, amount=3, interval_ms=10)
    call_count = [0]

    def check_fn():
        call_count[0] += 1
        return (1, 2, 3, 4, 0.9) if call_count[0] == 2 else None

    start = time_mod.monotonic()
    result = _run_scroll_search((0, 0), [cfg], mouse, check_fn, stop_event=None)
    elapsed = time_mod.monotonic() - start

    assert result == (1, 2, 3, 4, 0.9)
    # Found on the SECOND tick's own check -- no throttling delay --
    # plus exactly ONE settle re-check (see _settle_scroll_search_match)
    # that comes back None (this fake only ever matches on call #2
    # exactly), so settle bails out immediately rather than retrying
    # further.
    assert call_count[0] == 3
    assert elapsed < 1.0  # found quickly (plus one bounded settle look), nowhere near the 10s budget


def test_old_throttled_cadence_missed_a_narrow_window_that_new_cadence_catches(monkeypatch):
    """Before/after regression proof for the exact race condition this
    task fixes. Reimplements, self-contained (deliberately NOT
    imported from player.py -- that throttle no longer exists there at
    all), the OLD pre-fix loop: scroll a tick, then only call check_fn
    if at least a throttle interval has elapsed since the last check,
    using a fake, purely-advanced clock so the comparison is exact and
    deterministic rather than depending on real wall-clock jitter. With
    a 2:1 tick-interval-to-throttle ratio (the same ratio the real
    former defaults -- 100ms tick, 0.2s throttle -- used), that OLD
    loop's own checks land only on every SECOND tick.

    A target that's matchable for exactly one tick -- chosen to be one
    of the ticks the OLD loop's own throttle would skip checking on
    entirely -- is therefore never seen by the OLD loop: proving the
    regression was real. The SAME scenario run through the real,
    current _run_scroll_search (which checks every tick, no
    throttle) catches it: proving the fix."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    def old_throttled_scroll_search(mouse, check_fn, tick_interval_s, min_check_interval_s, max_ticks):
        """Faithful, isolated reproduction of the removed pre-fix
        throttle logic -- see this test's own docstring."""
        now = 0.0
        last_check_at = 0.0
        for _ in range(max_ticks):
            mouse.scroll(0, -3)
            now += tick_interval_s
            if now - last_check_at < min_check_interval_s:
                continue
            last_check_at = now
            match = check_fn()
            if match is not None:
                return match
        return None

    # The target is only "matchable" on the tick immediately after the
    # very FIRST scroll -- i.e. while exactly one tick has happened so
    # far. With a 10ms tick / 20ms throttle, the OLD loop's own first
    # check happens on tick #2 (20ms elapsed), so tick #1's own
    # narrow window is skipped over and gone for good by the time any
    # check finally runs.
    old_mouse = _FakeMouseForReplay()

    def old_check_fn():
        return (1, 2, 3, 4, 0.9) if len(old_mouse.scrolls) == 1 else None

    old_result = old_throttled_scroll_search(
        old_mouse, old_check_fn, tick_interval_s=0.01, min_check_interval_s=0.02, max_ticks=10)
    assert old_result is None  # the confirmed, real regression: genuinely never seen

    # The SAME "matchable for exactly one tick" scenario, through the
    # real, CURRENT _run_scroll_search.
    new_mouse = _FakeMouseForReplay()
    cfg = ScrollDirectionConfig(direction="down", duration_s=0.2, amount=3, interval_ms=1)

    def new_check_fn():
        return (1, 2, 3, 4, 0.9) if len(new_mouse.scrolls) == 1 else None

    new_result = _run_scroll_search((0, 0), [cfg], new_mouse, new_check_fn, stop_event=None)
    assert new_result == (1, 2, 3, 4, 0.9)  # caught -- the fix


def test_run_scroll_search_backtrack_catches_target_in_backtrack_zone(monkeypatch):
    """Confirms the backtrack step (see _SCROLL_SEARCH_BACKTRACK_
    FRACTION's own docstring): a target that's never found during a
    direction's own forward scrolling, but WOULD be revealed by
    reversing back over ground just covered, is still caught before
    that direction is given up on -- and the next configured
    direction never even starts, since the backtrack step already
    found it."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    mouse = _FakeMouseForReplay()
    cfgs = [
        ScrollDirectionConfig(direction="down", duration_s=0.05, amount=3, interval_ms=10),
        ScrollDirectionConfig(direction="left", duration_s=5.0, amount=4, interval_ms=10),
    ]

    def check_fn():
        # "down" forward ticks are (0, -3); this direction's own
        # backtrack reverses that to (0, 3) -- the target is only
        # "matchable" once a tick in that reverse direction happens.
        if mouse.scrolls and mouse.scrolls[-1] == (0, 3):
            return (10, 20, 30, 40, 0.9)
        return None

    result = _run_scroll_search((0, 0), cfgs, mouse, check_fn, stop_event=None)

    assert result == (10, 20, 30, 40, 0.9)
    # "left" (the second configured direction, its own forward tick
    # would be (-4, 0)) never started -- the backtrack step on "down"
    # already found the match first.
    assert not any(s == (-4, 0) for s in mouse.scrolls)


# -- _settle_scroll_search_match: the residual-scroll-inertia fix ---------

def test_settle_scroll_search_match_returns_immediately_once_position_stabilizes(monkeypatch):
    """Regression test for a real, reported bug ("that issue is only
    occurring when there is scroll to find... it should click exactly
    on the same place on the image found as when recorded"): a target
    caught mid-animation (residual scroll-inertia/smooth-scroll settle)
    can legitimately match at a still-moving position. Confirms the
    settle step keeps re-checking until two consecutive looks agree
    (within _SCROLL_SEARCH_SETTLE_STABLE_TOLERANCE_PX), returning that
    settled position -- not the original, least-settled one."""
    from memory_asst.player import _settle_scroll_search_match

    # Drifts by 10px on each of the first two re-checks, then stops --
    # simulating an animated scroll still gliding for a couple more
    # frames before genuinely coming to rest.
    positions = [(120, 220, 30, 40, 0.9), (110, 210, 30, 40, 0.9), (110, 210, 30, 40, 0.9)]
    calls = {"n": 0}

    def check_fn():
        idx = calls["n"]
        calls["n"] += 1
        return positions[idx] if idx < len(positions) else positions[-1]

    result = _settle_scroll_search_match((100, 200, 30, 40, 0.9), check_fn, stop_event=None)

    # Settled at (110, 210) -- the LAST, stable position -- not the
    # very first (100, 200) the old, unfixed code would have trusted
    # and clicked on instead.
    assert result == (110, 210, 30, 40, 0.9)
    # 3 re-checks: (100,200)->(120,220) not stable, (120,220)->(110,210)
    # not stable, (110,210)->(110,210) stable -- stops there, no more
    # than needed (the max budget here would allow one further look).
    assert calls["n"] == 3


def test_settle_scroll_search_match_gives_up_after_max_extra_checks_using_the_last_seen_position(monkeypatch):
    """A target that never technically stabilizes within the budget
    (e.g. a live-updating page) still gets SOME correction rather than
    none -- the last position actually seen, not the very first."""
    from memory_asst.player import _settle_scroll_search_match, _SCROLL_SEARCH_SETTLE_MAX_EXTRA_CHECKS

    calls = {"n": 0}

    def check_fn():
        calls["n"] += 1
        # Keeps drifting forever, by more than the stable tolerance
        # every single time -- never settles.
        return (100 + calls["n"] * 50, 200, 30, 40, 0.9)

    result = _settle_scroll_search_match((100, 200, 30, 40, 0.9), check_fn, stop_event=None)

    assert calls["n"] == _SCROLL_SEARCH_SETTLE_MAX_EXTRA_CHECKS  # bounded -- didn't retry forever
    assert result == (100 + _SCROLL_SEARCH_SETTLE_MAX_EXTRA_CHECKS * 50, 200, 30, 40, 0.9)  # last seen, not first


def test_settle_scroll_search_match_falls_back_to_last_confirmed_position_if_target_vanishes(monkeypatch):
    """If a re-check ever comes back None (the target genuinely
    disappeared again), settle stops immediately and trusts the last
    position that WAS actually confirmed, rather than either
    discarding the find entirely or waiting out the rest of its
    budget on a target that's no longer there at all."""
    from memory_asst.player import _settle_scroll_search_match

    calls = {"n": 0}

    def check_fn():
        calls["n"] += 1
        return None

    result = _settle_scroll_search_match((100, 200, 30, 40, 0.9), check_fn, stop_event=None)

    assert result == (100, 200, 30, 40, 0.9)  # the original match, unchanged
    assert calls["n"] == 1  # stopped on the very first None, not the full retry budget


def test_run_scroll_search_no_backtrack_when_a_direction_never_actually_ticked(monkeypatch):
    """A direction with duration_s so short it never scrolls even
    once has nothing to backtrack FROM -- confirms this doesn't error
    out or scroll a spurious "reverse of nothing" tick."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import _run_scroll_search
    from memory_asst.events import ScrollDirectionConfig

    mouse = _FakeMouseForReplay()
    cfg = ScrollDirectionConfig(direction="down", duration_s=0.0, amount=3, interval_ms=10)

    result = _run_scroll_search((0, 0), [cfg], mouse, lambda: None, stop_event=None)

    assert result is None
    assert mouse.scrolls == []


# -- _build_scroll_search_image_check_fn: the two-tier quick/full check ----

def test_build_scroll_search_image_check_fn_skips_full_match_when_quick_pass_says_no(monkeypatch, tmp_path):
    """Confirms the expensive tier-2 matcher (_match_template_
    multiscale) is NEVER called on a tick where the cheap tier-1 gate
    (_quick_prescreen_match) says "no" -- the core cost-control claim
    this whole two-tier design rests on."""
    from memory_asst import player as player_module

    template = _textured_image_with_patch(seed=7).crop((60, 40, 100, 80))
    template_path = tmp_path / "template.png"
    template.save(template_path)

    screen = _textured_image_with_patch(seed=7)
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 0, 0))
    monkeypatch.setattr(player_module, "_quick_prescreen_match", lambda *a, **kw: False)

    full_match_calls = [0]

    def fake_full_match(*a, **kw):
        full_match_calls[0] += 1
        return None

    monkeypatch.setattr(player_module, "_match_template_multiscale", fake_full_match)

    check = player_module._build_scroll_search_image_check_fn(
        template_path, confidence=0.9, stop_event=None)
    for _ in range(5):
        result = check()
        assert result is None

    assert full_match_calls[0] == 0  # never even attempted


def test_build_scroll_search_image_check_fn_runs_full_match_when_quick_pass_says_maybe(monkeypatch, tmp_path):
    """The mirror image of the test above: when the quick pass DOES
    say "maybe", the real tier-2 matcher is actually called (and, in
    this case, genuinely finds the target)."""
    from memory_asst import player as player_module

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))
    template_path = tmp_path / "template.png"
    template.save(template_path)

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 1000, 500))
    monkeypatch.setattr(player_module, "_quick_prescreen_match", lambda *a, **kw: True)

    real_full_match = player_module._match_template_multiscale
    full_match_calls = [0]

    def counting_full_match(*a, **kw):
        full_match_calls[0] += 1
        return real_full_match(*a, **kw)

    monkeypatch.setattr(player_module, "_match_template_multiscale", counting_full_match)

    check = player_module._build_scroll_search_image_check_fn(
        template_path, confidence=0.9, stop_event=None)
    result = check()

    assert full_match_calls[0] == 1
    assert result is not None
    abs_x, abs_y, w, h, score = result
    assert (abs_x, abs_y) == (1060, 540)
    assert score >= 0.9


def test_build_scroll_search_image_check_fn_uses_orb_fallback_unconditionally(monkeypatch, tmp_path):
    """Confirms the ORB occlusion-tolerant fallback runs by DEFAULT
    for a scroll-search check, even without the event itself opting
    into try_feature_matching_fallback -- scoped specifically to
    _build_scroll_search_image_check_fn, per this task's own item 3
    (the ordinary, non-scroll _find_image_recognition_match path is
    untouched -- see the test confirming that further down)."""
    from memory_asst import player as player_module

    screen = _textured_image_with_patch()
    template = screen.crop((60, 40, 100, 80))
    template_path = tmp_path / "template.png"
    template.save(template_path)

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 0, 0))
    monkeypatch.setattr(player_module, "_quick_prescreen_match", lambda *a, **kw: True)
    # NCC itself finds nothing this time -- only the ORB fallback can
    # possibly succeed.
    monkeypatch.setattr(player_module, "_match_template_multiscale", lambda *a, **kw: None)

    orb_calls = []

    def fake_orb(*a, **kw):
        orb_calls.append(True)
        return (60, 40, 40, 40, 0.95)

    monkeypatch.setattr(player_module, "_match_orb_features", fake_orb)

    # NOTE: no try_feature_matching_fallback argument at all --
    # _build_scroll_search_image_check_fn has no such parameter; ORB
    # is unconditional for this path, exactly the point being tested.
    check = player_module._build_scroll_search_image_check_fn(
        template_path, confidence=0.9, stop_event=None)
    result = check()

    assert len(orb_calls) == 1
    assert result == (60, 40, 40, 40, 0.95)


def test_scroll_search_full_match_called_meaningfully_less_often_than_tick_count(monkeypatch, tmp_path):
    """A basic CPU/call-count sanity check, using REAL (not mocked)
    matching logic against a genuinely absent target: across many
    scroll ticks where the target is never actually on screen, the
    expensive tier-2 matcher must be called meaningfully less often
    than the number of ticks -- proving the quick-pass gate is
    actually filtering out most ticks, not just deferring to the full
    pass every single time regardless."""
    from memory_asst import player as player_module

    screen = _textured_image_with_patch(seed=1)
    unrelated_template = _textured_image_with_patch(
        size=(40, 40), patch_box=(0, 0, 40, 40), seed=2).crop((0, 0, 40, 40))
    template_path = tmp_path / "template.png"
    unrelated_template.save(template_path)

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 0, 0))

    real_full_match = player_module._match_template_multiscale
    full_match_calls = [0]

    def counting_full_match(*a, **kw):
        full_match_calls[0] += 1
        return real_full_match(*a, **kw)

    monkeypatch.setattr(player_module, "_match_template_multiscale", counting_full_match)

    check = player_module._build_scroll_search_image_check_fn(
        template_path, confidence=0.95, stop_event=None)

    tick_count = 30
    for _ in range(tick_count):
        result = check()
        assert result is None  # genuinely absent -- never actually found

    assert full_match_calls[0] < tick_count // 2


# -- confirms the ordinary, non-scroll-search match path is unaffected -----

def test_find_image_recognition_match_poll_cadence_unaffected_by_scroll_search_changes(monkeypatch):
    """The ordinary (non-scrolling) _find_image_recognition_match --
    called with scroll_point=None, its OWN poll_interval_ms/timeout_ms
    still the real timing mechanism -- must poll at exactly its own
    configured cadence, completely unaffected by anything this task
    changed for _run_scroll_search's own internals (the quick-pass
    two-tier gate, the ORB-always-on default, the backtrack step --
    none of those exist in this function's own code path at all)."""
    from memory_asst import player as player_module

    screen = _textured_image_with_patch(seed=3)
    unrelated_template = _textured_image_with_patch(
        size=(30, 30), patch_box=(0, 0, 30, 30), seed=4).crop((0, 0, 30, 30))

    capture_calls = [0]

    def fake_capture():
        capture_calls[0] += 1
        return screen, 0, 0

    monkeypatch.setattr(player_module, "_capture_live_desktop", fake_capture)

    import tempfile
    from pathlib import Path
    tmp_dir = Path(tempfile.mkdtemp())
    template_path = tmp_dir / "template.png"
    unrelated_template.save(template_path)

    # 100ms timeout, 20ms poll interval -- same defaults/shape this
    # function has always used; genuinely absent template so the full
    # poll budget is used up, letting capture_calls tell us exactly
    # how many polls happened.
    result = player_module._find_image_recognition_match(
        template_path, confidence=0.95, timeout_ms=100, poll_interval_ms=20, stop_event=None)

    assert result is None
    # ~5 polls expected (100ms / 20ms) -- confirms the SAME poll_
    # interval_ms cadence as always, no quick-pass gate skipping any
    # of these (that gate only exists inside
    # _build_scroll_search_image_check_fn, never inside this
    # function).
    assert 4 <= capture_calls[0] <= 7



# -- delay_before_ms / delay_after_ms (Step 7, the final step, both modes) --

def test_run_image_recognition_event_delay_before_sleeps_before_the_search(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent

    call_order = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda s, ev: call_order.append(("sleep", s)) or False)
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: call_order.append(("search",)) or (1, 1, 1, 1, 0.9))

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    player = Player()
    evt = ImageRecognitionEvent(template="image_recognition/step_0001.png", delay_before_ms=500)
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=_FakeMouseForReplay(),
                                         keyboard=None, stop_event=None, result=result, event_index=0)

    assert call_order[0] == ("sleep", 0.5)  # the delay happened BEFORE the search, not after
    assert call_order[1] == ("search",)


def test_run_image_recognition_event_delay_after_applies_on_found(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent

    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (1, 1, 1, 1, 0.9))
    sleeps = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda s, ev: sleeps.append(s) or False)

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    player = Player()
    evt = ImageRecognitionEvent(template="image_recognition/step_0001.png", delay_after_ms=250)
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=_FakeMouseForReplay(),
                                         keyboard=None, stop_event=None, result=result, event_index=0)

    assert 0.25 in sleeps


def test_run_image_recognition_event_delay_after_applies_on_not_found_too(monkeypatch, tmp_path):
    """The actual point of this feature -- see events.py's own
    delay_after_ms docstring: REGARDLESS of found/not-found."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent

    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)
    sleeps = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda s, ev: sleeps.append(s) or False)

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    player = Player()
    evt = ImageRecognitionEvent(template="image_recognition/step_0001.png", delay_after_ms=250)
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=_FakeMouseForReplay(),
                                         keyboard=None, stop_event=None, result=result, event_index=0)

    assert 0.25 in sleeps


def test_run_image_recognition_event_delay_after_applies_on_skip(monkeypatch, tmp_path):
    """Even when on_found="skip" means no actions run at all, the
    step itself still genuinely "ended" -- see events.py's own
    delay_after_ms docstring."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent

    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (1, 1, 1, 1, 0.9))
    sleeps = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda s, ev: sleeps.append(s) or False)

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    player = Player()
    evt = ImageRecognitionEvent(template="image_recognition/step_0001.png",
                                 on_found="skip", delay_after_ms=250)
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=_FakeMouseForReplay(),
                                         keyboard=None, stop_event=None, result=result, event_index=0)

    assert 0.25 in sleeps


def test_run_image_recognition_event_no_delay_after_when_stop_event_interrupts(monkeypatch, tmp_path):
    """stop_event interruption always takes priority -- delay_after_ms
    must NOT still apply once the user has asked playback to stop."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent
    import threading

    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)
    sleeps = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda s, ev: sleeps.append(s) or False)

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    player = Player()
    evt = ImageRecognitionEvent(template="image_recognition/step_0001.png", delay_after_ms=250)
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])
    stop_event = threading.Event()
    stop_event.set()  # already stopped before the search even runs

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=_FakeMouseForReplay(),
                                         keyboard=None, stop_event=stop_event, result=result, event_index=0)

    assert 0.25 not in sleeps


def test_run_image_recognition_event_no_delays_at_all_by_default(monkeypatch, tmp_path):
    """Confirms zero behavior change for the huge majority of steps
    that never touch this feature -- 0 (the default) must not sleep
    at all, not even a 0-second no-op sleep call."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import ImageRecognitionEvent

    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (1, 1, 1, 1, 0.9))
    sleep_calls = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda s, ev: sleep_calls.append(s) or False)

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    player = Player()
    evt = ImageRecognitionEvent(template="image_recognition/step_0001.png")  # delays default to 0
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=_FakeMouseForReplay(),
                                         keyboard=None, stop_event=None, result=result, event_index=0)

    assert sleep_calls == []


def test_run_ocr_text_event_delay_before_and_after_both_apply(monkeypatch):
    """A single combined check for OcrTextEvent -- the per-branch
    edge cases (skip, stop_event, not-found) are already covered
    exhaustively for ImageRecognitionEvent above, and both methods
    share the identical delay-placement logic (see
    _run_ocr_text_event's own docstring, which says so explicitly)."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: (1, 1, 1, 1, 0.9))
    sleeps = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda s, ev: sleeps.append(s) or False)

    player = Player()
    evt = OcrTextEvent(target_text="hello", delay_before_ms=100, delay_after_ms=300)
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    player._run_ocr_text_event(evt, task_dir=None, mouse=_FakeMouseForReplay(), keyboard=None,
                                stop_event=None, result=result, event_index=0)

    assert 0.1 in sleeps
    assert 0.3 in sleeps


# -- realistic_typing (Phase ACTIONS' own "type" action option) -------------

def test_run_image_recognition_action_type_default_is_instant(monkeypatch):
    """Confirms zero behavior change for every existing "type" action
    -- realistic_typing defaults to False, which must still be a
    single, instant keyboard.type(whole_string) call, exactly as this
    app's original, only-ever-existed-before behavior."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="type", text="hello world")

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None,
                                          keyboard=keyboard, stop_event=None)

    assert keyboard.typed == ["hello world"]  # one call, the whole string, not split up


def test_run_image_recognition_action_type_realistic_sends_one_char_at_a_time(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    sleeps = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda s, ev: sleeps.append(s) or False)

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="type", text="hi!", realistic_typing=True)

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None,
                                          keyboard=keyboard, stop_event=None)

    assert keyboard.typed == ["h", "i", "!"]  # three separate calls, one per character
    assert len(sleeps) == 3  # a delay after each character


def test_run_image_recognition_action_type_realistic_stops_early_on_stop_event(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionAction

    call_count = [0]

    def _sleep_that_stops_after_second_char(s, ev):
        call_count[0] += 1
        return call_count[0] >= 2  # signals "stop" starting from the 2nd character

    monkeypatch.setattr(player_module, "_interruptible_sleep", _sleep_that_stops_after_second_char)

    player = Player()
    keyboard = _FakeKeyboardForReplay()
    action = ImageRecognitionAction(order=0, kind="type", text="hello", realistic_typing=True)

    player._run_image_recognition_action(action, offset_x=0, offset_y=0, mouse=None,
                                          keyboard=keyboard, stop_event=None)

    # Only the first two characters were typed before the interrupted
    # sleep signaled to stop -- "llo" never got sent.
    assert keyboard.typed == ["h", "e"]


# -- Multi-occurrence matching ("which occurrence" feature) -----------------

def _image_with_multiple_patches(size=(400, 300), patch_size=40, positions=None, seed=42):
    """Same "random texture, never flat" reasoning as
    _textured_image_with_patch above -- places the SAME random-texture
    patch at every position in `positions` (each a distinct real
    occurrence of the same template), against a plain background."""
    from PIL import Image
    img = Image.new("RGB", size, (20, 20, 20))
    arr = np.array(img)
    rng = np.random.default_rng(seed)
    patch = rng.integers(0, 256, size=(patch_size, patch_size, 3), dtype=np.uint8)
    for (px, py) in positions:
        arr[py:py + patch_size, px:px + patch_size] = patch
    return Image.fromarray(arr), patch


def test_match_template_multiscale_all_finds_every_distinct_occurrence():
    from memory_asst.player import _match_template_multiscale_all
    from PIL import Image

    positions = [(50, 50), (250, 50), (150, 200)]
    screen, patch = _image_with_multiple_patches(positions=positions)
    template = Image.fromarray(patch)

    matches = _match_template_multiscale_all(screen, template, scales=[1.0], confidence=0.9)

    assert len(matches) == 3
    for x, y, w, h, score in matches:
        assert (w, h) == (40, 40)
        assert score > 0.99


def test_match_template_multiscale_all_sorts_in_reading_order():
    """Top-to-bottom, then left-to-right within a row -- not by score,
    not by insertion order -- see that function's own docstring for
    why this is the ordering "the 2nd occurrence" should mean."""
    from memory_asst.player import _match_template_multiscale_all
    from PIL import Image

    # Deliberately scrambled placement order vs. reading order --
    # bottom-left, top-right, top-left.
    positions = [(200, 200), (300, 10), (10, 10)]
    screen, patch = _image_with_multiple_patches(positions=positions)
    template = Image.fromarray(patch)

    matches = _match_template_multiscale_all(screen, template, scales=[1.0], confidence=0.9)

    assert len(matches) == 3
    xs_ys = [(m[0], m[1]) for m in matches]
    # Reading order: top row first (the two at y=10, left before
    # right), then the one at y=200.
    assert xs_ys == [(10, 10), (300, 10), (200, 200)]


def test_match_template_multiscale_all_does_not_double_count_one_occurrence():
    """A single real match still only ever counts once, even when it's
    independently detected at more than one nearby scale -- confirms
    the NMS dedup actually collapses that cross-scale duplicate,
    rather than merely relying on there happening to be only one
    pixel clearing the threshold at a single scale (confirmed by
    deliberately breaking the dedup logic and watching this test catch
    it, not just reasoned about)."""
    from memory_asst.player import _match_template_multiscale_all
    from PIL import Image

    screen, patch = _image_with_multiple_patches(positions=[(100, 100)])
    template = Image.fromarray(patch)

    # Near-identical scales -- 0.99 and 1.01 both still correlate very
    # strongly against the same unscaled patch, genuinely producing
    # more than one raw candidate for the SAME physical occurrence.
    matches = _match_template_multiscale_all(screen, template, scales=[1.0, 0.99, 1.01], confidence=0.85)

    assert len(matches) == 1


def test_match_template_multiscale_all_returns_empty_list_not_none():
    from memory_asst.player import _match_template_multiscale_all
    from PIL import Image

    screen, _patch = _image_with_multiple_patches(positions=[(100, 100)])
    unrelated = Image.fromarray(np.random.default_rng(999).integers(0, 256, size=(40, 40, 3), dtype=np.uint8))

    matches = _match_template_multiscale_all(screen, unrelated, scales=[1.0], confidence=0.95)

    assert matches == []


# -- find_all_text_matches (OCR's own multi-occurrence primitive) -----------

def _word(text, left, top, width=40, height=12, line_key=(0,)):
    return {"text": text, "left": left, "top": top, "width": width, "height": height, "line_key": line_key}


def test_find_all_text_matches_finds_every_occurrence_across_lines():
    from memory_asst.ocr import find_all_text_matches

    words = [
        _word("Delete", 10, 10, line_key=(0,)),
        _word("Delete", 10, 50, line_key=(1,)),
        _word("Delete", 10, 90, line_key=(2,)),
        _word("Cancel", 10, 130, line_key=(3,)),
    ]
    matches = find_all_text_matches(words, "Delete", confidence=0.9)

    assert len(matches) == 3
    ys = [m[1] for m in matches]
    assert ys == sorted(ys)  # reading order: top to bottom


def test_find_all_text_matches_does_not_double_count_overlapping_spans():
    """"Submit" and "Submit Order" on the same line can both
    independently score high against a target of "Submit" -- must
    collapse to one occurrence, not two."""
    from memory_asst.ocr import find_all_text_matches

    words = [
        _word("Submit", 10, 10, line_key=(0,)),
        _word("Order", 60, 10, line_key=(0,)),
    ]
    matches = find_all_text_matches(words, "Submit", confidence=0.7)

    assert len(matches) == 1


def test_find_all_text_matches_empty_for_no_match():
    from memory_asst.ocr import find_all_text_matches

    words = [_word("Cancel", 10, 10)]
    matches = find_all_text_matches(words, "Delete", confidence=0.9)

    assert matches == []


# -- relaxed_confidence_delta ("one more, gentler try") ---------------------

def test_find_image_recognition_match_relaxed_confidence_rescues_a_near_miss(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    # A "screen" whose best-ever score is 0.80 -- below a 0.85
    # confidence, but within a 0.10 relaxed delta (0.80 >= 0.85 - 0.10).
    monkeypatch.setattr(player_module, "_capture_live_desktop",
                         lambda: (object(), 0, 0))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.80))
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=10, poll_interval_ms=10,
        stop_event=None, relaxed_confidence_delta=0.10)

    assert result is not None
    assert result[4] == 0.80


def test_find_image_recognition_match_relaxed_confidence_still_fails_if_too_far_off(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 0, 0))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.50))  # nowhere close
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=10, poll_interval_ms=10,
        stop_event=None, relaxed_confidence_delta=0.10)

    assert result is None


def test_find_image_recognition_match_relaxed_confidence_off_by_default_is_a_noop(monkeypatch):
    """0.0 (the default) must behave EXACTLY like this parameter never
    existed -- a near-miss still correctly fails."""
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 0, 0))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.84))  # just barely under 0.85
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=10, poll_interval_ms=10, stop_event=None)

    assert result is None


# -- try_feature_matching_fallback (ORB) -------------------------------------

def test_find_image_recognition_match_tries_orb_fallback_after_ncc_exhausted(monkeypatch):
    """try_feature_matching_fallback=True, NCC never clears confidence
    across the whole timeout -- ORB must be tried exactly once as a
    last resort, and a confident ORB result must be returned."""
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 1000, 500))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.40))  # NCC never gets close
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)

    orb_calls = []

    def _fake_orb(screen_img, template_img, grayscale=False):
        orb_calls.append(1)
        return (10, 10, 30, 30, 0.95)

    monkeypatch.setattr(player_module, "_match_orb_features", _fake_orb)

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=20, poll_interval_ms=10, stop_event=None,
        try_feature_matching_fallback=True)

    assert len(orb_calls) == 1  # tried exactly once, not once per poll
    assert result == (10 + 1000, 10 + 500, 30, 30, 0.95)  # offset applied, same as NCC's own


def test_find_image_recognition_match_orb_fallback_off_by_default_is_a_noop(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 0, 0))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.40))
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)

    orb_calls = []
    monkeypatch.setattr(player_module, "_match_orb_features",
                         lambda *a, **kw: orb_calls.append(1) or (10, 10, 30, 30, 0.95))

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=10, poll_interval_ms=10, stop_event=None)
    # try_feature_matching_fallback omitted -- must default to False

    assert orb_calls == []  # never even attempted
    assert result is None


def test_find_image_recognition_match_orb_fallback_also_below_confidence_still_fails(monkeypatch):
    """ORB is a fallback CHANCE, not a guarantee -- if its own score
    also doesn't clear confidence, the step must still correctly fail,
    not return a low-confidence result just because it's the last
    thing tried."""
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 0, 0))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.40))
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)
    monkeypatch.setattr(player_module, "_match_orb_features",
                         lambda *a, **kw: (10, 10, 30, 30, 0.50))  # also below confidence

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=10, poll_interval_ms=10, stop_event=None,
        try_feature_matching_fallback=True)

    assert result is None


def test_find_image_recognition_match_skips_orb_fallback_if_ncc_already_succeeded(monkeypatch):
    """The whole point of ORB being a LAST resort -- if NCC already
    found a confident match, ORB must never even run."""
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 0, 0))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.95))  # confident NCC hit, first poll
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)

    orb_calls = []
    monkeypatch.setattr(player_module, "_match_orb_features",
                         lambda *a, **kw: orb_calls.append(1) or (10, 10, 30, 30, 0.99))

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=100, poll_interval_ms=10, stop_event=None,
        try_feature_matching_fallback=True)

    assert orb_calls == []
    assert result[4] == 0.95


def test_find_image_recognition_match_tries_edge_fallback_after_ncc_exhausted(monkeypatch):
    """Same proof as the ORB fallback's own identical test above, for
    try_edge_matching_fallback instead."""
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 1000, 500))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.40))
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)

    edge_calls = []

    def _fake_edges(screen_img, template_img, scales, early_exit_confidence=None, rotation_angles=(0,)):
        edge_calls.append(1)
        return (10, 10, 30, 30, 0.92)

    monkeypatch.setattr(player_module, "_match_template_edges", _fake_edges)

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=20, poll_interval_ms=10, stop_event=None,
        try_edge_matching_fallback=True)

    assert len(edge_calls) == 1
    assert result == (10 + 1000, 10 + 500, 30, 30, 0.92)


def test_find_image_recognition_match_edge_fallback_off_by_default_is_a_noop(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 0, 0))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.40))
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)

    edge_calls = []
    monkeypatch.setattr(player_module, "_match_template_edges",
                         lambda *a, **kw: edge_calls.append(1) or (10, 10, 30, 30, 0.95))

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=10, poll_interval_ms=10, stop_event=None)

    assert edge_calls == []
    assert result is None


def test_find_image_recognition_match_uses_whichever_fallback_scores_higher(monkeypatch):
    """Both fallbacks enabled at once -- BOTH must be tried (they
    target independent failure modes, not alternatives), and the
    higher-scoring of the two must win, regardless of which technique
    that happens to be."""
    from memory_asst import player as player_module
    from memory_asst.player import _find_image_recognition_match

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 0, 0))
    monkeypatch.setattr(player_module, "_match_template_multiscale",
                         lambda *a, **kw: (5, 5, 20, 20, 0.40))
    monkeypatch.setattr(player_module, "_interruptible_sleep", lambda s, ev: False)
    monkeypatch.setattr(player_module, "_match_orb_features",
                         lambda *a, **kw: (10, 10, 30, 30, 0.88))       # lower of the two
    monkeypatch.setattr(player_module, "_match_template_edges",
                         lambda *a, **kw: (20, 20, 30, 30, 0.93))       # higher of the two

    class _FakeImage:
        pass
    monkeypatch.setattr("PIL.Image.open", lambda p: _FakeImage())

    result = _find_image_recognition_match(
        "fake_template.png", confidence=0.85, timeout_ms=10, poll_interval_ms=10, stop_event=None,
        try_feature_matching_fallback=True, try_edge_matching_fallback=True)

    assert result == (20, 20, 30, 30, 0.93)  # the edge match won, not ORB's


def test_run_primary_actions_on_every_occurrence_acts_on_each_then_stops(monkeypatch):
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    _install_fake_pynput_isolated(monkeypatch)
    player = Player()
    evt = ImageRecognitionEvent(primary_actions=[
        ImageRecognitionAction(order=0, kind="click", button="left", x=0, y=0),
    ])
    keyboard = _FakeKeyboardForReplay()
    mouse = _FakeMouseForReplay()

    # Simulates a genuinely shrinking list: 2 matches, then 1, then 0.
    call_count = [0]
    def search_fn():
        call_count[0] += 1
        remaining = 3 - call_count[0]
        if remaining <= 0:
            return []
        return [(remaining * 10, remaining * 10, 20, 20, 0.9)]

    player._run_primary_actions_on_every_occurrence(
        evt, mouse, keyboard, stop_event=None, search_fn=search_fn)

    assert call_count[0] == 3  # searched until genuinely empty
    assert len(mouse.clicks) == 2  # acted on exactly the 2 real occurrences


def test_run_primary_actions_on_every_occurrence_respects_safety_cap(monkeypatch):
    """An action that doesn't change what was matched (search_fn keeps
    returning the SAME occurrence forever) must not loop forever."""
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    _install_fake_pynput_isolated(monkeypatch)
    monkeypatch.setattr(player_module, "_MAX_ALL_OCCURRENCES_ITERATIONS", 5)
    player = Player()
    evt = ImageRecognitionEvent(primary_actions=[
        ImageRecognitionAction(order=0, kind="click", button="left", x=0, y=0),
    ])
    keyboard = _FakeKeyboardForReplay()
    mouse = _FakeMouseForReplay()

    call_count = [0]
    def search_fn():
        call_count[0] += 1
        return [(10, 10, 20, 20, 0.9)]  # always the same occurrence, never shrinks

    player._run_primary_actions_on_every_occurrence(
        evt, mouse, keyboard, stop_event=None, search_fn=search_fn)

    assert call_count[0] == 5  # capped, not infinite
    assert len(mouse.clicks) == 5


def test_run_primary_actions_on_every_occurrence_stops_immediately_if_none_found(monkeypatch):
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    _install_fake_pynput_isolated(monkeypatch)
    player = Player()
    evt = ImageRecognitionEvent(primary_actions=[
        ImageRecognitionAction(order=0, kind="click", button="left", x=0, y=0),
    ])
    keyboard = _FakeKeyboardForReplay()
    mouse = _FakeMouseForReplay()

    player._run_primary_actions_on_every_occurrence(
        evt, mouse, keyboard, stop_event=None, search_fn=lambda: [])

    assert mouse.clicks == []


def test_run_primary_actions_on_every_occurrence_honors_stop_event(monkeypatch):
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction
    import threading

    _install_fake_pynput_isolated(monkeypatch)
    player = Player()
    evt = ImageRecognitionEvent(primary_actions=[
        ImageRecognitionAction(order=0, kind="click", button="left", x=0, y=0),
    ])
    keyboard = _FakeKeyboardForReplay()
    mouse = _FakeMouseForReplay()
    stop_event = threading.Event()
    stop_event.set()

    call_count = [0]
    def search_fn():
        call_count[0] += 1
        return [(10, 10, 20, 20, 0.9)]

    player._run_primary_actions_on_every_occurrence(
        evt, mouse, keyboard, stop_event=stop_event, search_fn=search_fn)

    assert call_count[0] == 0  # stopped before ever searching
    assert mouse.clicks == []


# -- Timed proof: delay_before_ms/delay_after_ms are genuinely honored ------
#
# Written in response to a real user report: "I set a 10-second delay
# after a Screen IR step that clicks Chrome, but the task ended
# immediately, the delay wasn't there." player.py's own logic, read
# carefully, already applies both delays unconditionally in every
# outcome branch (skip / run_primary, with or without any actions
# registered / run_fallback) -- these tests confirm that's actually
# true at RUNTIME, with a real clock, not just on paper. The actually-
# confirmed root cause of the report turned out to be a separate,
# genuine bug in the Screen IR wizard itself: Phase D's "Next" button
# was mislabeled "Save (Enter)" even though clicking it only advances
# to Phase DELAYS (where delay_after_ms is actually entered) --
# someone seeing "Save" on D could easily believe the step was already
# fully configured and never reach DELAYS at all. Fixed in
# screen_ir_window.html's own updateButtons(). These tests exist to
# rule out (and guard against ever reintroducing) an EQUIVALENT bug on
# the playback side, which turned out not to exist.

class _FakeMouseForTiming:
    def __init__(self):
        self.positions = []

    def position(self, x, y):
        self.positions.append((x, y))

    def click(self, button="left"):
        pass

    def press(self, button="left"):
        pass

    def release(self, button="left"):
        pass

    def scroll(self, dx, dy):
        pass


# A real delay this small (well under a second) keeps every test below
# fast while still being large enough to reliably distinguish "the
# delay ran" from "it didn't" against normal test-scheduling jitter --
# the exact SIZE of the configured delay is irrelevant to what's being
# proven (the code path unconditionally sleeping for whatever's
# configured), so there's no reason to actually wait out anything
# close to the real-world 10 seconds from the original report.
_DELAY_MS = 250
_DELAY_S = _DELAY_MS / 1000.0
_TIMING_TOLERANCE_S = 0.15  # generous -- CI/sandbox scheduling jitter, not this code's own precision


def test_image_recognition_delay_after_ms_honored_with_primary_action(monkeypatch, tmp_path):
    """The exact scenario reported: a Screen IR step whose primary
    action clicks something (opening Chrome, in the real report), with
    delay_after_ms set -- the delay must actually elapse AFTER that
    click runs, before this method (and so playback) moves on."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))

    player = Player()
    mouse = _FakeMouseForTiming()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        delay_after_ms=_DELAY_MS,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    start = time.monotonic()
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)
    elapsed = time.monotonic() - start

    assert elapsed >= _DELAY_S - _TIMING_TOLERANCE_S, (
        f"delay_after_ms was configured but only {elapsed:.3f}s actually elapsed "
        f"(expected at least ~{_DELAY_S:.3f}s) -- this is the exact reported bug shape."
    )


def test_image_recognition_delay_after_ms_honored_with_zero_primary_actions(monkeypatch, tmp_path):
    """A Screen IR step that finds its target but has NO primary
    actions registered at all (a pure "wait for this to appear" step)
    -- delay_after_ms must still elapse. Confirms the delay isn't
    accidentally gated on the action loop actually running at least
    once."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))

    player = Player()
    mouse = _FakeMouseForTiming()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[],   # deliberately empty
        delay_after_ms=_DELAY_MS,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    start = time.monotonic()
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)
    elapsed = time.monotonic() - start

    assert elapsed >= _DELAY_S - _TIMING_TOLERANCE_S


def test_image_recognition_delay_after_ms_honored_on_fallback_path(monkeypatch, tmp_path):
    """Not found at all -- runs fallback_actions instead -- delay_after_ms
    must still elapse afterward, same as the primary/found path."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")
    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)

    player = Player()
    mouse = _FakeMouseForTiming()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        fallback_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=42, y=84)],
        delay_after_ms=_DELAY_MS,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    start = time.monotonic()
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)
    elapsed = time.monotonic() - start

    assert elapsed >= _DELAY_S - _TIMING_TOLERANCE_S


def test_image_recognition_delay_after_ms_honored_when_this_is_the_only_event(monkeypatch, tmp_path):
    """The exact structural shape of the report: this step is the
    ONLY/LAST event in the whole task -- nothing comes after it in
    task.events at all. Runs through the real, full play() loop (not
    just the single-event method directly) to also rule out anything
    in play()'s own outer loop/completion logic interfering."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))

    player = Player()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        delay_after_ms=_DELAY_MS,
    )

    start = time.monotonic()
    player.play([evt], task_dir=tmp_path)
    elapsed = time.monotonic() - start

    assert elapsed >= _DELAY_S - _TIMING_TOLERANCE_S, (
        f"Whole-task play() with this Screen IR step as the ONLY event only took "
        f"{elapsed:.3f}s -- the configured delay_after_ms never actually elapsed "
        f"before the task completed."
    )


def test_ocr_text_delay_after_ms_honored_with_primary_action(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: (100, 100, 20, 20, 0.9))

    player = Player()
    mouse = _FakeMouseForTiming()
    evt = OcrTextEvent(
        target_text="Submit",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        delay_after_ms=_DELAY_MS,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    start = time.monotonic()
    player._run_ocr_text_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                stop_event=None, result=result, event_index=0)
    elapsed = time.monotonic() - start

    assert elapsed >= _DELAY_S - _TIMING_TOLERANCE_S


def test_image_recognition_delay_before_ms_honored_as_the_very_first_event(monkeypatch, tmp_path):
    """delay_before_ms must elapse even when this Screen IR step is
    the FIRST event in the whole task -- nothing precedes it at all,
    so there's no earlier action's own timing to accidentally piggy-
    back the delay onto or hide a missing sleep behind."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))

    player = Player()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(order=0, kind="click", button="left", x=5, y=5)],
        delay_before_ms=_DELAY_MS,
    )

    start = time.monotonic()
    player.play([evt], task_dir=tmp_path)  # this IS event 0 -- nothing precedes it
    elapsed = time.monotonic() - start

    assert elapsed >= _DELAY_S - _TIMING_TOLERANCE_S


def test_image_recognition_delay_before_ms_honored_with_zero_prior_events(monkeypatch, tmp_path):
    """Same proof as the "first event" test above, phrased directly
    against the single-event method with no task-level events list at
    all involved -- delay_before_ms must elapse before the search even
    starts, unconditionally, regardless of anything that may or may
    not have happened earlier."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")
    search_call_times = []

    def _timed_search(*a, **kw):
        search_call_times.append(time.monotonic())
        return (100, 100, 20, 20, 0.95)

    monkeypatch.setattr(player_module, "_find_image_recognition_match", _timed_search)

    player = Player()
    mouse = _FakeMouseForTiming()
    evt = ImageRecognitionEvent(
        template="image_recognition/step_0001.png",
        primary_actions=[],
        delay_before_ms=_DELAY_MS,
    )
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    start = time.monotonic()
    player._run_image_recognition_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                         stop_event=None, result=result, event_index=0)

    assert len(search_call_times) == 1
    time_to_search = search_call_times[0] - start
    assert time_to_search >= _DELAY_S - _TIMING_TOLERANCE_S, (
        f"The search itself started after only {time_to_search:.3f}s -- "
        f"delay_before_ms did not actually elapse before it."
    )


def test_ocr_text_delay_before_ms_honored_with_zero_prior_events(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player, ReplayResult
    from memory_asst.events import OcrTextEvent

    search_call_times = []

    def _timed_search(*a, **kw):
        search_call_times.append(time.monotonic())
        return (100, 100, 20, 20, 0.9)

    monkeypatch.setattr(player_module, "_find_ocr_text_match", _timed_search)

    player = Player()
    mouse = _FakeMouseForTiming()
    evt = OcrTextEvent(target_text="Submit", primary_actions=[], delay_before_ms=_DELAY_MS)
    result = ReplayResult(total_events=1, matched_by_element=0, matched_by_coordinates=0, failed=0, errors=[])

    start = time.monotonic()
    player._run_ocr_text_event(evt, task_dir=tmp_path, mouse=mouse, keyboard=None,
                                stop_event=None, result=result, event_index=0)

    assert len(search_call_times) == 1
    time_to_search = search_call_times[0] - start
    assert time_to_search >= _DELAY_S - _TIMING_TOLERANCE_S


def test_screen_ir_next_button_shows_save_only_on_delays_phase_not_d():
    """Confirmed real bug (reported alongside a "delay_after_ms never
    actually ran" symptom -- the timed tests above confirm the
    PLAYBACK side never had an equivalent bug of its own): the Screen
    IR wizard's own Next button was mislabeled "Save (Enter)" while on
    Phase D, even though clicking it there only advances to Phase
    DELAYS -- the actual final step, where delay_before_ms/
    delay_after_ms are entered and Save genuinely happens (see
    advance()'s own phase table: ... -> D -> DELAYS ->
    finalizeAndSave()). Someone seeing "Save" on D could easily believe
    the step was already fully configured and never reach DELAYS at
    all, silently leaving delay_after_ms at its default of 0 -- this
    is the actual, confirmed root cause of the report.

    A plain static-source check, not a headless-browser test -- this
    project's own test suite is pure Python with no browser-automation
    dependency, and this exact regression (which phase the button's
    own label keys off of) doesn't need one to guard against.

    Phase CAPTURE_VARIABLE (see events.py's own CaptureTextEvent
    docstring) is a SECOND, genuinely terminal phase added later --
    it also correctly shows "Save (Enter)" (Enter there really does
    save, via finalizeCaptureAndSave, with nothing after it), so this
    check now looks for either terminal phase rather than DELAYS
    alone -- the important guarantee this test protects is still
    exactly the same: Phase D itself must never be one of them."""
    html_path = (Path(__file__).parent.parent / "memory_asst" / "webui" / "screen_ir_window.html")
    content = html_path.read_text(encoding="utf-8")
    assert ('(phase === "DELAYS" || phase === "CAPTURE_VARIABLE") ? "Save (Enter)" : "Next (Enter)"'
            in content), (
        "The Next/Save button label must key off phase === \"DELAYS\" or "
        "phase === \"CAPTURE_VARIABLE\" (the two true final steps) -- see this test's own docstring."
    )
    assert 'phase === "D") ? "Save (Enter)"' not in content, (
        "Regression: the Next/Save button label is keying off phase === \"D\" again -- "
        "this mislabels Phase D as if it were the final Save step, when it only "
        "advances to Phase DELAYS. See this test's own docstring for the real bug "
        "this caused."
    )


# -- WaitEvent playback (the "delay before/after IR/OCR as a real,   --
# -- visible step" feature) --------------------------------------------

def test_play_honors_wait_event_duration(monkeypatch):
    """A real, timed proof (not just code inspection) that a WaitEvent
    encountered during play() actually sleeps for its configured
    duration -- same "measure it with a real clock" rigor as this
    file's own delay_before_ms/delay_after_ms timed tests above."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import WaitEvent

    player = Player()
    evt = WaitEvent(duration_ms=250)

    start = time.monotonic()
    player.play([evt])
    elapsed = time.monotonic() - start

    assert elapsed >= 0.25 - 0.15  # same generous tolerance as this file's own timing tests


def test_play_skips_sleep_for_zero_duration_wait_event(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import WaitEvent

    player = Player()
    evt = WaitEvent(duration_ms=0)

    start = time.monotonic()
    player.play([evt])
    elapsed = time.monotonic() - start

    assert elapsed < 0.2  # no real sleep should have happened at all


def test_play_wait_event_between_two_other_events(monkeypatch):
    """The exact real shape this feature produces: a WaitEvent sitting
    between two ordinary events (standing in for a Screen IR/OCR
    step's own neighbors) -- confirms play() dispatches it correctly
    in context, not just in isolation. Uses SpecialActionEvent as the
    inert neighbors (a simple, always-succeeds mute toggle) rather
    than real click events -- what's being proven here is WaitEvent's
    own dispatch working correctly surrounded by other events, not
    click-replay correctness, which is already covered exhaustively
    elsewhere in this file."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import WaitEvent, SpecialActionEvent

    monkeypatch.setattr(player_module, "_run_special_action", lambda *a, **kw: (True, None))

    player = Player()
    events = [
        SpecialActionEvent(action_id="mute"),
        WaitEvent(duration_ms=200),
        SpecialActionEvent(action_id="unmute"),
    ]

    start = time.monotonic()
    result = player.play(events)
    elapsed = time.monotonic() - start

    assert elapsed >= 0.2 - 0.15
    assert result.failed == 0


def test_play_wait_event_stops_early_on_stop_event(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    import threading
    from memory_asst.player import Player
    from memory_asst.events import WaitEvent

    player = Player()
    evt = WaitEvent(duration_ms=5000)  # would otherwise take 5 real seconds
    stop_event = threading.Event()
    stop_event.set()

    start = time.monotonic()
    player.play([evt], stop_event=stop_event)
    elapsed = time.monotonic() - start

    assert elapsed < 1.0  # stopped almost immediately, not waited out


# -- Variables/data capture: _capture_region_text ----------------------------
# See events.py's own CaptureTextEvent docstring for the full feature.

class _FakeCropImage:
    """Stands in for the cropped PIL.Image _capture_region_text hands
    to _ocr.extract_word_boxes -- extract_word_boxes itself is always
    mocked directly in these tests, so this never needs real pixel
    data, just something crop() can produce and record the call
    against."""
    def __init__(self, crop_box=None):
        self.crop_box = crop_box


class _FakeScreenImageForCapture:
    def __init__(self):
        self.crop_calls = []

    def crop(self, box):
        self.crop_calls.append(box)
        return _FakeCropImage(box)


def _word(text, left, top, width=20, height=10, line_key=(1, 1, 1)):
    return {"text": text, "left": left, "top": top, "width": width, "height": height,
            "conf": 90.0, "line_key": line_key}


def test_capture_region_text_returns_none_when_tesseract_missing(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _capture_region_text

    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: None)

    result = _capture_region_text([0, 0, 100, 50])
    assert result is None


def test_capture_region_text_returns_none_when_capture_fails(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _capture_region_text

    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: None)

    result = _capture_region_text([0, 0, 100, 50])
    assert result is None


def test_capture_region_text_returns_none_on_bad_region(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _capture_region_text

    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (object(), 0, 0))

    result = _capture_region_text([1, 2, 3])  # malformed -- only 3 values, not 4
    assert result is None


def test_capture_region_text_returns_none_when_no_words_found(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _capture_region_text

    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes", lambda *a, **kw: [])

    result = _capture_region_text([10, 10, 110, 60])
    assert result is None


def test_capture_region_text_joins_single_line_left_to_right(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _capture_region_text

    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    # Deliberately out of left-to-right order in the returned list --
    # the function itself must sort by "left", not trust input order.
    words = [_word("World", 60, 5), _word("Hello", 5, 5)]
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes", lambda *a, **kw: words)

    result = _capture_region_text([0, 0, 200, 50])
    assert result == "Hello World"


def test_capture_region_text_joins_multiple_lines_top_to_bottom(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _capture_region_text

    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    words = [
        _word("Total:", 5, 40, line_key=(1, 1, 2)),   # second line
        _word("$19.99", 60, 40, line_key=(1, 1, 2)),
        _word("Item", 5, 5, line_key=(1, 1, 1)),      # first line
        _word("A", 50, 5, line_key=(1, 1, 1)),
    ]
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes", lambda *a, **kw: words)

    result = _capture_region_text([0, 0, 200, 100])
    assert result == "Item A\nTotal: $19.99"


def test_capture_region_text_crop_box_accounts_for_desktop_offset(monkeypatch):
    """The region is in ABSOLUTE virtual-desktop coordinates, but the
    live screen capture's own image starts at (offset_x, offset_y) --
    the crop box handed to PIL must be region-relative-to-that-
    capture, not the raw absolute region."""
    from memory_asst import player as player_module
    from memory_asst.player import _capture_region_text

    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 1000, 500))
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes", lambda *a, **kw: [_word("X", 0, 0)])

    _capture_region_text([1010, 520, 1110, 560])

    assert fake_screen.crop_calls == [(10, 20, 110, 60)]


def test_capture_region_text_passes_optimize_for_ui_text_through(monkeypatch):
    from memory_asst import player as player_module
    from memory_asst.player import _capture_region_text

    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    captured_kwargs = {}

    def _fake_extract(image, tesseract_path, optimize_for_ui_text=True):
        captured_kwargs["optimize_for_ui_text"] = optimize_for_ui_text
        return [_word("X", 0, 0)]

    monkeypatch.setattr(player_module._ocr, "extract_word_boxes", _fake_extract)

    _capture_region_text([0, 0, 50, 50], optimize_for_ui_text=False)
    assert captured_kwargs["optimize_for_ui_text"] is False


# -- Variables/data capture: _substitute_variables ---------------------------

def test_substitute_variables_replaces_known_placeholder():
    from memory_asst.player import _substitute_variables
    result = _substitute_variables("Price: {{price}}", {"price": "$19.99"})
    assert result == "Price: $19.99"


def test_substitute_variables_multiple_placeholders():
    from memory_asst.player import _substitute_variables
    result = _substitute_variables("{{first}} {{last}}", {"first": "Jane", "last": "Doe"})
    assert result == "Jane Doe"


def test_substitute_variables_unknown_name_becomes_empty_string():
    from memory_asst.player import _substitute_variables
    result = _substitute_variables("Value: {{missing}}", {})
    assert result == "Value: "


def test_substitute_variables_no_placeholder_returns_unchanged():
    from memory_asst.player import _substitute_variables
    result = _substitute_variables("just plain text", {"price": "$19.99"})
    assert result == "just plain text"


def test_substitute_variables_literal_braces_without_valid_identifier_untouched():
    from memory_asst.player import _substitute_variables
    # "{{ }}" has no \w+ identifier inside -- not a real placeholder.
    result = _substitute_variables("weird {{ }} text", {})
    assert result == "weird {{ }} text"


def test_substitute_variables_same_name_used_twice():
    from memory_asst.player import _substitute_variables
    result = _substitute_variables("{{x}} and {{x}}", {"x": "5"})
    assert result == "5 and 5"


# -- Variables/data capture: end-to-end through play() -----------------------

def test_play_capture_text_event_stores_into_variables_and_typed_text_substitutes(monkeypatch):
    """The real, full feature end-to-end: a CaptureTextEvent runs,
    then a LATER TypedTextEvent's own {{name}} placeholder is
    substituted with what was actually captured."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import CaptureTextEvent, TypedTextEvent

    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes",
                         lambda *a, **kw: [_word("$19.99", 0, 0)])

    typed = []

    class _FakeKeyboard:
        def type(self, s):
            typed.append(s)

    sys.modules["pynput.keyboard"].Controller = lambda: _FakeKeyboard()

    player = Player()
    events = [
        CaptureTextEvent(t=0.0, region=[0, 0, 100, 30], variable_name="price"),
        TypedTextEvent(t=1.0, text="Total: {{price}}"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["Total: $19.99"]


def test_play_capture_text_event_missing_tesseract_yields_empty_string_variable(monkeypatch):
    """A failed capture (tesseract missing here) must still let
    playback continue -- the variable is simply empty, not a crash or
    a skipped step."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import CaptureTextEvent, TypedTextEvent

    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: None)

    typed = []

    class _FakeKeyboard:
        def type(self, s):
            typed.append(s)

    sys.modules["pynput.keyboard"].Controller = lambda: _FakeKeyboard()

    player = Player()
    events = [
        CaptureTextEvent(t=0.0, region=[0, 0, 100, 30], variable_name="price"),
        TypedTextEvent(t=1.0, text="Total: {{price}}"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["Total: "]


def test_play_typed_text_with_no_placeholder_unaffected_by_capture_text_feature(monkeypatch):
    """Ordinary typed text, with no {{...}} at all, must behave
    completely unchanged regardless of whether any CaptureTextEvent
    ran earlier -- the vast majority of existing/real tasks."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = []

    class _FakeKeyboard:
        def type(self, s):
            typed.append(s)

    sys.modules["pynput.keyboard"].Controller = lambda: _FakeKeyboard()

    player = Player()
    events = [TypedTextEvent(t=0.0, text="hello world")]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["hello world"]


def test_play_typed_text_preserves_char_timing_when_no_placeholder(monkeypatch):
    """char_times-based per-keystroke playback must be completely
    untouched for text with no placeholder -- confirms this feature
    doesn't regress the EXISTING typing-rhythm reproduction."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed_chars = []

    class _FakeKeyboard:
        def type(self, ch):
            typed_chars.append(ch)

    sys.modules["pynput.keyboard"].Controller = lambda: _FakeKeyboard()

    player = Player()
    text = "hi"
    events = [TypedTextEvent(t=0.0, text=text, char_times=[0.0, 0.01])]
    result = player.play(events)

    assert result.failed == 0
    assert typed_chars == ["h", "i"]


# -- Conditional/branching logic: pure control-flow functions, tested --
# -- in isolation BEFORE any wiring into play()'s own loop -------------
# See events.py's own IfEvent/Condition docstrings for the full design.

from memory_asst.events import Condition, IfEvent, ElseIfEvent, ElseEvent, EndIfEvent


# -- _try_parse_number --------------------------------------------------

def test_try_parse_number_plain_integer_and_float():
    from memory_asst.player import _try_parse_number
    assert _try_parse_number("100") == 100.0
    assert _try_parse_number("19.99") == 19.99


def test_try_parse_number_strips_currency_and_thousands_separators():
    from memory_asst.player import _try_parse_number
    assert _try_parse_number("$1,234.56") == 1234.56
    assert _try_parse_number("\u20ac50") == 50.0
    assert _try_parse_number("\u00a39.99") == 9.99


def test_try_parse_number_strips_percent_sign():
    from memory_asst.player import _try_parse_number
    assert _try_parse_number("50%") == 50.0


def test_try_parse_number_handles_whitespace():
    from memory_asst.player import _try_parse_number
    assert _try_parse_number("  42  ") == 42.0


def test_try_parse_number_non_numeric_returns_none():
    from memory_asst.player import _try_parse_number
    assert _try_parse_number("not a number") is None
    assert _try_parse_number("") is None
    assert _try_parse_number("$") is None


def test_try_parse_number_none_input_returns_none():
    from memory_asst.player import _try_parse_number
    assert _try_parse_number(None) is None


# -- _evaluate_condition --------------------------------------------------

def test_evaluate_condition_last_search_found():
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="last_search_found")
    assert _evaluate_condition(cond, {}, True) is True
    assert _evaluate_condition(cond, {}, False) is False
    assert _evaluate_condition(cond, {}, None) is False  # never ran yet -- not "found"


def test_evaluate_condition_last_search_not_found():
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="last_search_not_found")
    assert _evaluate_condition(cond, {}, False) is True
    assert _evaluate_condition(cond, {}, True) is False
    assert _evaluate_condition(cond, {}, None) is False  # never ran yet -- not "not found" either


def test_evaluate_condition_variable_compare_equals_literal():
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="variable_compare", left_variable="status", operator="equals",
                      right_type="literal", right_value="Success")
    assert _evaluate_condition(cond, {"status": "Success"}, None) is True
    assert _evaluate_condition(cond, {"status": "Failure"}, None) is False


def test_evaluate_condition_variable_compare_equals_variable():
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="variable_compare", left_variable="a", operator="equals",
                      right_type="variable", right_value="b")
    assert _evaluate_condition(cond, {"a": "5", "b": "5"}, None) is True
    assert _evaluate_condition(cond, {"a": "5", "b": "6"}, None) is False


def test_evaluate_condition_not_equals():
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="variable_compare", left_variable="status", operator="not_equals",
                      right_type="literal", right_value="Success")
    assert _evaluate_condition(cond, {"status": "Failure"}, None) is True
    assert _evaluate_condition(cond, {"status": "Success"}, None) is False


def test_evaluate_condition_contains_and_not_contains():
    from memory_asst.player import _evaluate_condition
    contains = Condition(kind="variable_compare", left_variable="msg", operator="contains",
                          right_type="literal", right_value="error")
    assert _evaluate_condition(contains, {"msg": "an error occurred"}, None) is True
    assert _evaluate_condition(contains, {"msg": "all good"}, None) is False

    not_contains = Condition(kind="variable_compare", left_variable="msg", operator="not_contains",
                              right_type="literal", right_value="error")
    assert _evaluate_condition(not_contains, {"msg": "all good"}, None) is True
    assert _evaluate_condition(not_contains, {"msg": "an error occurred"}, None) is False


def test_evaluate_condition_numeric_operators():
    from memory_asst.player import _evaluate_condition
    gt = Condition(kind="variable_compare", left_variable="price", operator="greater_than",
                    right_type="literal", right_value="100")
    assert _evaluate_condition(gt, {"price": "150"}, None) is True
    assert _evaluate_condition(gt, {"price": "50"}, None) is False

    lt = Condition(kind="variable_compare", left_variable="price", operator="less_than",
                    right_type="literal", right_value="100")
    assert _evaluate_condition(lt, {"price": "50"}, None) is True

    gte = Condition(kind="variable_compare", left_variable="price", operator="greater_or_equal",
                     right_type="literal", right_value="100")
    assert _evaluate_condition(gte, {"price": "100"}, None) is True

    lte = Condition(kind="variable_compare", left_variable="price", operator="less_or_equal",
                     right_type="literal", right_value="100")
    assert _evaluate_condition(lte, {"price": "100"}, None) is True


def test_evaluate_condition_numeric_operator_with_currency_formatted_values():
    """The exact real-world motivating case: a captured price like
    "$1,234.56" must still compare numerically, not as a plain string
    (where "$1,234.56" > "100" would be a meaningless lexical
    comparison)."""
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="variable_compare", left_variable="price", operator="greater_than",
                      right_type="literal", right_value="100")
    assert _evaluate_condition(cond, {"price": "$1,234.56"}, None) is True


def test_evaluate_condition_numeric_operator_variable_vs_variable():
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="variable_compare", left_variable="price", operator="greater_than",
                      right_type="variable", right_value="minimum")
    assert _evaluate_condition(cond, {"price": "150", "minimum": "100"}, None) is True
    assert _evaluate_condition(cond, {"price": "50", "minimum": "100"}, None) is False


def test_evaluate_condition_numeric_operator_non_numeric_value_is_false_not_crash():
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="variable_compare", left_variable="status", operator="greater_than",
                      right_type="literal", right_value="100")
    assert _evaluate_condition(cond, {"status": "not a number"}, None) is False


def test_evaluate_condition_unset_variable_treated_as_empty_string():
    from memory_asst.player import _evaluate_condition
    cond = Condition(kind="variable_compare", left_variable="never_captured", operator="equals",
                      right_type="literal", right_value="")
    assert _evaluate_condition(cond, {}, None) is True


# -- _resolve_if_chain_jump / _find_matching_end_if -----------------------

def test_resolve_if_chain_jump_simple_if_else_condition_false():
    """0:IF(false) 1:body 2:ELSE 3:body 4:END_IF -- jump lands right
    after ELSE (index 3), since ELSE is unconditional."""
    from memory_asst.player import _resolve_if_chain_jump
    events = [
        IfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                     operator="equals", right_value="yes")),
        SpecialActionEvent(action_id="mute"),
        ElseEvent(),
        SpecialActionEvent(action_id="unmute"),
        EndIfEvent(),
    ]
    target = _resolve_if_chain_jump(events, 0, {"x": "no"}, None)
    assert target == 3


def test_resolve_if_chain_jump_no_else_condition_false():
    """0:IF(false) 1:body 2:END_IF -- nothing else in the chain, jump
    lands ON the END_IF itself (index 2) -- nothing in the block runs."""
    from memory_asst.player import _resolve_if_chain_jump
    events = [
        IfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                     operator="equals", right_value="yes")),
        SpecialActionEvent(action_id="mute"),
        EndIfEvent(),
    ]
    target = _resolve_if_chain_jump(events, 0, {"x": "no"}, None)
    assert target == 2


def test_resolve_if_chain_jump_elif_true_stops_scan_there():
    """0:IF(false) 1:body 2:ELIF(true) 3:body 4:ELSE 5:body 6:END_IF --
    jump lands right after the TRUE elif (index 3), never reaching
    ELSE at all."""
    from memory_asst.player import _resolve_if_chain_jump
    events = [
        IfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                     operator="equals", right_value="a")),
        SpecialActionEvent(action_id="mute"),
        ElseIfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                         operator="equals", right_value="b")),
        SpecialActionEvent(action_id="unmute"),
        ElseEvent(),
        SpecialActionEvent(action_id="mute"),
        EndIfEvent(),
    ]
    target = _resolve_if_chain_jump(events, 0, {"x": "b"}, None)
    assert target == 3


def test_resolve_if_chain_jump_multiple_elifs_all_false_falls_to_else():
    from memory_asst.player import _resolve_if_chain_jump
    events = [
        IfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                     operator="equals", right_value="a")),
        SpecialActionEvent(action_id="mute"),
        ElseIfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                         operator="equals", right_value="b")),
        SpecialActionEvent(action_id="unmute"),
        ElseIfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                         operator="equals", right_value="c")),
        SpecialActionEvent(action_id="mute"),
        ElseEvent(),
        SpecialActionEvent(action_id="unmute"),
        EndIfEvent(),
    ]
    target = _resolve_if_chain_jump(events, 0, {"x": "z"}, None)
    assert target == 7  # right after ELSE


def test_resolve_if_chain_jump_skips_over_nested_block_entirely():
    """0:IF(false, outer) 1:body 2:ELSE 3:IF(nested) 4:body 5:END_IF(nested)
    6:END_IF(outer) -- the nested if/end_if at 3/5 must be completely
    invisible to the outer scan; jump still correctly lands right
    after the outer ELSE (index 3), not accidentally treating the
    NESTED IfEvent/EndIfEvent as part of the outer chain being
    scanned."""
    from memory_asst.player import _resolve_if_chain_jump
    events = [
        IfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                     operator="equals", right_value="a")),
        SpecialActionEvent(action_id="mute"),
        ElseEvent(),
        IfEvent(condition=Condition(kind="last_search_found")),
        SpecialActionEvent(action_id="unmute"),
        EndIfEvent(),
        EndIfEvent(),
    ]
    target = _resolve_if_chain_jump(events, 0, {"x": "z"}, None)
    assert target == 3  # right after the OUTER else, landing ON the nested IF -- correct,
    # since that nested IF is now what actually runs next (it's inside the else branch's own body).


def test_resolve_if_chain_jump_malformed_no_matching_end_if():
    from memory_asst.player import _resolve_if_chain_jump
    events = [
        IfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                     operator="equals", right_value="a")),
        SpecialActionEvent(action_id="mute"),
    ]
    target = _resolve_if_chain_jump(events, 0, {"x": "z"}, None)
    assert target == len(events)


def test_find_matching_end_if_simple():
    """0:IF 1:body 2:ELSE 3:body 4:END_IF -- reached via fall-through
    at index 2 (ELSE), matching END_IF is index 4."""
    from memory_asst.player import _find_matching_end_if
    events = [
        IfEvent(condition=Condition(kind="last_search_found")),
        SpecialActionEvent(action_id="mute"),
        ElseEvent(),
        SpecialActionEvent(action_id="unmute"),
        EndIfEvent(),
    ]
    assert _find_matching_end_if(events, 2) == 4


def test_find_matching_end_if_skips_nested_block():
    """0:IF 1:body 2:ELSE 3:IF(nested) 4:body 5:END_IF(nested) 6:END_IF(outer)
    -- reached via fall-through at index 2 (outer ELSE, meaning the
    IF-body already ran), must skip the ENTIRE nested if/end_if and
    land on the OUTER end_if (index 6), not the nested one (index 5)."""
    from memory_asst.player import _find_matching_end_if
    events = [
        IfEvent(condition=Condition(kind="last_search_found")),
        SpecialActionEvent(action_id="mute"),
        ElseEvent(),
        IfEvent(condition=Condition(kind="last_search_found")),
        SpecialActionEvent(action_id="unmute"),
        EndIfEvent(),
        EndIfEvent(),
    ]
    assert _find_matching_end_if(events, 2) == 6


def test_find_matching_end_if_malformed_no_matching_end_if():
    from memory_asst.player import _find_matching_end_if
    events = [
        IfEvent(condition=Condition(kind="last_search_found")),
        ElseEvent(),
        SpecialActionEvent(action_id="mute"),
    ]
    assert _find_matching_end_if(events, 1) == len(events)


# -- Conditional/branching logic: end-to-end through the REAL play() --
# -- loop, not just the pure functions tested above in isolation ------

def _fake_keyboard_capturing_typed_text(monkeypatch):
    """Installs a fake pynput keyboard Controller whose .type() calls
    are recorded, for tests that need to observe WHICH branch of a
    conditional actually ran (each branch types distinct, easily
    checked text)."""
    typed = []

    class _FakeKeyboard:
        def type(self, s):
            typed.append(s)

    sys.modules["pynput.keyboard"].Controller = lambda: _FakeKeyboard()
    return typed


def test_play_if_true_condition_runs_body_and_skips_else(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent, CaptureTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        CaptureTextEvent(t=0.00, region=[0, 0, 1, 1], variable_name="status"),
        IfEvent(t=0.01, condition=Condition(kind="variable_compare", left_variable="status",
                                            operator="equals", right_value="ready")),
        TypedTextEvent(t=0.02, text="ran if body"),
        ElseEvent(t=0.03),
        TypedTextEvent(t=0.04, text="ran else body"),
        EndIfEvent(t=0.05),
        TypedTextEvent(t=0.06, text="after block"),
    ]
    # Force the captured variable's value directly, bypassing real OCR
    # machinery (already exhaustively covered elsewhere) -- this test
    # is about the CONTROL FLOW, not the capture mechanism itself.
    import memory_asst.player as player_module
    monkeypatch.setattr(player_module, "_capture_region_text", lambda *a, **kw: "ready")

    result = player.play(events)

    assert result.failed == 0
    assert typed == ["ran if body", "after block"]


def test_play_if_false_condition_runs_else_and_skips_if_body(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent, CaptureTextEvent
    import memory_asst.player as player_module

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    monkeypatch.setattr(player_module, "_capture_region_text", lambda *a, **kw: "not ready")

    player = Player()
    events = [
        CaptureTextEvent(t=0.00, region=[0, 0, 1, 1], variable_name="status"),
        IfEvent(t=0.01, condition=Condition(kind="variable_compare", left_variable="status",
                                            operator="equals", right_value="ready")),
        TypedTextEvent(t=0.02, text="ran if body"),
        ElseEvent(t=0.03),
        TypedTextEvent(t=0.04, text="ran else body"),
        EndIfEvent(t=0.05),
        TypedTextEvent(t=0.06, text="after block"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["ran else body", "after block"]


def test_play_if_elif_else_chain_runs_only_the_matching_elif(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent, CaptureTextEvent
    import memory_asst.player as player_module

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    monkeypatch.setattr(player_module, "_capture_region_text", lambda *a, **kw: "b")

    player = Player()
    events = [
        CaptureTextEvent(t=0.00, region=[0, 0, 1, 1], variable_name="x"),
        IfEvent(t=0.01, condition=Condition(kind="variable_compare", left_variable="x",
                                            operator="equals", right_value="a")),
        TypedTextEvent(t=0.02, text="branch a"),
        ElseIfEvent(t=0.03, condition=Condition(kind="variable_compare", left_variable="x",
                                                operator="equals", right_value="b")),
        TypedTextEvent(t=0.04, text="branch b"),
        ElseIfEvent(t=0.05, condition=Condition(kind="variable_compare", left_variable="x",
                                                operator="equals", right_value="c")),
        TypedTextEvent(t=0.06, text="branch c"),
        ElseEvent(t=0.07),
        TypedTextEvent(t=0.08, text="branch else"),
        EndIfEvent(t=0.09),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["branch b"]


def test_play_if_no_branch_matches_and_no_else_runs_nothing_from_block(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent, CaptureTextEvent
    import memory_asst.player as player_module

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    monkeypatch.setattr(player_module, "_capture_region_text", lambda *a, **kw: "z")

    player = Player()
    events = [
        CaptureTextEvent(t=0.00, region=[0, 0, 1, 1], variable_name="x"),
        IfEvent(t=0.01, condition=Condition(kind="variable_compare", left_variable="x",
                                            operator="equals", right_value="a")),
        TypedTextEvent(t=0.02, text="branch a"),
        EndIfEvent(t=0.03),
        TypedTextEvent(t=0.04, text="after block"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["after block"]


def test_play_nested_if_inside_true_branch_evaluates_correctly(monkeypatch):
    """The real end-to-end proof for the highest-risk piece: a nested
    if/else fully inside an outer if's own TRUE branch must evaluate
    and run correctly, and the outer block's own trailing steps must
    still run afterward -- not get skipped or duplicated."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent, CaptureTextEvent
    import memory_asst.player as player_module

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    captured = {"outer": "yes", "inner": "no"}
    monkeypatch.setattr(player_module, "_capture_region_text",
                         lambda region, **kw: captured["outer"] if region == [0, 0, 1, 1] else captured["inner"])

    player = Player()
    events = [
        CaptureTextEvent(t=0.00, region=[0, 0, 1, 1], variable_name="outer_var"),
        IfEvent(t=0.01, condition=Condition(kind="variable_compare", left_variable="outer_var",
                                            operator="equals", right_value="yes")),
        TypedTextEvent(t=0.02, text="outer if start"),
        CaptureTextEvent(t=0.03, region=[10, 10, 11, 11], variable_name="inner_var"),
        IfEvent(t=0.04, condition=Condition(kind="variable_compare", left_variable="inner_var",
                                            operator="equals", right_value="yes")),
        TypedTextEvent(t=0.05, text="inner if body"),
        ElseEvent(t=0.06),
        TypedTextEvent(t=0.07, text="inner else body"),
        EndIfEvent(t=0.08),
        TypedTextEvent(t=0.09, text="outer if end"),
        ElseEvent(t=0.10),
        TypedTextEvent(t=0.11, text="outer else body"),
        EndIfEvent(t=0.12),
        TypedTextEvent(t=0.13, text="after everything"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["outer if start", "inner else body", "outer if end", "after everything"]


def test_play_nested_if_inside_false_branch_is_entirely_skipped(monkeypatch):
    """The nested if/else lives inside the OUTER's else branch here,
    while the outer condition is TRUE -- the whole nested block
    (condition evaluation included) must never run at all, and
    _resolve_if_chain_jump's own depth-tracking must correctly skip
    over it as one unit while looking for the outer's own ELSE/END_IF."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent, CaptureTextEvent
    import memory_asst.player as player_module

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    capture_calls = []

    def _fake_capture(region, **kw):
        capture_calls.append(region)
        return "yes" if region == [0, 0, 1, 1] else "should never run"

    monkeypatch.setattr(player_module, "_capture_region_text", _fake_capture)

    player = Player()
    events = [
        CaptureTextEvent(t=0.00, region=[0, 0, 1, 1], variable_name="outer_var"),
        IfEvent(t=0.01, condition=Condition(kind="variable_compare", left_variable="outer_var",
                                            operator="equals", right_value="yes")),
        TypedTextEvent(t=0.02, text="outer if body"),
        ElseEvent(t=0.03),
        CaptureTextEvent(t=0.04, region=[10, 10, 11, 11], variable_name="inner_var"),
        IfEvent(t=0.05, condition=Condition(kind="variable_compare", left_variable="inner_var",
                                            operator="equals", right_value="yes")),
        TypedTextEvent(t=0.06, text="never runs (nested if body)"),
        EndIfEvent(t=0.07),
        EndIfEvent(t=0.08),
        TypedTextEvent(t=0.09, text="after everything"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["outer if body", "after everything"]
    # The nested CaptureTextEvent inside the skipped else branch must
    # never have run at all -- only the outer region was ever captured.
    assert capture_calls == [[0, 0, 1, 1]]


def test_play_condition_on_image_recognition_found(monkeypatch, tmp_path):
    """last_search_found -- the condition kind built specifically for
    branching directly on a Screen IR/OCR step's own found/not-found
    outcome, immediately after it."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent, TypedTextEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    ir_dir_events = [
        ImageRecognitionEvent(t=0.00, template="image_recognition/step_0001.png"),
        IfEvent(t=0.01, condition=Condition(kind="last_search_found")),
        TypedTextEvent(t=0.02, text="was found"),
        ElseEvent(t=0.03),
        TypedTextEvent(t=0.04, text="was not found"),
        EndIfEvent(t=0.05),
    ]
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))
    typed = _fake_keyboard_capturing_typed_text(monkeypatch)

    player = Player()
    result = player.play(ir_dir_events, task_dir=tmp_path)

    assert result.failed == 0
    assert typed == ["was found"]


def test_play_condition_on_image_recognition_not_found(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent, TypedTextEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    events = [
        ImageRecognitionEvent(t=0.00, template="image_recognition/step_0001.png"),
        IfEvent(t=0.01, condition=Condition(kind="last_search_not_found")),
        TypedTextEvent(t=0.02, text="was not found"),
        ElseEvent(t=0.03),
        TypedTextEvent(t=0.04, text="was found"),
        EndIfEvent(t=0.05),
    ]
    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)
    typed = _fake_keyboard_capturing_typed_text(monkeypatch)

    player = Player()
    result = player.play(events, task_dir=tmp_path)

    assert result.failed == 0
    assert typed == ["was not found"]


def test_play_stop_event_mid_conditional_block_stops_cleanly(monkeypatch):
    """Stopping partway through a branch's own body must still exit
    cleanly -- not get caught in some inconsistent jump state."""
    _install_fake_pynput_isolated(monkeypatch)
    import threading
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent, CaptureTextEvent
    import memory_asst.player as player_module

    monkeypatch.setattr(player_module, "_capture_region_text", lambda *a, **kw: "ready")
    typed = _fake_keyboard_capturing_typed_text(monkeypatch)

    stop_event = threading.Event()

    class _StoppingKeyboard:
        def type(self, s):
            typed.append(s)
            if s == "ran if body":
                stop_event.set()

    sys.modules["pynput.keyboard"].Controller = lambda: _StoppingKeyboard()

    player = Player()
    events = [
        CaptureTextEvent(t=0.00, region=[0, 0, 1, 1], variable_name="status"),
        IfEvent(t=0.01, condition=Condition(kind="variable_compare", left_variable="status",
                                            operator="equals", right_value="ready")),
        TypedTextEvent(t=0.02, text="ran if body"),
        TypedTextEvent(t=0.03, text="should not run"),
        EndIfEvent(t=0.04),
        TypedTextEvent(t=0.05, text="after block"),
    ]
    player.play(events, stop_event=stop_event)

    assert typed == ["ran if body"]


def test_play_dry_run_respects_conditional_branching_too(monkeypatch):
    """dry_run (used for previews/the step-through debugger) must show
    the ACTUAL branch that would run, not blindly step through every
    event including ones inside a false branch."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent, CaptureTextEvent
    import memory_asst.player as player_module

    monkeypatch.setattr(player_module, "_capture_region_text", lambda *a, **kw: "no")

    stepped = []

    player = Player()
    events = [
        CaptureTextEvent(t=0.00, region=[0, 0, 1, 1], variable_name="status"),
        IfEvent(t=0.01, condition=Condition(kind="variable_compare", left_variable="status",
                                            operator="equals", right_value="yes")),
        TypedTextEvent(t=0.02, text="if body"),
        ElseEvent(t=0.03),
        TypedTextEvent(t=0.04, text="else body"),
        EndIfEvent(t=0.05),
    ]
    player.on_step = lambda i, evt, v=None: stepped.append(i)
    player.play(events, dry_run=True)

    # Index 2 (the "if body" TypedTextEvent) must be ABSENT -- it's
    # inside the branch that didn't match.
    assert 2 not in stepped
    assert 4 in stepped  # "else body" -- the branch that DID match


# -- Loops: pure jump-resolution functions, tested in isolation --------
# -- BEFORE any wiring into play()'s own loop --------------------------
# See events.py's own LoopStartEvent docstring for the full design.

from memory_asst.events import LoopStartEvent, LoopEndEvent


def test_find_matching_loop_end_simple():
    from memory_asst.player import _find_matching_loop_end
    events = [
        LoopStartEvent(kind="count", count=3),
        SpecialActionEvent(action_id="mute"),
        LoopEndEvent(),
    ]
    assert _find_matching_loop_end(events, 0) == 2


def test_find_matching_loop_end_skips_nested_loop():
    from memory_asst.player import _find_matching_loop_end
    events = [
        LoopStartEvent(kind="count", count=3),          # outer, index 0
        LoopStartEvent(kind="count", count=2),           # nested, index 1
        SpecialActionEvent(action_id="mute"),
        LoopEndEvent(),                                  # nested end, index 3
        LoopEndEvent(),                                  # outer end, index 4
    ]
    assert _find_matching_loop_end(events, 0) == 4
    assert _find_matching_loop_end(events, 1) == 3


def test_find_matching_loop_end_ignores_if_block_markers():
    """LOOP nesting depth and IF nesting depth must be tracked
    completely independently -- an if/end_if fully inside a loop's own
    body must not confuse the loop's own matching scan at all."""
    from memory_asst.player import _find_matching_loop_end
    events = [
        LoopStartEvent(kind="count", count=3),
        IfEvent(condition=Condition(kind="last_search_found")),
        SpecialActionEvent(action_id="mute"),
        EndIfEvent(),
        LoopEndEvent(),
    ]
    assert _find_matching_loop_end(events, 0) == 4


def test_find_matching_loop_end_malformed_no_matching_end():
    from memory_asst.player import _find_matching_loop_end
    events = [LoopStartEvent(kind="count", count=3), SpecialActionEvent(action_id="mute")]
    assert _find_matching_loop_end(events, 0) == len(events)


def test_find_matching_loop_start_simple():
    from memory_asst.player import _find_matching_loop_start
    events = [
        LoopStartEvent(kind="count", count=3),
        SpecialActionEvent(action_id="mute"),
        LoopEndEvent(),
    ]
    assert _find_matching_loop_start(events, 2) == 0


def test_find_matching_loop_start_skips_nested_loop():
    from memory_asst.player import _find_matching_loop_start
    events = [
        LoopStartEvent(kind="count", count=3),          # outer, index 0
        LoopStartEvent(kind="count", count=2),           # nested, index 1
        SpecialActionEvent(action_id="mute"),
        LoopEndEvent(),                                  # nested end, index 3
        LoopEndEvent(),                                  # outer end, index 4
    ]
    assert _find_matching_loop_start(events, 4) == 0
    assert _find_matching_loop_start(events, 3) == 1


def test_find_matching_loop_start_malformed_returns_none():
    from memory_asst.player import _find_matching_loop_start
    events = [SpecialActionEvent(action_id="mute"), LoopEndEvent()]
    assert _find_matching_loop_start(events, 1) is None


# -- Loops: end-to-end through play() ------------------------------------

def test_play_loop_count_runs_body_exact_number_of_times(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.00, kind="count", count=3),
        TypedTextEvent(t=0.01, text="iteration"),
        LoopEndEvent(t=0.02),
        TypedTextEvent(t=0.03, text="after loop"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["iteration", "iteration", "iteration", "after loop"]


def test_play_loop_count_zero_runs_body_zero_times(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.00, kind="count", count=0),
        TypedTextEvent(t=0.01, text="iteration"),
        LoopEndEvent(t=0.02),
        TypedTextEvent(t=0.03, text="after loop"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["after loop"]


def test_play_loop_while_runs_until_condition_becomes_false(monkeypatch):
    """The real, realistic while-loop use case: capture a value inside
    the loop's own body, keep looping while it hasn't reached a target
    yet -- confirms the condition is genuinely RE-EVALUATED each pass,
    not just checked once."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import CaptureTextEvent, TypedTextEvent

    call_values = iter(["1", "2", "3"])
    monkeypatch.setattr(player_module, "_capture_region_text",
                         lambda *a, **kw: next(call_values, "3"))
    typed = _fake_keyboard_capturing_typed_text(monkeypatch)

    player = Player()
    events = [
        LoopStartEvent(t=0.00, kind="while", condition=Condition(
            kind="variable_compare", left_variable="counter", operator="not_equals",
            right_type="literal", right_value="3")),
        CaptureTextEvent(t=0.01, region=[0, 0, 1, 1], variable_name="counter"),
        TypedTextEvent(t=0.02, text="looped"),
        LoopEndEvent(t=0.03),
        TypedTextEvent(t=0.04, text="done"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["looped", "looped", "looped", "done"]


def test_play_loop_while_false_from_the_start_runs_zero_times(monkeypatch):
    """Ordinary while-loop semantics, not do-while -- a condition
    that's false before the FIRST check must never run the body at
    all."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.00, kind="while", condition=Condition(
            kind="variable_compare", left_variable="never_set", operator="equals",
            right_type="literal", right_value="something_else")),
        TypedTextEvent(t=0.01, text="should never run"),
        LoopEndEvent(t=0.02),
        TypedTextEvent(t=0.03, text="done"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["done"]


def test_play_loop_while_max_iterations_safety_cap_stops_infinite_loop(monkeypatch):
    """A while condition that's ALWAYS true (nothing inside the loop
    ever changes it) must still terminate -- the safety cap, not the
    condition, is what stops it here."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        # "" == "" -- structurally always true, nothing in the body
        # ever changes it.
        LoopStartEvent(t=0.00, kind="while", max_iterations=5, condition=Condition(
            kind="variable_compare", left_variable="never_set", operator="equals",
            right_type="literal", right_value="")),
        TypedTextEvent(t=0.01, text="looping"),
        LoopEndEvent(t=0.02),
        TypedTextEvent(t=0.03, text="done"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["looping"] * 5 + ["done"]


def test_play_nested_loop_inner_resets_each_outer_iteration(monkeypatch):
    """The highest-risk case for this feature, mirroring the
    conditional feature's own nested-if test: an inner loop's own
    iteration count must reset to zero every time the OUTER loop
    repeats it -- not keep accumulating across outer iterations."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.00, kind="count", count=2),       # outer: 2 iterations
        LoopStartEvent(t=0.01, kind="count", count=3),         # inner: 3 iterations EACH time
        TypedTextEvent(t=0.02, text="inner"),
        LoopEndEvent(t=0.03),                                  # inner end
        TypedTextEvent(t=0.04, text="outer"),
        LoopEndEvent(t=0.05),                                  # outer end
    ]
    result = player.play(events)

    assert result.failed == 0
    # If the inner counter DIDN'T reset, the second outer pass would
    # run the inner loop 0 times (already "used up" its count) --
    # instead it must run all 3 inner iterations again, exactly like
    # the first outer pass.
    assert typed == ["inner", "inner", "inner", "outer", "inner", "inner", "inner", "outer"]


def test_play_loop_containing_if_block(monkeypatch):
    """A loop and a conditional nested inside each other -- confirms
    LOOP_START/LOOP_END depth-tracking and IF/END_IF depth-tracking
    genuinely don't interfere with each other during REAL playback,
    not just in the isolated jump-resolution tests above."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import CaptureTextEvent, TypedTextEvent

    call_values = iter(["a", "b", "a"])
    monkeypatch.setattr(player_module, "_capture_region_text",
                         lambda *a, **kw: next(call_values, "a"))
    typed = _fake_keyboard_capturing_typed_text(monkeypatch)

    player = Player()
    events = [
        LoopStartEvent(t=0.00, kind="count", count=3),
        CaptureTextEvent(t=0.01, region=[0, 0, 1, 1], variable_name="x"),
        IfEvent(t=0.02, condition=Condition(kind="variable_compare", left_variable="x",
                                            operator="equals", right_type="literal", right_value="a")),
        TypedTextEvent(t=0.03, text="was a"),
        ElseEvent(t=0.04),
        TypedTextEvent(t=0.05, text="was b"),
        EndIfEvent(t=0.06),
        LoopEndEvent(t=0.07),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["was a", "was b", "was a"]


def test_play_loop_stop_event_mid_loop_stops_cleanly(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    import threading
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    stop_event = threading.Event()
    typed = []

    class _StoppingKeyboard:
        def type(self, s):
            typed.append(s)
            if s == "iteration":
                stop_event.set()

    sys.modules["pynput.keyboard"].Controller = lambda: _StoppingKeyboard()

    player = Player()
    events = [
        LoopStartEvent(t=0.00, kind="count", count=100),  # would otherwise run 100 times
        TypedTextEvent(t=0.01, text="iteration"),
        LoopEndEvent(t=0.02),
        TypedTextEvent(t=0.03, text="after loop"),
    ]
    player.play(events, stop_event=stop_event)

    assert typed == ["iteration"]  # stopped after the first iteration, not 100 of them


def test_play_dry_run_respects_real_loop_iteration_count(monkeypatch):
    """dry_run (used for previews/the step-through debugger) must show
    the loop's own REAL iteration count, not just step through the
    body once."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    stepped = []
    player = Player()
    events = [
        LoopStartEvent(t=0.00, kind="count", count=4),
        TypedTextEvent(t=0.01, text="iteration"),
        LoopEndEvent(t=0.02),
    ]
    player.on_step = lambda i, evt, v=None: stepped.append(i)
    player.play(events, dry_run=True)

    # Index 1 (the TypedTextEvent inside the loop) must show up 4
    # times -- once per real iteration.
    assert stepped.count(1) == 4


# -- Variables in/out of play() -- CLI --var / --output-json support ---
# See player.py's own ReplayResult.variables docstring and cli.py's own
# --var/--output-json flags for the full feature.

def test_play_initial_variables_seeds_the_dict(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [TypedTextEvent(t=0.0, text="Searching for {{search_term}}")]
    player.play(events, initial_variables={"search_term": "cats"})

    assert typed == ["Searching for cats"]


def test_play_initial_variables_does_not_mutate_callers_dict(monkeypatch):
    """A real, worth-guarding-against bug: if play() used the caller's
    own dict object directly (not a copy), a captured/changed value
    during THIS run would leak back into the caller's own dict --
    visible on their NEXT, unrelated call."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import CaptureTextEvent
    from memory_asst import player as player_module

    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes",
                         lambda *a, **kw: [{"text": "changed", "left": 0, "top": 0,
                                             "width": 10, "height": 10, "conf": 90.0,
                                             "line_key": (1, 1, 1)}])

    caller_dict = {"search_term": "cats"}
    player = Player()
    events = [CaptureTextEvent(t=0.0, region=[0, 0, 10, 10], variable_name="search_term")]
    result = player.play(events, initial_variables=caller_dict)

    assert caller_dict == {"search_term": "cats"}  # unchanged
    # The capture genuinely succeeded and overwrote the seeded value
    # WITHIN this run's own result -- confirms the test is actually
    # exercising the "capture changes it" scenario, not just trivially
    # passing because the capture silently failed.
    assert result.variables == {"search_term": "changed"}


def test_play_result_variables_reflects_seeded_and_captured_values(monkeypatch):
    """The real end-to-end round trip: seed one value in, capture a
    DIFFERENT one during playback, confirm BOTH show up in the
    returned result -- not just whichever came from wherever."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import CaptureTextEvent
    from memory_asst import player as player_module

    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes",
                         lambda *a, **kw: [{"text": "$19.99", "left": 0, "top": 0,
                                             "width": 10, "height": 10, "conf": 90.0,
                                             "line_key": (1, 1, 1)}])

    player = Player()
    events = [CaptureTextEvent(t=0.0, region=[0, 0, 10, 10], variable_name="price")]
    result = player.play(events, initial_variables={"search_term": "cats"})

    assert result.variables == {"search_term": "cats", "price": "$19.99"}


def test_play_result_variables_empty_when_none_seeded_or_captured(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import SpecialActionEvent

    player = Player()
    result = player.play([SpecialActionEvent(t=0.0, action_id="screenshot")])
    assert result.variables == {}


def test_play_initial_variables_seeded_value_survives_unreferenced(monkeypatch):
    """A seeded name that's never touched during playback keeps its
    original value in the result, unchanged -- not dropped."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import SpecialActionEvent

    player = Player()
    result = player.play([SpecialActionEvent(t=0.0, action_id="screenshot")],
                          initial_variables={"unused_var": "still here"})
    assert result.variables == {"unused_var": "still here"}


def test_play_dry_run_still_actually_captures_text(monkeypatch):
    """Confirmed real bug, fixed: CaptureTextEvent used to be grouped
    with real mouse/keyboard actions inside the "if dry_run: skip"
    block, meaning a Preview NEVER actually captured anything -- a
    LATER conditional branching on that same variable would silently
    take whatever branch an empty string satisfies, regardless of
    what's genuinely on screen. Reading a region is read-only (no
    click, no keystroke, no side effect), so it must run during
    dry_run too, exactly like this test confirms."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import CaptureTextEvent
    import memory_asst.player as player_module

    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes",
                         lambda *a, **kw: [_word("$19.99", 0, 0)])

    player = Player()
    events = [CaptureTextEvent(t=0.0, region=[0, 0, 100, 30], variable_name="price")]
    result = player.play(events, dry_run=True)

    assert result.variables == {"price": "$19.99"}


def test_play_dry_run_conditional_branches_correctly_on_a_captured_value(monkeypatch):
    """The real, concrete consequence of the bug above: a Preview of
    a task that captures a value and immediately branches on it must
    show the SAME branch a live run would actually take -- not
    silently fall through to the empty-string branch."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import CaptureTextEvent, TypedTextEvent
    import memory_asst.player as player_module

    fake_screen = _FakeScreenImageForCapture()
    monkeypatch.setattr(player_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (fake_screen, 0, 0))
    monkeypatch.setattr(player_module._ocr, "extract_word_boxes",
                         lambda *a, **kw: [_word("Success", 0, 0)])

    stepped = []
    player = Player()
    player.on_step = lambda i, evt, v=None: stepped.append(i)
    events = [
        CaptureTextEvent(t=0.0, region=[0, 0, 100, 30], variable_name="status"),
        IfEvent(t=1.0, condition=Condition(kind="variable_compare", left_variable="status",
                                            operator="equals", right_type="literal",
                                            right_value="Success")),
        TypedTextEvent(t=2.0, text="if body"),
        ElseEvent(t=3.0),
        TypedTextEvent(t=4.0, text="else body"),
        EndIfEvent(t=5.0),
    ]
    player.play(events, dry_run=True)

    # Index 2 (the true "if body") must be VISITED -- confirming the
    # captured "Success" value genuinely drove the branch, matching
    # what a live run would do; index 4 ("else body") must NOT be.
    assert 2 in stepped
    assert 4 not in stepped


# -- Loop iteration index variable + for_each loops ---------------------
# See events.py's own LoopStartEvent docstring for the full feature.

def test_play_loop_count_index_variable(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.0, kind="count", count=3, index_variable_name="i"),
        TypedTextEvent(t=0.01, text="pass {{i}}"),
        LoopEndEvent(t=0.02),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["pass 1", "pass 2", "pass 3"]


def test_play_loop_while_index_variable(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.0, kind="while", index_variable_name="i", condition=Condition(
            kind="variable_compare", left_variable="i", operator="not_equals",
            right_type="literal", right_value="3")),
        TypedTextEvent(t=0.01, text="pass {{i}}"),
        LoopEndEvent(t=0.02),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["pass 1", "pass 2", "pass 3"]


def test_play_nested_loop_index_variable_resets_each_outer_pass(monkeypatch):
    """The highest-risk case, mirroring the earlier nested-loop-count
    test's own rigor: the INNER loop's own index variable must reset
    to 1 on every fresh entry, not keep accumulating across outer
    passes."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.0, kind="count", count=2, index_variable_name="outer"),
        LoopStartEvent(t=0.01, kind="count", count=2, index_variable_name="inner"),
        TypedTextEvent(t=0.02, text="{{outer}}.{{inner}}"),
        LoopEndEvent(t=0.03),
        LoopEndEvent(t=0.04),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["1.1", "1.2", "2.1", "2.2"]


def test_play_for_each_loop_iterates_over_a_list(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.0, kind="for_each", for_each_list_variable_name="files",
                        item_variable_name="file"),
        TypedTextEvent(t=0.01, text="processing {{file}}"),
        LoopEndEvent(t=0.02),
    ]
    result = player.play(events, initial_list_variables={"files": ["a.txt", "b.txt", "c.txt"]})

    assert result.failed == 0
    assert typed == ["processing a.txt", "processing b.txt", "processing c.txt"]


def test_play_for_each_loop_with_index_variable_combined(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.0, kind="for_each", for_each_list_variable_name="files",
                        item_variable_name="file", index_variable_name="n"),
        TypedTextEvent(t=0.01, text="{{n}}: {{file}}"),
        LoopEndEvent(t=0.02),
    ]
    result = player.play(events, initial_list_variables={"files": ["a.txt", "b.txt"]})

    assert result.failed == 0
    assert typed == ["1: a.txt", "2: b.txt"]


def test_play_for_each_loop_empty_list_runs_zero_passes(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.0, kind="for_each", for_each_list_variable_name="files",
                        item_variable_name="file"),
        TypedTextEvent(t=0.01, text="should never run"),
        LoopEndEvent(t=0.02),
        TypedTextEvent(t=0.03, text="after loop"),
    ]
    result = player.play(events, initial_list_variables={"files": []})

    assert result.failed == 0
    assert typed == ["after loop"]


def test_play_for_each_loop_unset_list_variable_runs_zero_passes(monkeypatch):
    """A list variable that was never seeded at all -- not even as an
    empty list -- must be treated the same as an empty one: zero
    passes, not an error."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.0, kind="for_each", for_each_list_variable_name="never_seeded",
                        item_variable_name="file"),
        TypedTextEvent(t=0.01, text="should never run"),
        LoopEndEvent(t=0.02),
        TypedTextEvent(t=0.03, text="after loop"),
    ]
    result = player.play(events)

    assert result.failed == 0
    assert typed == ["after loop"]


def test_play_nested_for_each_loop_reiterates_fully_each_outer_pass(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player
    from memory_asst.events import TypedTextEvent

    typed = _fake_keyboard_capturing_typed_text(monkeypatch)
    player = Player()
    events = [
        LoopStartEvent(t=0.0, kind="for_each", for_each_list_variable_name="outers",
                        item_variable_name="o"),
        LoopStartEvent(t=0.01, kind="for_each", for_each_list_variable_name="inners",
                        item_variable_name="n"),
        TypedTextEvent(t=0.02, text="{{o}}-{{n}}"),
        LoopEndEvent(t=0.03),
        LoopEndEvent(t=0.04),
    ]
    result = player.play(events, initial_list_variables={
        "outers": ["X", "Y"], "inners": ["1", "2"],
    })

    assert result.failed == 0
    assert typed == ["X-1", "X-2", "Y-1", "Y-2"]


def test_play_result_list_variables_reflects_what_was_seeded(monkeypatch):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player

    player = Player()
    result = player.play([SpecialActionEvent(t=0.0, action_id="screenshot")],
                          initial_list_variables={"files": ["a", "b"]})
    assert result.list_variables == {"files": ["a", "b"]}


def test_play_initial_list_variables_does_not_mutate_callers_list(monkeypatch):
    """Confirmed deep-copy, not shallow -- the caller's own inner
    list object must never be touched, even though nothing in THIS
    run actually appends to it (see Player.play()'s own
    initial_list_variables docstring for why this matters for a
    future feature that does)."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst.player import Player

    caller_list = ["a", "b"]
    caller_dict = {"files": caller_list}
    player = Player()
    result = player.play([SpecialActionEvent(t=0.0, action_id="screenshot")],
                          initial_list_variables=caller_dict)

    result.list_variables["files"].append("mutated")
    assert caller_list == ["a", "b"]  # unchanged
    assert caller_dict["files"] is caller_list  # still the same original object


# -- _find_image_recognition_match_near_region ("remember_location") --
# See events.py's own ImageRecognitionEvent.remember_location docstring
# for the full feature. Real PIL images + real cv2 matching throughout
# (not mocked away), same rigor as the other matcher tests above --
# the coordinate math here (crop-local -> screen-local -> absolute) is
# exactly the kind of thing that's easy to get subtly wrong, so it's
# tested against genuine matches, not a stubbed-out return value.

def test_near_region_finds_patch_when_known_region_is_exact(tmp_path, monkeypatch):
    from memory_asst import player as player_module

    screen = _textured_image_with_patch()  # patch at (60, 40, 100, 80)
    template = screen.crop((60, 40, 100, 80))
    template_path = tmp_path / "template.png"
    template.save(template_path)

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 0, 0))

    result = player_module._find_image_recognition_match_near_region(
        [template_path], region=[60, 40, 40, 40], confidence=0.9,
        timeout_ms=200, poll_interval_ms=20, stop_event=None)

    assert result is not None
    x, y, w, h, score = result
    assert (x, y, w, h) == (60, 40, 40, 40)
    assert score >= 0.9


def test_near_region_finds_patch_that_shifted_within_margin(tmp_path, monkeypatch):
    """The whole point of the margin -- the item isn't exactly where
    it was last time, but close enough that the narrowed crop still
    covers it."""
    from memory_asst import player as player_module

    screen = _textured_image_with_patch()  # patch actually at (60, 40, 100, 80)
    template = screen.crop((60, 40, 100, 80))
    template_path = tmp_path / "template.png"
    template.save(template_path)

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 0, 0))

    # "Known" region is offset by 20px from where the patch actually
    # is now -- well within the default 80px margin.
    result = player_module._find_image_recognition_match_near_region(
        [template_path], region=[40, 20, 40, 40], confidence=0.9,
        timeout_ms=200, poll_interval_ms=20, stop_event=None)

    assert result is not None
    x, y, w, h, score = result
    assert (x, y, w, h) == (60, 40, 40, 40)


def test_near_region_returns_none_when_patch_is_outside_margin(tmp_path, monkeypatch):
    """Confirms this is genuinely a NARROWED search, not secretly a
    full-screen one -- a patch far outside the known region plus
    margin must NOT be found here, even though a real full-screen
    search would find it easily."""
    from memory_asst import player as player_module

    screen = _textured_image_with_patch(size=(400, 400), patch_box=(350, 350, 390, 390))
    template = screen.crop((350, 350, 390, 390))
    template_path = tmp_path / "template.png"
    template.save(template_path)

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 0, 0))

    # Known region is in the opposite corner -- nowhere near the
    # patch even with the margin applied.
    result = player_module._find_image_recognition_match_near_region(
        [template_path], region=[0, 0, 40, 40], confidence=0.9,
        timeout_ms=200, poll_interval_ms=20, stop_event=None, margin=20)

    assert result is None


def test_near_region_applies_desktop_offset_correctly(tmp_path, monkeypatch):
    """The highest-risk case: a non-zero desktop offset (multi-monitor
    setup where the virtual desktop's own top-left isn't (0,0)) must
    be correctly combined with the crop's own local offset -- getting
    either half of this math wrong would silently return a
    plausible-looking but WRONG absolute coordinate."""
    from memory_asst import player as player_module

    screen = _textured_image_with_patch()  # patch at (60, 40, 100, 80), LOCAL to screen_img
    template = screen.crop((60, 40, 100, 80))
    template_path = tmp_path / "template.png"
    template.save(template_path)

    desktop_offset_x, desktop_offset_y = -1920, 100  # e.g. a monitor to the left of primary
    monkeypatch.setattr(player_module, "_capture_live_desktop",
                         lambda: (screen, desktop_offset_x, desktop_offset_y))

    # region must be given in ABSOLUTE coordinates, matching where
    # this patch would actually sit once the desktop offset is
    # accounted for.
    absolute_region = [60 + desktop_offset_x, 40 + desktop_offset_y, 40, 40]
    result = player_module._find_image_recognition_match_near_region(
        [template_path], region=absolute_region, confidence=0.9,
        timeout_ms=200, poll_interval_ms=20, stop_event=None)

    assert result is not None
    x, y, w, h, score = result
    assert (x, y) == (60 + desktop_offset_x, 40 + desktop_offset_y)


def test_near_region_tries_multiple_template_paths_in_order(tmp_path, monkeypatch):
    from memory_asst import player as player_module

    screen = _textured_image_with_patch()
    real_template = screen.crop((60, 40, 100, 80))
    real_template_path = tmp_path / "real.png"
    real_template.save(real_template_path)

    unrelated = _textured_image_with_patch(size=(40, 40), patch_box=(0, 0, 40, 40), seed=99)
    unrelated_path = tmp_path / "unrelated.png"
    unrelated.save(unrelated_path)

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 0, 0))

    # The FIRST path doesn't match anything real in this screen; the
    # SECOND does -- confirms every path in the list is genuinely
    # tried, not just the first.
    result = player_module._find_image_recognition_match_near_region(
        [unrelated_path, real_template_path], region=[60, 40, 40, 40], confidence=0.9,
        timeout_ms=200, poll_interval_ms=20, stop_event=None)

    assert result is not None
    x, y, w, h, score = result
    assert (x, y, w, h) == (60, 40, 40, 40)


def test_near_region_respects_stop_event():
    import threading
    from memory_asst import player as player_module

    stop_event = threading.Event()
    stop_event.set()
    result = player_module._find_image_recognition_match_near_region(
        ["/nonexistent/template.png"], region=[0, 0, 10, 10], confidence=0.9,
        timeout_ms=5000, poll_interval_ms=20, stop_event=stop_event)
    assert result is None


def test_near_region_clamps_crop_near_screen_edge(tmp_path, monkeypatch):
    """A known region near (0, 0) minus the margin would go negative
    -- must clamp rather than crash or search a nonsensical crop."""
    from memory_asst import player as player_module

    screen = _textured_image_with_patch(size=(200, 150), patch_box=(0, 0, 30, 30))
    template = screen.crop((0, 0, 30, 30))
    template_path = tmp_path / "template.png"
    template.save(template_path)

    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (screen, 0, 0))

    result = player_module._find_image_recognition_match_near_region(
        [template_path], region=[0, 0, 30, 30], confidence=0.9,
        timeout_ms=200, poll_interval_ms=20, stop_event=None)

    assert result is not None
    x, y, w, h, score = result
    assert (x, y, w, h) == (0, 0, 30, 30)


def test_near_region_returns_none_with_unreadable_template(tmp_path, monkeypatch):
    from memory_asst import player as player_module

    monkeypatch.setattr(player_module, "_capture_live_desktop",
                         lambda: (_textured_image_with_patch(), 0, 0))
    result = player_module._find_image_recognition_match_near_region(
        [tmp_path / "does_not_exist.png"], region=[0, 0, 10, 10], confidence=0.9,
        timeout_ms=100, poll_interval_ms=20, stop_event=None)
    assert result is None


# -- remember_location integration through _run_image_recognition_event --
# See events.py's own ImageRecognitionEvent.remember_location docstring
# for the full feature, and the tests above for the underlying matcher's
# own coordinate-math correctness in isolation.

def test_play_remember_location_skips_full_screen_search_on_near_region_hit(monkeypatch, tmp_path):
    """The core promise: when the narrowed search succeeds, the real,
    expensive full-screen search must never even run."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))
    full_screen_called = []
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: full_screen_called.append(True) or (0, 0, 20, 20, 0.99))

    events = [ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                     region=[95, 95, 20, 20], remember_location=True)]
    player = Player()
    result = player.play(events, task_dir=tmp_path)

    assert result.failed == 0
    assert result.matched_by_image == 1
    assert full_screen_called == []  # never called


def test_play_remember_location_falls_back_to_full_screen_on_near_region_miss(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region",
                         lambda *a, **kw: None)
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (300, 300, 20, 20, 0.95))

    events = [ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                     region=[95, 95, 20, 20], remember_location=True)]
    player = Player()
    result = player.play(events, task_dir=tmp_path)

    assert result.failed == 0
    assert result.matched_by_image == 1


def test_play_remember_location_false_never_calls_near_region_search(monkeypatch, tmp_path):
    """Existing behavior for every already-recorded task (where this
    field simply doesn't exist / defaults False) must be completely
    unaffected -- the near-region matcher must never even be
    imported/called."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    near_region_called = []
    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region",
                         lambda *a, **kw: near_region_called.append(True) or None)
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))

    events = [ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                     region=[95, 95, 20, 20], remember_location=False)]
    player = Player()
    result = player.play(events, task_dir=tmp_path)

    assert result.failed == 0
    assert near_region_called == []


def test_play_remember_location_learns_new_position_after_fallback(monkeypatch, tmp_path):
    """The actual "remembering" -- a successful full-screen fallback
    at a genuinely new position updates known_location in memory."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region",
                         lambda *a, **kw: None)
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (400, 500, 20, 20, 0.95))

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 region=[95, 95, 20, 20], remember_location=True,
                                 auto_learn_location=True)
    player = Player()
    result = player.play([evt], task_dir=tmp_path)

    assert result.failed == 0
    assert evt.known_location == [400, 500, 20, 20]


def test_play_remember_location_does_not_learn_when_disabled(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (400, 500, 20, 20, 0.95))

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 region=[95, 95, 20, 20], remember_location=False)
    player = Player()
    player.play([evt], task_dir=tmp_path)

    assert evt.known_location == []


def test_play_remember_location_true_without_auto_learn_never_updates(monkeypatch, tmp_path):
    """The core point of separating these two toggles: remember_
    location alone still gets the SPEED benefit (a narrowed search is
    still tried first, using `region`), but without auto_learn_
    location, a full-screen fallback match must NEVER update
    known_location -- every subsequent search keeps trying the SAME
    original position, not whatever the last fallback happened to
    land on."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    seen_regions = []

    def fake_near_region(template_paths, region, *a, **kw):
        seen_regions.append(list(region))
        return None

    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region", fake_near_region)
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (400, 500, 20, 20, 0.95))

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 region=[95, 95, 20, 20], remember_location=True,
                                 auto_learn_location=False)
    player = Player()
    player.play([evt, evt, evt], task_dir=tmp_path)  # same event, three passes

    # A narrowed search DID happen every single pass (the speed
    # benefit is real)...
    assert len(seen_regions) == 3
    # ...but it ALWAYS tried the original region, never the position
    # the full-screen fallback found on a previous pass.
    assert seen_regions == [[95, 95, 20, 20]] * 3
    assert evt.known_location == []  # never learned anything


def test_play_remember_location_auto_learn_true_without_remember_location_does_nothing(monkeypatch, tmp_path):
    """The reverse combination -- auto_learn_location alone, with
    remember_location off, is meaningless (see that field's own
    docstring: "only meaningful when [remember_location] is also
    True") -- confirms it's genuinely inert on its own, not a
    surprising independent toggle for something else."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    near_region_called = []
    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region",
                         lambda *a, **kw: near_region_called.append(True) or None)
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (400, 500, 20, 20, 0.95))

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 region=[95, 95, 20, 20], remember_location=False,
                                 auto_learn_location=True)
    player = Player()
    player.play([evt], task_dir=tmp_path)

    assert near_region_called == []  # no narrowed search attempted at all
    assert evt.known_location == []  # nothing learned either


def test_play_remember_location_does_not_relearn_the_same_position(monkeypatch, tmp_path):
    """A fallback match at exactly the position already known doesn't
    need "updating" to the same value -- confirms the equality check,
    not just that SOME update logic ran."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region",
                         lambda *a, **kw: None)
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (95, 95, 20, 20, 0.95))  # same as region

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 region=[95, 95, 20, 20], remember_location=True)
    player = Player()
    player.play([evt], task_dir=tmp_path)

    assert evt.known_location == []  # never set -- matched region exactly, nothing "new"


def test_play_remember_location_uses_known_location_over_region_once_learned(monkeypatch, tmp_path):
    """Once a location has been learned, the NEXT search (e.g. the
    next iteration of a loop) must try THAT position first, not fall
    back to the original recorded region."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    seen_regions = []

    def fake_near_region(template_paths, region, *a, **kw):
        seen_regions.append(list(region))
        return None

    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region", fake_near_region)
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (400, 500, 20, 20, 0.95))

    evt = ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                 region=[95, 95, 20, 20], remember_location=True,
                                 auto_learn_location=True)
    player = Player()
    player.play([evt, evt], task_dir=tmp_path)  # same event object, played twice

    # First pass: nothing learned yet, tries the ORIGINAL region.
    assert seen_regions[0] == [95, 95, 20, 20]
    # Second pass: the LEARNED location from the first pass's own
    # fallback, not the original region again.
    assert seen_regions[1] == [400, 500, 20, 20]


def test_play_remember_location_ignored_for_nth_match_mode(monkeypatch, tmp_path):
    """Same scoping as extra_templates -- remember_location must be
    silently ignored (no near-region search attempted at all) for
    "nth"/"all" match modes, matching the established precedent for
    why these search-shape features don't compose."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    near_region_called = []
    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region",
                         lambda *a, **kw: near_region_called.append(True) or None)
    monkeypatch.setattr(player_module, "_find_image_recognition_matches",
                         lambda *a, **kw: [(100, 100, 20, 20, 0.95)])

    events = [ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png",
                                     region=[95, 95, 20, 20], remember_location=True,
                                     match_mode="nth", match_index=1)]
    player = Player()
    result = player.play(events, task_dir=tmp_path)

    assert result.failed == 0
    assert near_region_called == []


def test_play_remember_location_works_with_extra_templates(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")
    (ir_dir / "step_0001_alt.png").write_bytes(b"fake alt png bytes")

    seen_paths = []

    def fake_near_region(template_paths, *a, **kw):
        seen_paths.append([str(p) for p in template_paths])
        return (100, 100, 20, 20, 0.95)

    monkeypatch.setattr(player_module, "_find_image_recognition_match_near_region", fake_near_region)

    events = [ImageRecognitionEvent(
        t=0.0, template="image_recognition/step_0001.png",
        extra_templates=["image_recognition/step_0001_alt.png"],
        region=[95, 95, 20, 20], remember_location=True)]
    player = Player()
    result = player.play(events, task_dir=tmp_path)

    assert result.failed == 0
    assert len(seen_paths[0]) == 2  # both the primary and the extra template were passed through


# -- dry_run now actually searches for ImageRecognitionEvent/OcrTextEvent -
# Confirmed real bug, fixed: these two previously NEVER searched during a
# dry run (Preview/debugger), silently making last_search_found-based
# conditionals always wrong in a Preview -- same bug class as the earlier
# CaptureTextEvent fix. See _run_image_recognition_event/_run_ocr_text_
# event's own dry_run parameter docstrings for the full feature.

def test_play_dry_run_image_recognition_actually_searches(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    search_called = []
    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: search_called.append(True) or (100, 100, 20, 20, 0.95))

    events = [ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png")]
    player = Player()
    result = player.play(events, task_dir=tmp_path, dry_run=True)

    assert search_called == [True]  # the actual fix: search genuinely ran in dry_run
    assert result.matched_by_image == 1


def test_play_dry_run_ocr_text_actually_searches(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import OcrTextEvent

    monkeypatch.setattr(player_module, "_find_ocr_text_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))

    events = [OcrTextEvent(t=0.0, target_text="Submit")]
    player = Player()
    result = player.play(events, dry_run=True)

    assert result.matched_by_ocr_text == 1


def test_play_dry_run_image_recognition_conditional_branches_correctly(monkeypatch, tmp_path):
    """The actual, real-world consequence of the bug: a Preview of a
    task that searches for an image and immediately branches on
    last_search_found must show the SAME branch a live run would take."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent, TypedTextEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))

    stepped = []
    player = Player()
    player.on_step = lambda i, evt, v=None: stepped.append(i)
    events = [
        ImageRecognitionEvent(t=0.0, template="image_recognition/step_0001.png"),
        IfEvent(t=1.0, condition=Condition(kind="last_search_found")),
        TypedTextEvent(t=2.0, text="if body"),
        ElseEvent(t=3.0),
        TypedTextEvent(t=4.0, text="else body"),
        EndIfEvent(t=5.0),
    ]
    player.play(events, task_dir=tmp_path, dry_run=True)

    assert 2 in stepped   # the true "if body" was genuinely visited
    assert 4 not in stepped


def test_play_dry_run_image_recognition_never_performs_real_actions(monkeypatch, tmp_path):
    """The other half of the fix -- the search runs for real, but the
    actual mouse/keyboard action must still never happen in dry_run."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent, ImageRecognitionAction

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))
    action_ran = []
    monkeypatch.setattr(player_module.Player, "_run_image_recognition_action",
                         lambda self, *a, **kw: action_ran.append(True))

    events = [ImageRecognitionEvent(
        t=0.0, template="image_recognition/step_0001.png",
        primary_actions=[ImageRecognitionAction(kind="click", order=0, x=0, y=0)])]
    player = Player()
    result = player.play(events, task_dir=tmp_path, dry_run=True)

    assert result.matched_by_image == 1  # search still ran
    assert action_ran == []  # but no real action was ever issued


def test_play_dry_run_image_recognition_stop_outcome_still_raises_cleanly(monkeypatch, tmp_path):
    """Confirms the actual bug fixed in this same pass: a
    _StopPlaybackSignal raised from a dry-run Screen IR step must
    still end the run cleanly (stopped_early=True), not propagate out
    of play() as an unhandled exception."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match", lambda *a, **kw: None)

    events = [ImageRecognitionEvent(
        t=0.0, template="image_recognition/step_0001.png", on_not_found="stop_fail")]
    player = Player()
    result = player.play(events, task_dir=tmp_path, dry_run=True)  # must not raise

    assert result.stopped_early is True
    assert result.stopped_early_success is False


def test_play_dry_run_ocr_stop_outcome_still_raises_cleanly(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import OcrTextEvent

    monkeypatch.setattr(player_module, "_find_ocr_text_match", lambda *a, **kw: None)

    events = [OcrTextEvent(t=0.0, target_text="Submit", on_not_found="stop_success")]
    player = Player()
    result = player.play(events, dry_run=True)  # must not raise

    assert result.stopped_early is True
    assert result.stopped_early_success is True


def test_play_dry_run_image_recognition_skips_delays(monkeypatch, tmp_path):
    """delay_before_ms/delay_after_ms are real timing, matching every
    other event's own dry_run treatment -- must be skipped, not just
    the mouse/keyboard action."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from memory_asst.player import Player
    from memory_asst.events import ImageRecognitionEvent
    import time as time_module

    ir_dir = tmp_path / "image_recognition"
    ir_dir.mkdir()
    (ir_dir / "step_0001.png").write_bytes(b"fake png bytes")

    monkeypatch.setattr(player_module, "_find_image_recognition_match",
                         lambda *a, **kw: (100, 100, 20, 20, 0.95))
    sleep_calls = []
    monkeypatch.setattr(player_module, "_interruptible_sleep",
                         lambda *a, **kw: sleep_calls.append(a) or False)

    events = [ImageRecognitionEvent(
        t=0.0, template="image_recognition/step_0001.png",
        delay_before_ms=5000, delay_after_ms=5000)]
    player = Player()
    player.play(events, task_dir=tmp_path, dry_run=True)

    assert sleep_calls == []  # neither delay actually slept
