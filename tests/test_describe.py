from memory_asst.events import (
    ClickEvent, ScrollEvent, DragEvent, KeyEvent, TypedTextEvent, ElementContext,
    WaitEvent, CaptureTextEvent, Condition, IfEvent, ElseIfEvent, ElseEvent, EndIfEvent,
    LoopStartEvent, LoopEndEvent,
)
from memory_asst.describe import generate_steps, render_markdown, describe_event, _format_duration


def test_click_with_full_context_is_high_confidence():
    ctx = ElementContext(app_name="Chrome", window_title="New Tab",
                          element_name="Address bar", element_role="edit")
    events = [ClickEvent(t=0.0, x=500, y=20, pressed=True, context=ctx)]
    steps = generate_steps(events)
    assert len(steps) == 1
    assert steps[0].confidence == "high"
    assert "Address bar" in steps[0].text
    assert "Chrome" in steps[0].text


def test_click_without_context_is_low_confidence():
    events = [ClickEvent(t=0.0, x=500, y=20, pressed=True, context=None)]
    steps = generate_steps(events)
    assert steps[0].confidence == "low"
    assert "500" in steps[0].text and "20" in steps[0].text


def test_click_release_produces_its_own_step():
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        ClickEvent(t=0.1, x=1, y=1, pressed=False, context=None),
    ]
    steps = generate_steps(events)
    assert len(steps) == 2
    assert "clicked" in steps[0].text.lower()
    assert "released" in steps[1].text.lower()


def test_click_describes_which_mouse_button():
    events = [
        ClickEvent(t=0.0, x=1, y=1, button="left", pressed=True, context=None),
        ClickEvent(t=0.1, x=1, y=1, button="right", pressed=True, context=None),
        ClickEvent(t=0.2, x=1, y=1, button="middle", pressed=True, context=None),
    ]
    steps = generate_steps(events)
    assert "Left-clicked" in steps[0].text
    assert "Right-clicked" in steps[1].text
    assert "Middle-clicked" in steps[2].text


def test_click_describes_repeat_count_as_total_times():
    """See events.py's own ClickEvent.repeat_count docstring --
    repeat_count is ADDITIONAL clicks beyond the normal one, worded
    here as the TOTAL so a person doesn't have to do that arithmetic
    themselves."""
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, repeat_count=3, context=None)]
    steps = generate_steps(events)
    assert "Repeated 4 times in total" in steps[0].text


def test_click_repeat_count_zero_mentions_no_repeat_at_all():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, repeat_count=0, context=None)]
    steps = generate_steps(events)
    assert "Repeated" not in steps[0].text


def test_click_release_never_mentions_repeat_count():
    """repeat_count is only ever consulted from the press half -- see
    that field's own docstring -- confirmed here at the description
    level too, not just the playback level."""
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=False, repeat_count=5, context=None)]
    steps = generate_steps(events)
    assert "Repeated" not in steps[0].text


def test_click_release_names_the_button_too():
    events = [ClickEvent(t=0.0, x=1, y=1, button="right", pressed=False, context=None)]
    steps = generate_steps(events)
    assert "right" in steps[0].text.lower()
    assert "released" in steps[0].text.lower()


def test_typed_text_step():
    events = [TypedTextEvent(t=0.0, text="hello world")]
    steps = generate_steps(events)
    assert "hello world" in steps[0].text
    assert steps[0].confidence == "high"


def test_typed_text_truncated_in_description():
    long_text = "x" * 100
    events = [TypedTextEvent(t=0.0, text=long_text)]
    steps = generate_steps(events)
    assert "..." in steps[0].text
    assert len(steps[0].text) < 100


def test_scroll_event_basic_wording():
    events = [ScrollEvent(t=0.0, x=1, y=200, dx=0.0, dy=-1.0)]
    steps = generate_steps(events)
    assert "Scrolled down" in steps[0].text
    assert "(1, 200)" in steps[0].text
    assert steps[0].confidence == "low"  # no context -- raw coordinates only


def test_scroll_event_uses_resolved_element_name_when_available():
    ctx = ElementContext(app_name="Firefox", window_title="Example",
                          element_name="Article body", element_role="pane")
    events = [ScrollEvent(t=0.0, x=1, y=200, dx=0.0, dy=-1.0, context=ctx)]
    steps = generate_steps(events)
    assert "Article body" in steps[0].text
    assert steps[0].confidence == "high"


def test_scroll_event_describes_upward_direction():
    events = [ScrollEvent(t=0.0, x=1, y=200, dx=0.0, dy=1.0)]
    steps = generate_steps(events)
    assert "Scrolled up" in steps[0].text


def test_scroll_event_describes_horizontal_direction():
    events = [ScrollEvent(t=0.0, x=1, y=200, dx=1.0, dy=0.0)]
    steps = generate_steps(events)
    assert "Scrolled right" in steps[0].text


def test_key_event_named_key():
    events = [KeyEvent(t=0.0, key="enter", pressed=True)]
    steps = generate_steps(events)
    assert "Enter" in steps[0].text


def test_key_describes_repeat_count_as_total_times():
    """See events.py's own KeyEvent.repeat_count docstring -- same
    "total, not raw additional count" wording as ClickEvent's own
    identical treatment."""
    events = [KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=3)]
    steps = generate_steps(events)
    assert "Repeated 4 times in total" in steps[0].text


def test_key_repeat_count_zero_mentions_no_repeat_at_all():
    events = [KeyEvent(t=0.0, key="enter", pressed=True, repeat_count=0)]
    steps = generate_steps(events)
    assert "Repeated" not in steps[0].text


def test_key_release_never_mentions_repeat_count():
    events = [KeyEvent(t=0.0, key="enter", pressed=False, repeat_count=5)]
    steps = generate_steps(events)
    assert "Repeated" not in steps[0].text


def test_key_release_produces_its_own_step():
    events = [
        KeyEvent(t=0.0, key="a", pressed=True),
        KeyEvent(t=0.1, key="a", pressed=False),
    ]
    steps = generate_steps(events)
    assert len(steps) == 2
    assert "Pressed" in steps[0].text
    assert "Released" in steps[1].text


def test_hotkey_combo_described_with_modifiers():
    events = [
        KeyEvent(t=0.0, key="s", pressed=True, modifiers=["ctrl", "shift"]),
        KeyEvent(t=0.1, key="s", pressed=False, modifiers=["ctrl", "shift"]),
    ]
    steps = generate_steps(events)
    assert steps[0].text == "Pressed Ctrl+Shift+S."
    # Exactly 0.1s -- right at the "<0.1s" threshold, not under it.
    assert steps[1].text == "Released Ctrl+Shift+S (held for 0.1s)."


def test_step_indices_are_sequential():
    events = [
        ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None),
        TypedTextEvent(t=0.5, text="hi"),
        KeyEvent(t=1.0, key="enter", pressed=True),
    ]
    steps = generate_steps(events)
    assert [s.index for s in steps] == [1, 2, 3]


def test_description_written_back_to_event():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    generate_steps(events)
    assert events[0].description is not None
    assert "1" in events[0].description


def test_render_markdown_flags_low_confidence():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    steps = generate_steps(events)
    md = render_markdown(steps, title="Test Task")
    assert "# Test Task" in md
    assert "review" in md.lower()


# -- press/release hold-duration in descriptions ------------------------------

def test_format_duration_under_a_tenth_of_a_second():
    assert _format_duration(0.0) == "<0.1s"
    assert _format_duration(0.05) == "<0.1s"
    assert _format_duration(0.099) == "<0.1s"


def test_format_duration_normal_values():
    assert _format_duration(0.1) == "0.1s"
    assert _format_duration(0.8) == "0.8s"
    assert _format_duration(2.34) == "2.3s"
    assert _format_duration(60.0) == "60.0s"


def test_key_release_shows_held_duration():
    events = [
        KeyEvent(t=0.0, key="a", pressed=True),
        KeyEvent(t=2.5, key="a", pressed=False),
    ]
    steps = generate_steps(events)
    assert steps[0].text == "Pressed A."
    assert steps[1].text == "Released A (held for 2.5s)."


def test_key_press_never_shows_duration():
    """Duration is only ever meaningful on the release (that's the
    moment we finally know how long it was held) -- a press must never
    show one, even though generate_steps computes it internally for
    the matching release."""
    events = [
        KeyEvent(t=0.0, key="a", pressed=True),
        KeyEvent(t=2.5, key="a", pressed=False),
    ]
    steps = generate_steps(events)
    assert "held" not in steps[0].text


def test_key_release_with_no_matching_press_shows_no_duration():
    """A release with nothing earlier in the recording to pair it with
    (the key was already down when recording started) must not show a
    fabricated or missing-data duration -- just the plain release
    text, exactly like before this feature existed."""
    events = [KeyEvent(t=0.0, key="a", pressed=False)]
    steps = generate_steps(events)
    assert steps[0].text == "Released A."
    assert "held" not in steps[0].text


def test_multiple_different_keys_held_simultaneously_track_independently():
    """Pressing Ctrl then A (Ctrl held longer) must compute each key's
    own correct duration, not mix them up or use the wrong pending
    press."""
    events = [
        KeyEvent(t=0.0, key="ctrl_l", pressed=True),
        KeyEvent(t=0.2, key="a", pressed=True),
        KeyEvent(t=0.5, key="a", pressed=False),   # held 0.3s
        KeyEvent(t=1.0, key="ctrl_l", pressed=False),  # held 1.0s
    ]
    steps = generate_steps(events)
    a_release = next(s for s in steps if "Released A" in s.text)
    ctrl_release = next(s for s in steps if "Released Ctrl" in s.text)
    assert "0.3s" in a_release.text
    assert "1.0s" in ctrl_release.text


def test_click_release_shows_held_duration():
    events = [
        ClickEvent(t=0.0, x=1, y=1, button="left", pressed=True, context=None),
        ClickEvent(t=0.8, x=1, y=1, button="left", pressed=False, context=None),
    ]
    steps = generate_steps(events)
    assert "held" not in steps[0].text
    assert "held for 0.8s" in steps[1].text


def test_click_release_with_no_matching_press_shows_no_duration():
    events = [ClickEvent(t=0.0, x=1, y=1, button="left", pressed=False, context=None)]
    steps = generate_steps(events)
    assert "held" not in steps[0].text


def test_different_mouse_buttons_track_independently():
    """A left-button press/release interleaved with a right-button
    press/release must each compute their own correct duration."""
    events = [
        ClickEvent(t=0.0, x=1, y=1, button="left", pressed=True, context=None),
        ClickEvent(t=0.1, x=1, y=1, button="right", pressed=True, context=None),
        ClickEvent(t=0.4, x=1, y=1, button="right", pressed=False, context=None),  # held 0.3s
        ClickEvent(t=1.5, x=1, y=1, button="left", pressed=False, context=None),   # held 1.5s
    ]
    steps = generate_steps(events)
    left_release = next(s for s in steps if "left mouse button" in s.text and "position" in s.text)
    right_release = next(s for s in steps if "right mouse button" in s.text)
    assert "1.5s" in left_release.text
    assert "0.3s" in right_release.text


def test_drag_shows_held_duration_from_its_own_path():
    events = [DragEvent(
        t=0.0, start_x=0, start_y=0, end_x=100, end_y=100, button="left",
        path=[[0.0, 0.0, 0.0], [0.5, 50.0, 50.0], [1.2, 100.0, 100.0]],
        start_context=None, end_context=None,
    )]
    steps = generate_steps(events)
    assert "held for 1.2s" in steps[0].text


def test_drag_with_no_path_shows_zero_duration_gracefully():
    """An edge case (empty path, shouldn't normally happen but
    hand-edited/corrupted task files exist) must not crash."""
    events = [DragEvent(
        t=0.0, start_x=0, start_y=0, end_x=10, end_y=10, button="left",
        path=[], start_context=None, end_context=None,
    )]
    steps = generate_steps(events)
    assert "held for <0.1s" in steps[0].text


# -- WaitEvent description formatting -- ms below a second, seconds above --

def test_describe_wait_event_shows_milliseconds_below_one_second():
    """Sub-second WaitEvent durations must show as whole milliseconds,
    not get rounded away to "<0.1s" the way this module's own
    generic _format_duration would -- see describe_event's own
    WaitEvent branch for why it uses gui_helpers.py's own
    format_duration_seconds_or_ms instead."""
    for ms, expected in [(763, "Waited 763ms."), (700, "Waited 700ms."), (50, "Waited 50ms.")]:
        evt = WaitEvent(t=1.0, duration_ms=ms)
        assert describe_event(evt).text == expected


def test_describe_wait_event_shows_seconds_at_or_above_one_second():
    for ms, expected in [
        (10000, "Waited 10.0s."), (5000, "Waited 5.0s."), (30000, "Waited 30.0s."),
        (25900, "Waited 25.9s."), (2500, "Waited 2.5s."),
    ]:
        evt = WaitEvent(t=1.0, duration_ms=ms)
        assert describe_event(evt).text == expected


def test_describe_wait_event_zero_duration():
    evt = WaitEvent(t=1.0, duration_ms=0)
    assert describe_event(evt).text == "Waited 0ms."


def test_describe_capture_text_event_names_the_variable():
    evt = CaptureTextEvent(t=1.0, region=[0, 0, 100, 30], variable_name="price")
    text = describe_event(evt).text
    assert "{{price}}" in text


def test_describe_capture_text_event_unnamed_variable_falls_back_gracefully():
    """A malformed/hand-edited CaptureTextEvent with no variable_name
    at all must still produce a readable description, not crash or
    show a blank "{{}}"."""
    evt = CaptureTextEvent(t=1.0, region=[0, 0, 100, 30], variable_name="")
    text = describe_event(evt).text
    assert "unnamed" in text.lower()


# -- Conditional/branching logic descriptions --------------------------

def test_describe_if_event_last_search_found():
    evt = IfEvent(condition=Condition(kind="last_search_found"))
    assert describe_event(evt).text == "IF the last Screen IR/OCR search found its target:"


def test_describe_if_event_last_search_not_found():
    evt = IfEvent(condition=Condition(kind="last_search_not_found"))
    assert describe_event(evt).text == "IF the last Screen IR/OCR search did NOT find its target:"


def test_describe_if_event_variable_compare_literal():
    evt = IfEvent(condition=Condition(kind="variable_compare", left_variable="price",
                                       operator="greater_than", right_type="literal", right_value="100"))
    assert describe_event(evt).text == 'IF {{price}} is greater than "100":'


def test_describe_if_event_variable_compare_variable():
    evt = IfEvent(condition=Condition(kind="variable_compare", left_variable="a",
                                       operator="equals", right_type="variable", right_value="b"))
    assert describe_event(evt).text == "IF {{a}} equals {{b}}:"


def test_describe_if_event_all_operators():
    cases = [
        ("equals", "equals"), ("not_equals", "does not equal"),
        ("contains", "contains"), ("not_contains", "does not contain"),
        ("greater_than", "is greater than"), ("less_than", "is less than"),
        ("greater_or_equal", "is greater than or equal to"),
        ("less_or_equal", "is less than or equal to"),
    ]
    for op, phrase in cases:
        evt = IfEvent(condition=Condition(kind="variable_compare", left_variable="x",
                                           operator=op, right_type="literal", right_value="y"))
        assert phrase in describe_event(evt).text


def test_describe_else_if_event():
    evt = ElseIfEvent(condition=Condition(kind="last_search_found"))
    assert describe_event(evt).text == "ELSE IF the last Screen IR/OCR search found its target:"


def test_describe_else_event():
    evt = ElseEvent()
    assert describe_event(evt).text == "ELSE:"


def test_describe_end_if_event():
    evt = EndIfEvent()
    assert describe_event(evt).text == "END IF"


def test_generate_steps_no_longer_drops_conditional_events():
    """Confirmed real bug, fixed: before describe.py had support for
    these event types, describe_event fell through to its own final
    "return None", and generate_steps silently skips any event whose
    own description comes back None -- meaning an entire conditional
    block would have been completely invisible in the Edit Task step
    list despite genuinely being there and genuinely affecting
    playback."""
    events = [
        IfEvent(t=0.0, condition=Condition(kind="last_search_found")),
        ElseEvent(t=1.0),
        EndIfEvent(t=2.0),
    ]
    steps = generate_steps(events)
    assert len(steps) == 3
    assert steps[0].text.startswith("IF ")
    assert steps[1].text == "ELSE:"
    assert steps[2].text == "END IF"


# -- Loop descriptions ---------------------------------------------------

def test_describe_loop_start_count_plural():
    evt = LoopStartEvent(kind="count", count=5)
    assert describe_event(evt).text == "REPEAT 5 times:"


def test_describe_loop_start_count_singular():
    evt = LoopStartEvent(kind="count", count=1)
    assert describe_event(evt).text == "REPEAT 1 time:"


def test_describe_loop_start_count_zero():
    evt = LoopStartEvent(kind="count", count=0)
    assert describe_event(evt).text == "REPEAT 0 times:"


def test_describe_loop_start_while():
    cond = Condition(kind="variable_compare", left_variable="status", operator="equals",
                      right_type="literal", right_value="Pending")
    evt = LoopStartEvent(kind="while", condition=cond)
    assert describe_event(evt).text == 'REPEAT WHILE {{status}} equals "Pending":'


def test_describe_loop_start_while_last_search_found():
    evt = LoopStartEvent(kind="while", condition=Condition(kind="last_search_not_found"))
    assert describe_event(evt).text == "REPEAT WHILE the last Screen IR/OCR search did NOT find its target:"


def test_describe_loop_start_for_each():
    evt = LoopStartEvent(kind="for_each", for_each_list_variable_name="files",
                          item_variable_name="file")
    assert describe_event(evt).text == "REPEAT for each item in {{files}} (as {{file}}):"


def test_describe_loop_start_count_with_index_variable():
    evt = LoopStartEvent(kind="count", count=3, index_variable_name="i")
    assert describe_event(evt).text == "REPEAT 3 times: [pass number in {{i}}]"


def test_describe_loop_start_while_with_index_variable():
    evt = LoopStartEvent(kind="while", condition=Condition(kind="last_search_found"),
                          index_variable_name="n")
    assert describe_event(evt).text == (
        "REPEAT WHILE the last Screen IR/OCR search found its target: [pass number in {{n}}]")


def test_describe_loop_start_for_each_with_index_variable():
    evt = LoopStartEvent(kind="for_each", for_each_list_variable_name="files",
                          item_variable_name="file", index_variable_name="n")
    assert describe_event(evt).text == (
        "REPEAT for each item in {{files}} (as {{file}}): [pass number in {{n}}]")


def test_describe_loop_start_no_index_variable_no_bracket_suffix():
    """The [pass number in ...] suffix must not appear at all when
    index_variable_name is blank -- confirms it's genuinely optional,
    not just an empty-looking bracket."""
    evt = LoopStartEvent(kind="count", count=2, index_variable_name="")
    assert "[pass number" not in describe_event(evt).text


def test_describe_loop_end():
    evt = LoopEndEvent()
    assert describe_event(evt).text == "END REPEAT"


def test_generate_steps_no_longer_drops_loop_events():
    """Same confirmed-and-fixed bug class as IfEvent/etc: an unhandled
    event type falls through describe_event's own final "return None",
    and generate_steps silently skips it -- meaning a loop would have
    been completely invisible in the Edit Task step list."""
    events = [
        LoopStartEvent(t=0.0, kind="count", count=3),
        LoopEndEvent(t=1.0),
    ]
    steps = generate_steps(events)
    assert len(steps) == 2
    assert steps[0].text == "REPEAT 3 times:"
    assert steps[1].text == "END REPEAT"
