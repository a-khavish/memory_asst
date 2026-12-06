"""
Tests for Api.edit_move_step/edit_delete_step -- previously entirely
untested in this suite. Covers both the ordinary, pre-existing
behavior (a click's press+release moving/deleting together, a plain
single-event step moving/deleting on its own) and the new Screen IR/
OCR + WaitEvent group-pairing behavior (see events.py's own WaitEvent
docstring, and webui_app.py's own _edit_screen_ir_group_span): a
delay-before/delay-after WaitEvent must always move and delete
TOGETHER with its own owning Screen IR/OCR step, regardless of which
member of the group (the step itself, or either adjacent WaitEvent)
the move/delete was actually triggered on.
"""

from memory_asst.webui_app import Api
from memory_asst.task import Task
from memory_asst.events import ClickEvent, WaitEvent, OcrTextEvent, SpecialActionEvent, KeyEvent


def _load_task(tmp_path, monkeypatch, events, name="my_task"):
    import memory_asst.webui_app as webui_app_mod
    recordings_dir = tmp_path / "Recorded Tasks"
    monkeypatch.setattr(webui_app_mod, "RECORDINGS_DIR", recordings_dir)
    task_dir = recordings_dir / name
    task_dir.mkdir(parents=True)
    task = Task(events, name=name)
    task.generate_description()
    task.save(task_dir / "task.json")

    api = Api()
    api._authenticated = True
    api._load_edit_task(task_dir / "task.json")
    return api


# -- Ordinary (pre-existing, non-grouped) behavior ---------------------------

def test_edit_delete_step_removes_a_plain_single_event_step(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=0.1, action_id="unmute"),
    ])
    result = api.edit_delete_step(0)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert len(events) == 1
    assert events[0].action_id == "unmute"


def test_edit_delete_step_removes_both_press_and_release_together(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        ClickEvent(t=0.0, x=1, y=1, pressed=True),
        ClickEvent(t=0.1, x=1, y=1, pressed=False),
        SpecialActionEvent(t=0.2, action_id="mute"),
    ])
    result = api.edit_delete_step(0)  # the press's own visible step
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert len(events) == 1
    assert events[0].action_id == "mute"


def test_edit_move_step_swaps_two_plain_single_event_steps(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    result = api.edit_move_step(1, "up")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert [e.action_id for e in events] == ["unmute", "mute"]


def test_edit_move_step_at_the_very_start_going_up_fails_cleanly(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    result = api.edit_move_step(0, "up")
    assert result["ok"] is False
    # Unchanged.
    events = api._edit_loaded_task.events
    assert [e.action_id for e in events] == ["mute", "unmute"]


def test_edit_move_step_at_the_very_end_going_down_fails_cleanly(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    result = api.edit_move_step(1, "down")
    assert result["ok"] is False
    events = api._edit_loaded_task.events
    assert [e.action_id for e in events] == ["mute", "unmute"]


# -- Screen IR/OCR + WaitEvent group pairing ---------------------------------

def _paired_task_events():
    """mute, WAIT(before), OCR, WAIT(after), unmute -- a Screen IR/OCR
    step with BOTH a before and after wait, surrounded by two plain,
    independent steps so there's real neighboring context to move
    into/swap with on both sides."""
    return [
        SpecialActionEvent(t=0.0, action_id="mute"),
        WaitEvent(t=1.0, duration_ms=100),
        OcrTextEvent(t=1.0, target_text="Submit"),
        WaitEvent(t=1.0, duration_ms=200),
        SpecialActionEvent(t=2.0, action_id="unmute"),
    ]


def test_edit_delete_step_on_the_screen_ir_step_removes_the_whole_group(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, _paired_task_events())
    # step index 2 is the OcrTextEvent's own visible step.
    result = api.edit_delete_step(2)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert [e.action_id for e in events] == ["mute", "unmute"]


def test_edit_delete_step_on_the_leading_wait_removes_the_whole_group(tmp_path, monkeypatch):
    """Clicking delete on the BEFORE-wait's own row must delete the
    whole group too, not just that one WaitEvent -- it can't be
    orphaned from its own owning step."""
    api = _load_task(tmp_path, monkeypatch, _paired_task_events())
    result = api.edit_delete_step(1)  # the leading WaitEvent's own step
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert [e.action_id for e in events] == ["mute", "unmute"]


def test_edit_delete_step_on_the_trailing_wait_removes_the_whole_group(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, _paired_task_events())
    result = api.edit_delete_step(3)  # the trailing WaitEvent's own step
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert [e.action_id for e in events] == ["mute", "unmute"]


def test_edit_move_step_moves_screen_ir_group_up_past_neighbor(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, _paired_task_events())
    # Move the OCR step (index 2) up -- must carry BOTH waits with it,
    # swapping past "mute" as one unit.
    result = api.edit_move_step(2, "up")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    kinds = [getattr(e, "action_id", None) or e.type for e in events]
    assert kinds == ["wait", "ocr_text", "wait", "mute", "unmute"]
    # The group's own internal shape survives -- still the same two
    # durations, in the same order relative to the OCR step.
    assert events[0].duration_ms == 100
    assert events[2].duration_ms == 200


def test_edit_move_step_moves_screen_ir_group_down_past_neighbor(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, _paired_task_events())
    result = api.edit_move_step(2, "down")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    kinds = [getattr(e, "action_id", None) or e.type for e in events]
    assert kinds == ["mute", "unmute", "wait", "ocr_text", "wait"]
    assert events[2].duration_ms == 100
    assert events[4].duration_ms == 200


def test_edit_move_step_triggered_from_the_leading_wait_moves_the_whole_group(tmp_path, monkeypatch):
    """Same proof as the direct OCR-step move above, but initiated by
    clicking the BEFORE-wait's own move-up button instead -- must
    resolve to the identical whole-group move, not just moving that
    one WaitEvent on its own."""
    api = _load_task(tmp_path, monkeypatch, _paired_task_events())
    result = api.edit_move_step(1, "up")  # the leading WaitEvent's own step
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    kinds = [getattr(e, "action_id", None) or e.type for e in events]
    assert kinds == ["wait", "ocr_text", "wait", "mute", "unmute"]


def test_edit_move_step_triggered_from_the_trailing_wait_moves_the_whole_group(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, _paired_task_events())
    result = api.edit_move_step(3, "down")  # the trailing WaitEvent's own step
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    kinds = [getattr(e, "action_id", None) or e.type for e in events]
    assert kinds == ["mute", "unmute", "wait", "ocr_text", "wait"]


def test_edit_move_step_screen_ir_group_at_the_start_going_up_fails_cleanly(tmp_path, monkeypatch):
    """The group is already at the very front -- nothing to swap
    with -- must fail cleanly, not partially move or crash."""
    events = _paired_task_events()[1:]  # drop the leading "mute" -- group starts at index 0
    api = _load_task(tmp_path, monkeypatch, events)
    result = api.edit_move_step(0, "up")  # the leading WaitEvent's own step
    assert result["ok"] is False
    kinds = [getattr(e, "action_id", None) or e.type for e in api._edit_loaded_task.events]
    assert kinds == ["wait", "ocr_text", "wait", "unmute"]


def test_edit_move_step_screen_ir_group_at_the_end_going_down_fails_cleanly(tmp_path, monkeypatch):
    events = _paired_task_events()[:-1]  # drop the trailing "unmute" -- group ends at the very end
    api = _load_task(tmp_path, monkeypatch, events)
    result = api.edit_move_step(2, "down")  # the OCR step's own visible step
    assert result["ok"] is False
    kinds = [getattr(e, "action_id", None) or e.type for e in api._edit_loaded_task.events]
    assert kinds == ["mute", "wait", "ocr_text", "wait"]


def test_edit_screen_ir_group_span_leaves_orphaned_wait_event_independent(tmp_path, monkeypatch):
    """A WaitEvent that ISN'T actually adjacent to a Screen IR/OCR
    step (this app never generates one, but a hand-edited task file
    could still have one) must behave as a perfectly ordinary,
    independently movable/deletable step -- not accidentally try to
    pair with something unrelated nearby."""
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        WaitEvent(t=1.0, duration_ms=500),
        SpecialActionEvent(t=2.0, action_id="unmute"),
    ])
    result = api.edit_delete_step(1)  # the orphaned WaitEvent's own step
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert [e.action_id for e in events] == ["mute", "unmute"]


# -- edit_update_wait_duration / edit_insert_wait_event ----------------------

def test_edit_update_wait_duration_changes_the_value(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [WaitEvent(t=0.0, duration_ms=100)])
    result = api.edit_update_wait_duration(0, "2500")
    assert result["ok"] is True
    assert api._edit_loaded_task.events[0].duration_ms == 2500


def test_edit_update_wait_duration_rejects_non_numeric(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [WaitEvent(t=0.0, duration_ms=100)])
    result = api.edit_update_wait_duration(0, "not a number")
    assert result["ok"] is False
    assert api._edit_loaded_task.events[0].duration_ms == 100  # unchanged


def test_edit_update_wait_duration_rejects_negative(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [WaitEvent(t=0.0, duration_ms=100)])
    result = api.edit_update_wait_duration(0, "-50")
    assert result["ok"] is False
    assert api._edit_loaded_task.events[0].duration_ms == 100


def test_edit_update_wait_duration_rejects_non_wait_step(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.edit_update_wait_duration(0, "500")
    assert result["ok"] is False


# -- edit_update_repeat_count --------------------------------------------

def test_edit_update_repeat_count_changes_the_value(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        ClickEvent(t=0.0, x=10, y=10, pressed=True),
        ClickEvent(t=0.1, x=10, y=10, pressed=False),
    ])
    result = api.edit_update_repeat_count(0, "3")
    assert result["ok"] is True
    assert api._edit_loaded_task.events[0].repeat_count == 3


def test_edit_update_repeat_count_rejects_non_numeric(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        ClickEvent(t=0.0, x=10, y=10, pressed=True),
        ClickEvent(t=0.1, x=10, y=10, pressed=False),
    ])
    result = api.edit_update_repeat_count(0, "not a number")
    assert result["ok"] is False
    assert api._edit_loaded_task.events[0].repeat_count == 0


def test_edit_update_repeat_count_rejects_negative(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        ClickEvent(t=0.0, x=10, y=10, pressed=True),
        ClickEvent(t=0.1, x=10, y=10, pressed=False),
    ])
    result = api.edit_update_repeat_count(0, "-2")
    assert result["ok"] is False
    assert api._edit_loaded_task.events[0].repeat_count == 0


def test_edit_update_repeat_count_rejects_non_click_step(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.edit_update_repeat_count(0, "3")
    assert result["ok"] is False


def test_edit_update_repeat_count_zero_is_valid(tmp_path, monkeypatch):
    """0 is the default/normal case, not a rejected edge case --
    confirms a person can reset a repeat back down to 0 (plain single
    click) via this same method."""
    api = _load_task(tmp_path, monkeypatch, [
        ClickEvent(t=0.0, x=10, y=10, pressed=True, repeat_count=5),
        ClickEvent(t=0.1, x=10, y=10, pressed=False),
    ])
    result = api.edit_update_repeat_count(0, "0")
    assert result["ok"] is True
    assert api._edit_loaded_task.events[0].repeat_count == 0


def test_edit_update_repeat_count_works_on_a_key_step_too(tmp_path, monkeypatch):
    """Same method, same validation, now also applies to a KeyEvent
    step -- see events.py's own KeyEvent.repeat_count docstring."""
    api = _load_task(tmp_path, monkeypatch, [
        KeyEvent(t=0.0, key="enter", pressed=True),
        KeyEvent(t=0.1, key="enter", pressed=False),
    ])
    result = api.edit_update_repeat_count(0, "4")
    assert result["ok"] is True
    assert api._edit_loaded_task.events[0].repeat_count == 4


def test_edit_insert_wait_event_inserts_at_position(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    result = api.edit_insert_wait_event(1, "750")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert len(events) == 3
    assert isinstance(events[1], WaitEvent)
    assert events[1].duration_ms == 750


def test_edit_insert_wait_event_at_the_very_end(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.edit_insert_wait_event(1, "300")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert len(events) == 2
    assert isinstance(events[1], WaitEvent)
    assert events[1].duration_ms == 300


def test_edit_insert_wait_event_rejects_negative_duration(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.edit_insert_wait_event(0, "-1")
    assert result["ok"] is False
    assert len(api._edit_loaded_task.events) == 1


def test_edit_insert_wait_event_standalone_is_not_paired_with_neighbors(tmp_path, monkeypatch):
    """A freshly-inserted standalone wait must NOT be treated as
    "belonging" to whatever ordinary step happens to sit next to it --
    only a Screen IR/OCR step's own generated waits are paired (see
    _edit_screen_ir_group_span's own docstring: it only extends around
    ImageRecognitionEvent/OcrTextEvent neighbors, and mute/unmute here
    are plain SpecialActionEvents)."""
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    api.edit_insert_wait_event(1, "400")
    # Deleting just the wait must leave both neighbors untouched.
    result = api.edit_delete_step(1)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert [e.action_id for e in events] == ["mute", "unmute"]
