"""
Tests for Api.insert_if_block/insert_else_branch -- building an if/
else-if/else block from Edit Task. See events.py's own IfEvent
docstring for the full conditional/branching feature.
"""

import memory_asst.webui_app as webui_app_mod
from memory_asst.webui_app import Api
from memory_asst.task import Task
from memory_asst.events import (
    SpecialActionEvent, IfEvent, ElseIfEvent, ElseEvent, EndIfEvent,
)


def _load_task(tmp_path, monkeypatch, events, name="my_task"):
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


def _kinds(events):
    return [e.type for e in events]


# -- insert_if_block ---------------------------------------------------

def test_insert_if_block_last_search_found(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    result = api.insert_if_block(1, {"kind": "last_search_found"})
    assert result["ok"] is True

    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "end_if", "special_action"]
    assert events[1].condition.kind == "last_search_found"


def test_insert_if_block_variable_compare(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(1, {
        "kind": "variable_compare", "left_variable": "price", "operator": "greater_than",
        "right_type": "literal", "right_value": "100",
    })
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert isinstance(events[1], IfEvent)
    assert events[1].condition.left_variable == "price"
    assert events[1].condition.operator == "greater_than"
    assert events[1].condition.right_value == "100"


def test_insert_if_block_at_the_end(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(1, {"kind": "last_search_found"})
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert len(events) == 3
    assert isinstance(events[1], IfEvent)
    assert isinstance(events[2], EndIfEvent)


def test_insert_if_block_at_the_very_beginning(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(0, {"kind": "last_search_found"})
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["if", "end_if", "special_action"]


def test_insert_if_block_rejects_empty_variable_name(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(1, {
        "kind": "variable_compare", "left_variable": "", "operator": "equals",
        "right_type": "literal", "right_value": "x",
    })
    assert result["ok"] is False
    assert len(api._edit_loaded_task.events) == 1  # unchanged


def test_insert_if_block_rejects_invalid_variable_name_characters(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(1, {
        "kind": "variable_compare", "left_variable": "bad name!", "operator": "equals",
        "right_type": "literal", "right_value": "x",
    })
    assert result["ok"] is False


def test_insert_if_block_rejects_unknown_operator(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(1, {
        "kind": "variable_compare", "left_variable": "x", "operator": "made_up_operator",
        "right_type": "literal", "right_value": "y",
    })
    assert result["ok"] is False


def test_insert_if_block_allows_empty_literal_right_value(tmp_path, monkeypatch):
    """Comparing a variable against an empty string is a real, valid
    use -- e.g. confirming a captured field was left blank."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(1, {
        "kind": "variable_compare", "left_variable": "x", "operator": "equals",
        "right_type": "literal", "right_value": "",
    })
    assert result["ok"] is True


def test_insert_if_block_variable_vs_variable(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(1, {
        "kind": "variable_compare", "left_variable": "price", "operator": "greater_than",
        "right_type": "variable", "right_value": "minimum",
    })
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert events[1].condition.right_type == "variable"
    assert events[1].condition.right_value == "minimum"


def test_insert_if_block_rejects_empty_right_variable_name(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_if_block(1, {
        "kind": "variable_compare", "left_variable": "price", "operator": "greater_than",
        "right_type": "variable", "right_value": "",
    })
    assert result["ok"] is False


def test_insert_if_block_both_markers_share_the_same_timestamp(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    events = api._edit_loaded_task.events
    assert events[1].t == events[2].t


def test_insert_if_block_returns_false_with_no_loaded_task():
    api = Api()
    api._authenticated = True
    result = api.insert_if_block(0, {"kind": "last_search_found"})
    assert result["ok"] is False


# -- insert_else_branch --------------------------------------------------

def test_insert_else_branch_unconditional(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    # step 1 is now the IfEvent's own visible step
    result = api.insert_else_branch(1, is_else_if=False)
    assert result["ok"] is True

    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "else", "end_if"]


def test_insert_else_branch_else_if(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    result = api.insert_else_branch(1, is_else_if=True, condition_dict={
        "kind": "variable_compare", "left_variable": "status", "operator": "equals",
        "right_type": "literal", "right_value": "Pending",
    })
    assert result["ok"] is True

    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "else_if", "end_if"]
    assert events[2].condition.left_variable == "status"


def test_insert_else_branch_multiple_else_ifs_stack_in_order(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    api.insert_else_branch(1, is_else_if=True, condition_dict={
        "kind": "variable_compare", "left_variable": "status", "operator": "equals",
        "right_type": "literal", "right_value": "A",
    })
    api.insert_else_branch(1, is_else_if=True, condition_dict={
        "kind": "variable_compare", "left_variable": "status", "operator": "equals",
        "right_type": "literal", "right_value": "B",
    })
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "else_if", "else_if", "end_if"]
    assert events[2].condition.right_value == "A"
    assert events[3].condition.right_value == "B"


def test_insert_else_branch_else_if_then_else_lands_correctly(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    api.insert_else_branch(1, is_else_if=True, condition_dict={
        "kind": "variable_compare", "left_variable": "x", "operator": "equals",
        "right_type": "literal", "right_value": "a",
    })
    api.insert_else_branch(1, is_else_if=False)
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "else_if", "else", "end_if"]


def test_insert_else_branch_refuses_after_existing_else(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    api.insert_else_branch(1, is_else_if=False)  # add the ELSE
    result = api.insert_else_branch(1, is_else_if=True, condition_dict={
        "kind": "last_search_found",
    })
    assert result["ok"] is False
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "else", "end_if"]  # unchanged


def test_insert_else_branch_refuses_non_if_step(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_else_branch(0, is_else_if=False)
    assert result["ok"] is False


def test_insert_else_branch_rejects_invalid_condition_for_else_if(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    result = api.insert_else_branch(1, is_else_if=True, condition_dict={
        "kind": "variable_compare", "left_variable": "", "operator": "equals",
        "right_type": "literal", "right_value": "x",
    })
    assert result["ok"] is False
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "end_if"]  # unchanged


def test_insert_else_branch_ignores_nested_block_own_else(tmp_path, monkeypatch):
    """A nested if-block's own ElseEvent (a completely different
    chain) must not be mistaken for the OUTER block already having one
    -- depth tracking must correctly separate the two."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})  # outer if/end_if at steps 1/2
    # Insert a NESTED if/end_if INSIDE the outer block (position 2 == right before outer's own end_if)
    api.insert_if_block(2, {"kind": "last_search_found"})
    # Give the nested block its own ELSE.
    api.insert_else_branch(2, is_else_if=False)

    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "if", "else", "end_if", "end_if"]

    # The OUTER if-block (step 1) still has no ELSE of its own --
    # adding one should succeed.
    result = api.insert_else_branch(1, is_else_if=False)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "if", "else", "end_if", "else", "end_if"]


# -- Move/delete safety for conditional blocks ------------------------
# Confirmed real risk, fixed here: before this, deleting just an
# IfEvent (via the pre-existing, block-unaware edit_delete_step) would
# have orphaned its own EndIfEvent, silently corrupting the block --
# see webui_app.py's own _edit_conditional_group_span/
# _edit_conditional_whole_block_span docstrings for the full design
# (DELETE is per-branch granular for ElseIfEvent/ElseEvent; MOVE
# always moves the whole block regardless of which marker was
# clicked).

def _build_if_elif_else_block(tmp_path, monkeypatch):
    """mute, IF, TypedText(if-body), ELIF, TypedText(elif-body), ELSE,
    TypedText(else-body), END_IF, unmute."""
    from memory_asst.events import TypedTextEvent
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=10.0, action_id="unmute"),
    ])
    api.insert_if_block(1, {"kind": "last_search_found"})
    api.insert_special_action(2, "screenshot")  # if-body placeholder-ish content
    api.insert_else_branch(1, is_else_if=True, condition_dict={
        "kind": "variable_compare", "left_variable": "x", "operator": "equals",
        "right_type": "literal", "right_value": "y",
    })
    api.insert_else_branch(1, is_else_if=False)
    return api


# -- DELETE ----------------------------------------------------------------

def test_delete_via_if_event_removes_whole_block(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events_before = api._edit_loaded_task.events
    assert _kinds(events_before) == [
        "special_action", "if", "special_action", "else_if", "else", "end_if", "special_action"]

    result = api.edit_delete_step(1)  # the IfEvent's own visible step
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "special_action"]  # mute, unmute -- whole block gone


def test_delete_via_end_if_event_removes_whole_block(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    end_if_step_index = next(i for i, e in enumerate(events) if e.type == "end_if")
    # step index == event index here since every event so far is its own visible step
    result = api.edit_delete_step(end_if_step_index)
    assert result["ok"] is True
    assert _kinds(api._edit_loaded_task.events) == ["special_action", "special_action"]


def test_delete_via_else_if_removes_only_that_branch(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    else_if_step_index = next(i for i, e in enumerate(events) if e.type == "else_if")

    result = api.edit_delete_step(else_if_step_index)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    # The elif branch (marker + its own body) is gone; if-branch and
    # else-branch, and the block's own start/end, are all untouched.
    assert _kinds(events) == ["special_action", "if", "special_action", "else", "end_if", "special_action"]


def test_delete_via_else_removes_only_that_branch(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    else_step_index = next(i for i, e in enumerate(events) if e.type == "else")

    result = api.edit_delete_step(else_step_index)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == [
        "special_action", "if", "special_action", "else_if", "end_if", "special_action"]


def test_delete_step_inside_branch_body_unaffected_by_block_structure(tmp_path, monkeypatch):
    """An ordinary step living inside a branch's own body deletes
    normally -- the surrounding block's own markers are completely
    untouched."""
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    if_body_step_index = next(
        i for i, e in enumerate(events) if e.type == "special_action" and e.action_id == "screenshot")

    result = api.edit_delete_step(if_body_step_index)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "else_if", "else", "end_if", "special_action"]


def test_delete_via_if_event_removes_nested_block_content_too(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})  # outer if/end_if
    api.insert_if_block(2, {"kind": "last_search_found"})  # nested if/end_if inside outer's own body
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "if", "end_if", "end_if"]

    result = api.edit_delete_step(1)  # delete the OUTER if
    assert result["ok"] is True
    assert _kinds(api._edit_loaded_task.events) == ["special_action"]  # everything nested is gone too


def test_delete_via_else_if_ignores_nested_block_own_markers(tmp_path, monkeypatch):
    """The per-branch deletion's own forward scan must correctly skip
    over a NESTED block's own markers (which are not siblings of the
    outer branch being deleted), not stop early at the nested block's
    own end_if or accidentally include only PART of it."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    api.insert_else_branch(1, is_else_if=True, condition_dict={"kind": "last_search_found"})
    # step 2 is the else_if's own visible step; put a NESTED if/end_if right after it (inside its body).
    api.insert_if_block(3, {"kind": "last_search_found"})
    api.insert_else_branch(1, is_else_if=False)  # the outer block's own final ELSE
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "else_if", "if", "end_if", "else", "end_if"]

    else_if_step_index = next(i for i, e in enumerate(events) if e.type == "else_if")
    result = api.edit_delete_step(else_if_step_index)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    # The else_if branch AND its own fully-nested if/end_if are both
    # gone; the outer block's own else/end_if survive untouched.
    assert _kinds(events) == ["special_action", "if", "else", "end_if"]


# -- MOVE --------------------------------------------------------------

def test_move_via_if_event_moves_whole_block_as_one_unit(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    result = api.edit_move_step(1, "down")  # the IfEvent's own visible step, moving down past... nothing adjacent outside the block at step 1's own boundary going down (it's immediately followed by its own body) -- so "down" here swaps with whatever sits immediately after the WHOLE block.
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    # The whole if/elif/else/end_if block swapped with the trailing "unmute".
    assert _kinds(events) == ["special_action", "special_action", "if", "special_action", "else_if", "else", "end_if"]


def test_move_via_end_if_event_moves_whole_block(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    end_if_step_index = next(i for i, e in enumerate(events) if e.type == "end_if")
    result = api.edit_move_step(end_if_step_index, "down")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "special_action", "if", "special_action", "else_if", "else", "end_if"]


def test_move_via_else_if_moves_whole_block_not_just_that_branch(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    else_if_step_index = next(i for i, e in enumerate(events) if e.type == "else_if")
    result = api.edit_move_step(else_if_step_index, "down")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    # The WHOLE block moved (branch order within the chain is
    # unchanged) -- not just the elif branch relocating within its own chain.
    assert _kinds(events) == ["special_action", "special_action", "if", "special_action", "else_if", "else", "end_if"]


def test_move_via_else_moves_whole_block(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    else_step_index = next(i for i, e in enumerate(events) if e.type == "else")
    result = api.edit_move_step(else_step_index, "down")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "special_action", "if", "special_action", "else_if", "else", "end_if"]


def test_move_block_up_swaps_with_leading_neighbor(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    result = api.edit_move_step(1, "up")  # the IfEvent's own step, moving up
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["if", "special_action", "else_if", "else", "end_if", "special_action", "special_action"]


def test_move_block_at_start_going_up_fails_cleanly(tmp_path, monkeypatch):
    from memory_asst.events import TypedTextEvent
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(0, {"kind": "last_search_found"})  # block is now the very first thing
    events_before = api._edit_loaded_task.events
    result = api.edit_move_step(0, "up")
    assert result["ok"] is False
    assert api._edit_loaded_task.events == events_before  # unchanged


def test_move_block_at_end_going_down_fails_cleanly(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})  # block is now the very last thing
    events_before = api._edit_loaded_task.events
    result = api.edit_move_step(1, "down")
    assert result["ok"] is False
    assert api._edit_loaded_task.events == events_before


def test_move_nested_block_moves_only_within_its_own_parent_not_the_outer_block(tmp_path, monkeypatch):
    """The NESTED block's own IfEvent must resolve to just the inner
    block's own span -- not accidentally widen to the outer block it
    happens to live inside."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})  # outer if/end_if at steps 1/2
    api.insert_special_action(2, "screenshot")  # give the outer block SOME body before the nested block
    # events so far: mute, if, screenshot, end_if -- steps: mute=0, if=1, screenshot=2, end_if=3
    api.insert_if_block(3, {"kind": "last_search_found"})  # nested if/end_if, right after "screenshot" (before step 3, the outer end_if)
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "special_action", "if", "end_if", "end_if"]

    nested_if_step_index = 3
    result = api.edit_move_step(nested_if_step_index, "up")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    # The nested if/end_if swapped with "screenshot" -- staying fully
    # INSIDE the outer block the whole time, not escaping it.
    assert _kinds(events) == ["special_action", "if", "if", "end_if", "special_action", "end_if"]


# -- Step-list indentation/marker flags ---------------------------------

def test_edit_conditional_depths_flat_task_all_zero(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    depths = api._edit_conditional_depths(api._edit_loaded_task.events)
    assert depths == [0, 0]


def test_edit_conditional_depths_simple_if_else(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    depths = api._edit_conditional_depths(events)
    # mute(0), if(0), screenshot(1), else_if(0), else(0), end_if(0), unmute(0)
    kinds_and_depths = list(zip(_kinds(events), depths))
    assert kinds_and_depths == [
        ("special_action", 0), ("if", 0), ("special_action", 1),
        ("else_if", 0), ("else", 0), ("end_if", 0), ("special_action", 0),
    ]


def test_edit_conditional_depths_nested_block(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    api.insert_special_action(2, "screenshot")  # inside outer, before nested
    api.insert_if_block(3, {"kind": "last_search_found"})  # nested if/end_if
    events = api._edit_loaded_task.events
    depths = api._edit_conditional_depths(events)
    kinds_and_depths = list(zip(_kinds(events), depths))
    assert kinds_and_depths == [
        ("special_action", 0),  # mute
        ("if", 0),              # outer if
        ("special_action", 1),  # screenshot -- inside outer's body
        ("if", 1),              # nested if -- itself at outer's body depth
        ("end_if", 1),          # nested end_if -- matches nested if's own depth
        ("end_if", 0),          # outer end_if
    ]


def test_edit_step_dict_includes_conditional_flags(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    if_step_index = next(i for i, e in enumerate(events) if e.type == "if")
    else_if_step_index = next(i for i, e in enumerate(events) if e.type == "else_if")
    else_step_index = next(i for i, e in enumerate(events) if e.type == "else")
    end_if_step_index = next(i for i, e in enumerate(events) if e.type == "end_if")

    if_dict = api._edit_step_dict(if_step_index, api._edit_conditional_depths(events))
    assert if_dict["isIfEvent"] is True
    assert if_dict["isElseIfEvent"] is False
    assert if_dict["isElseEvent"] is False
    assert if_dict["isEndIfEvent"] is False

    else_if_dict = api._edit_step_dict(else_if_step_index, api._edit_conditional_depths(events))
    assert else_if_dict["isElseIfEvent"] is True

    else_dict = api._edit_step_dict(else_step_index, api._edit_conditional_depths(events))
    assert else_dict["isElseEvent"] is True

    end_if_dict = api._edit_step_dict(end_if_step_index, api._edit_conditional_depths(events))
    assert end_if_dict["isEndIfEvent"] is True


def test_edit_state_dict_includes_conditional_depth_per_step(tmp_path, monkeypatch):
    """End-to-end through the real _edit_state_dict -- confirms
    conditionalDepth actually reaches the steps list a person would
    see, not just the lower-level helper functions in isolation."""
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    state = api._edit_state_dict()
    steps = state["steps"]
    depths = [s["conditionalDepth"] for s in steps]
    assert depths == [0, 0, 1, 0, 0, 0, 0]


def test_edit_step_dict_ordinary_step_has_zero_depth_and_no_conditional_flags(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    d = api._edit_step_dict(0, api._edit_conditional_depths(api._edit_loaded_task.events))
    assert d["conditionalDepth"] == 0
    assert d["isIfEvent"] is False
    assert d["isElseIfEvent"] is False
    assert d["isElseEvent"] is False
    assert d["isEndIfEvent"] is False


# -- Overview tree (flowchart-style rendering data) --------------------
# See webui_app.py's own _build_task_overview_tree/get_edit_task_overview
# docstrings for the full feature.

def test_overview_tree_flat_task(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    tree = api._build_task_overview_tree(api._edit_loaded_task.events)
    assert tree["type"] == "sequence"
    assert len(tree["children"]) == 2
    assert all(c["type"] == "step" for c in tree["children"])
    assert tree["children"][0]["stepIndex"] == 0
    assert tree["children"][1]["stepIndex"] == 1


def test_overview_tree_simple_if_else(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    tree = api._build_task_overview_tree(api._edit_loaded_task.events)

    # mute, if_block, unmute
    assert len(tree["children"]) == 3
    assert tree["children"][0]["type"] == "step"
    block = tree["children"][1]
    assert block["type"] == "if_block"
    assert tree["children"][2]["type"] == "step"

    assert len(block["branches"]) == 3  # if, else_if, else
    assert block["branches"][0]["label"].startswith("IF ")
    assert block["branches"][1]["label"].startswith("ELSE IF ")
    assert block["branches"][2]["label"] == "ELSE:"

    # The if-branch's own body has exactly the "screenshot" step.
    if_branch_children = block["branches"][0]["children"]
    assert len(if_branch_children) == 1
    assert if_branch_children[0]["type"] == "step"
    assert if_branch_children[0]["text"] == "Screenshot."

    # elif/else branches are empty (nothing was inserted into them).
    assert block["branches"][1]["children"] == []
    assert block["branches"][2]["children"] == []


def test_overview_tree_nested_block_appears_inside_parent_branch(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    api.insert_if_block(2, {"kind": "last_search_not_found"})  # nested, inside outer's own if-branch
    tree = api._build_task_overview_tree(api._edit_loaded_task.events)

    outer_block = tree["children"][1]
    assert outer_block["type"] == "if_block"
    outer_if_branch_children = outer_block["branches"][0]["children"]
    assert len(outer_if_branch_children) == 1
    nested_block = outer_if_branch_children[0]
    assert nested_block["type"] == "if_block"
    assert len(nested_block["branches"]) == 1  # just the nested IF, no elif/else
    assert nested_block["branches"][0]["children"] == []


def test_overview_tree_labels_match_step_list_text_exactly(tmp_path, monkeypatch):
    """Confirms the overview's own branch labels are the SAME text the
    step list shows -- not a separately generated, possibly
    inconsistent description."""
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    if_event = next(e for e in events if e.type == "if")

    tree = api._build_task_overview_tree(events)
    block = tree["children"][1]
    assert block["branches"][0]["label"] == if_event.description


def test_get_edit_task_overview_returns_ok_and_tree(tmp_path, monkeypatch):
    api = _build_if_elif_else_block(tmp_path, monkeypatch)
    result = api.get_edit_task_overview()
    assert result["ok"] is True
    assert result["tree"]["type"] == "sequence"
    assert len(result["tree"]["children"]) == 3


def test_get_edit_task_overview_returns_false_with_no_loaded_task():
    api = Api()
    api._authenticated = True
    result = api.get_edit_task_overview()
    assert result["ok"] is False


def test_overview_tree_multiple_sibling_if_blocks_at_top_level(tmp_path, monkeypatch):
    """Two SEPARATE, unrelated if-blocks (not nested in each other) at
    the top level must each become their own if_block node -- not
    accidentally merged or mistaken for one nested inside the other."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})   # first block: steps 1-2
    api.insert_if_block(3, {"kind": "last_search_not_found"})  # second block: steps 3-4, AFTER the first's own end_if
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "if", "end_if", "if", "end_if"]

    tree = api._build_task_overview_tree(events)
    assert len(tree["children"]) == 3  # mute, block1, block2
    assert tree["children"][1]["type"] == "if_block"
    assert tree["children"][2]["type"] == "if_block"
    assert tree["children"][1]["branches"][0]["label"] != tree["children"][2]["branches"][0]["label"]
