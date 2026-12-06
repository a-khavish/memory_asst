from memory_asst.events import (
    ClickEvent, ScrollEvent, KeyEvent, TypedTextEvent, ElementContext,
    SpecialActionEvent, WaitEvent, CaptureTextEvent, WindowState, event_from_dict,
    Condition, IfEvent, ElseIfEvent, ElseEvent, EndIfEvent,
    LoopStartEvent, LoopEndEvent,
)


def test_click_event_roundtrip():
    ctx = ElementContext(app_name="Chrome", window_title="New Tab",
                          element_name="Address bar", element_role="edit")
    evt = ClickEvent(t=1.23, x=100, y=200, button="left", pressed=True, context=ctx)
    d = evt.to_dict()
    restored = event_from_dict(d)
    assert isinstance(restored, ClickEvent)
    assert restored.x == 100 and restored.y == 200
    assert restored.context.element_name == "Address bar"


def test_click_event_without_context():
    evt = ClickEvent(t=0.5, x=10, y=10, button="left", pressed=True, context=None)
    d = evt.to_dict()
    restored = event_from_dict(d)
    assert restored.context is None


def test_scroll_event_roundtrip():
    ctx = ElementContext(app_name="Firefox", window_title="Example Page")
    evt = ScrollEvent(t=2.0, x=50, y=60, dx=0.0, dy=-1.0, context=ctx)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, ScrollEvent)
    assert restored.x == 50 and restored.y == 60
    assert restored.dx == 0.0 and restored.dy == -1.0
    assert restored.context.app_name == "Firefox"


def test_scroll_event_without_context():
    evt = ScrollEvent(t=0.5, x=10, y=10, dx=0.0, dy=1.0, context=None)
    restored = event_from_dict(evt.to_dict())
    assert restored.context is None


def test_scroll_event_horizontal_delta_roundtrips():
    evt = ScrollEvent(t=0.5, x=10, y=10, dx=1.0, dy=0.0)
    restored = event_from_dict(evt.to_dict())
    assert restored.dx == 1.0 and restored.dy == 0.0


def test_typed_text_event_roundtrip():
    evt = TypedTextEvent(t=3.0, text="Q3 Revenue Report")
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, TypedTextEvent)
    assert restored.text == "Q3 Revenue Report"


def test_key_event_roundtrip():
    evt = KeyEvent(t=4.0, key="enter", pressed=True)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, KeyEvent)
    assert restored.key == "enter"


def test_special_action_event_roundtrip_no_value():
    evt = SpecialActionEvent(t=5.0, action_id="mute")
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, SpecialActionEvent)
    assert restored.action_id == "mute"
    assert restored.value is None


def test_special_action_event_roundtrip_with_value():
    evt = SpecialActionEvent(t=5.0, action_id="volume_set", value=40)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, SpecialActionEvent)
    assert restored.value == 40


def test_wait_event_roundtrip():
    evt = WaitEvent(t=3.0, duration_ms=750)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, WaitEvent)
    assert restored.duration_ms == 750
    assert restored.t == 3.0


def test_wait_event_defaults():
    evt = WaitEvent()
    assert evt.type == "wait"
    assert evt.duration_ms == 0
    assert evt.description is None


def test_wait_event_to_dict_shape():
    evt = WaitEvent(t=1.5, duration_ms=250, description="a pause")
    d = evt.to_dict()
    assert d == {"type": "wait", "t": 1.5, "duration_ms": 250, "description": "a pause"}


def test_capture_text_event_roundtrip():
    evt = CaptureTextEvent(t=2.0, region=[10, 20, 110, 60], variable_name="price",
                            recorded_desktop_size=[1920, 1080])
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, CaptureTextEvent)
    assert restored.region == [10, 20, 110, 60]
    assert restored.variable_name == "price"
    assert restored.recorded_desktop_size == [1920, 1080]
    assert restored == evt


def test_capture_text_event_defaults():
    evt = CaptureTextEvent()
    assert evt.type == "capture_text"
    assert evt.region == []
    assert evt.variable_name == ""
    assert evt.recorded_desktop_size == []
    assert evt.optimize_for_ui_text is True
    assert evt.description is None


def test_capture_text_event_to_dict_shape():
    evt = CaptureTextEvent(t=1.0, region=[0, 0, 50, 50], variable_name="x")
    d = evt.to_dict()
    assert d == {
        "type": "capture_text", "t": 1.0, "region": [0, 0, 50, 50],
        "variable_name": "x", "recorded_desktop_size": [], "optimize_for_ui_text": True,
        "description": None,
    }


def test_element_context_is_empty():
    assert ElementContext().is_empty() is True
    assert ElementContext(element_name="Save").is_empty() is False


def test_unknown_event_type_raises():
    import pytest
    with pytest.raises(ValueError):
        event_from_dict({"type": "not_a_real_type"})


# -- WindowState (window position/size/state restoration & drift detection) ---

def test_window_state_roundtrip_via_dict():
    ws = WindowState(x=100, y=200, width=800, height=600,
                      window_state="maximized", monitor_signature=[1920, 1080, 0, 0])
    d = ws.to_dict()
    restored = WindowState.from_dict(d)
    assert restored == ws


def test_window_state_from_dict_none_returns_none():
    assert WindowState.from_dict(None) is None
    assert WindowState.from_dict({}) is None


def test_window_state_defaults_to_normal():
    ws = WindowState()
    assert ws.window_state == "normal"
    assert ws.monitor_signature is None


def test_element_context_carries_window_state_through_full_roundtrip():
    ws = WindowState(x=0, y=0, width=1920, height=1080, window_state="normal",
                      monitor_signature=[1920, 1080, 0, 0])
    ctx = ElementContext(app_name="Notepad", window_title="Untitled - Notepad",
                          element_name="Save", element_role="button", window_state=ws)
    evt = ClickEvent(t=1.0, x=5, y=5, button="left", pressed=True, context=ctx)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored.context.window_state, WindowState)
    assert restored.context.window_state.width == 1920
    assert restored.context.window_state.window_state == "normal"


def test_element_context_with_no_window_state_still_roundtrips():
    ctx = ElementContext(app_name="Foo", window_title="Bar")
    evt = ClickEvent(t=1.0, x=5, y=5, button="left", pressed=True, context=ctx)
    restored = event_from_dict(evt.to_dict())
    assert restored.context.window_state is None


def test_element_context_from_dict_backward_compatible_with_pre_window_state_recordings():
    """An old saved task.json, from before WindowState existed, has no
    "window_state" key in its context dicts at all -- must load
    cleanly, not raise a TypeError from an unexpected/missing kwarg."""
    old_style_dict = {
        "app_name": "Notepad", "window_title": "Untitled - Notepad",
        "element_name": "Save", "element_role": "button",
        "automation_id": None, "bounding_box": None,
        # no "window_state" key at all -- exactly what a pre-existing
        # saved recording on disk looks like.
    }
    ctx = ElementContext.from_dict(old_style_dict)
    assert ctx.app_name == "Notepad"
    assert ctx.window_state is None


def test_window_state_equality_for_identical_values():
    """Dataclass equality (used by drift-detection comparisons later)
    must work value-wise, not by identity."""
    a = WindowState(x=10, y=20, width=800, height=600, window_state="normal")
    b = WindowState(x=10, y=20, width=800, height=600, window_state="normal")
    assert a == b


def test_window_state_inequality_when_state_differs():
    a = WindowState(x=10, y=20, width=800, height=600, window_state="normal")
    b = WindowState(x=10, y=20, width=800, height=600, window_state="maximized")
    assert a != b


# -- Conditional/branching logic: Condition, IfEvent, ElseIfEvent, --
# -- ElseEvent, EndIfEvent -------------------------------------------

def test_condition_roundtrip_last_search_found():
    cond = Condition(kind="last_search_found")
    restored = Condition.from_dict(cond.to_dict())
    assert restored == cond


def test_condition_roundtrip_variable_compare_literal():
    cond = Condition(kind="variable_compare", left_variable="price", operator="greater_than",
                      right_type="literal", right_value="100")
    restored = Condition.from_dict(cond.to_dict())
    assert restored == cond


def test_condition_roundtrip_variable_compare_variable():
    cond = Condition(kind="variable_compare", left_variable="price", operator="equals",
                      right_type="variable", right_value="minimum")
    restored = Condition.from_dict(cond.to_dict())
    assert restored == cond


def test_condition_defaults():
    cond = Condition()
    assert cond.kind == "last_search_found"
    assert cond.operator == "equals"
    assert cond.right_type == "literal"
    assert cond.left_variable == ""
    assert cond.right_value == ""


def test_if_event_roundtrip():
    cond = Condition(kind="variable_compare", left_variable="status", operator="equals",
                      right_type="literal", right_value="Success")
    evt = IfEvent(t=1.0, condition=cond)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, IfEvent)
    assert restored == evt
    assert isinstance(restored.condition, Condition)


def test_if_event_defaults():
    evt = IfEvent()
    assert evt.type == "if"
    assert isinstance(evt.condition, Condition)
    assert evt.condition.kind == "last_search_found"


def test_else_if_event_roundtrip():
    cond = Condition(kind="last_search_not_found")
    evt = ElseIfEvent(t=2.0, condition=cond)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, ElseIfEvent)
    assert restored == evt
    assert isinstance(restored.condition, Condition)


def test_else_event_roundtrip():
    evt = ElseEvent(t=3.0, description="fallback branch")
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, ElseEvent)
    assert restored == evt


def test_end_if_event_roundtrip():
    evt = EndIfEvent(t=4.0)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, EndIfEvent)
    assert restored == evt


def test_if_event_to_dict_shape_includes_nested_condition_dict():
    """Confirms the nested Condition is flattened to a plain dict (not
    left as a Condition object) in the saved JSON shape -- required
    for this to actually be JSON-serializable at all."""
    cond = Condition(kind="variable_compare", left_variable="x", operator="contains",
                      right_type="literal", right_value="abc")
    evt = IfEvent(t=1.0, condition=cond)
    d = evt.to_dict()
    assert d == {
        "type": "if", "t": 1.0,
        "condition": {"kind": "variable_compare", "left_variable": "x", "operator": "contains",
                       "right_type": "literal", "right_value": "abc"},
        "description": None,
    }
    assert isinstance(d["condition"], dict)  # not a Condition object


# -- Loops: LoopStartEvent, LoopEndEvent --------------------------------

def test_loop_start_event_roundtrip_count():
    evt = LoopStartEvent(t=1.0, kind="count", count=5)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, LoopStartEvent)
    assert restored == evt


def test_loop_start_event_roundtrip_while():
    cond = Condition(kind="variable_compare", left_variable="status", operator="equals",
                      right_type="literal", right_value="Pending")
    evt = LoopStartEvent(t=2.0, kind="while", condition=cond, max_iterations=50)
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, LoopStartEvent)
    assert restored == evt
    assert isinstance(restored.condition, Condition)


def test_loop_start_event_defaults():
    evt = LoopStartEvent()
    assert evt.type == "loop_start"
    assert evt.kind == "count"
    assert evt.count == 1
    assert evt.max_iterations == 1000
    assert isinstance(evt.condition, Condition)


def test_loop_end_event_roundtrip():
    evt = LoopEndEvent(t=3.0, description="loop closes here")
    restored = event_from_dict(evt.to_dict())
    assert isinstance(restored, LoopEndEvent)
    assert restored == evt


def test_loop_start_event_to_dict_shape():
    evt = LoopStartEvent(t=1.0, kind="count", count=3, max_iterations=10)
    d = evt.to_dict()
    assert d["type"] == "loop_start"
    assert d["kind"] == "count"
    assert d["count"] == 3
    assert d["max_iterations"] == 10
    assert isinstance(d["condition"], dict)  # flattened, not a Condition object
