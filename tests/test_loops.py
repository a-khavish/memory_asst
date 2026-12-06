"""
Tests for Api.insert_loop and loop-aware move/delete/indentation. See
events.py's own LoopStartEvent docstring for the full loops feature,
and test_conditional_logic.py for the equally-thorough conditional
tests this mirrors throughout.
"""

import memory_asst.webui_app as webui_app_mod
from memory_asst.webui_app import Api
from memory_asst.task import Task
from memory_asst.events import (
    SpecialActionEvent, IfEvent, ElseIfEvent, ElseEvent, EndIfEvent,
    LoopStartEvent, LoopEndEvent,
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


# -- insert_loop -------------------------------------------------------

def test_insert_loop_count(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=1.0, action_id="unmute"),
    ])
    result = api.insert_loop(1, "count", 5)
    assert result["ok"] is True

    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "loop_start", "loop_end", "special_action"]
    assert events[1].kind == "count"
    assert events[1].count == 5


def test_insert_loop_while(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "while", 1, condition_dict={
        "kind": "variable_compare", "left_variable": "status", "operator": "equals",
        "right_type": "literal", "right_value": "Pending",
    })
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert events[1].kind == "while"
    assert events[1].condition.left_variable == "status"


def test_insert_loop_negative_count_clamps_to_zero(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "count", -5)
    assert result["ok"] is True
    assert api._edit_loaded_task.events[1].count == 0


def test_insert_loop_rejects_unknown_kind(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "forever", 1)
    assert result["ok"] is False
    assert len(api._edit_loaded_task.events) == 1


def test_insert_loop_while_rejects_invalid_condition(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "while", 1, condition_dict={
        "kind": "variable_compare", "left_variable": "", "operator": "equals",
        "right_type": "literal", "right_value": "x",
    })
    assert result["ok"] is False
    assert len(api._edit_loaded_task.events) == 1


def test_insert_loop_count_invalid_value_rejected(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "count", "not a number")
    assert result["ok"] is False


def test_insert_loop_max_iterations_defaults_when_invalid(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "count", 5, max_iterations="not a number")
    assert result["ok"] is True
    assert api._edit_loaded_task.events[1].max_iterations == 1000


def test_insert_loop_max_iterations_clamped_to_at_least_one(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "count", 5, max_iterations=0)
    assert result["ok"] is True
    assert api._edit_loaded_task.events[1].max_iterations == 1


def test_insert_loop_both_markers_share_the_same_timestamp(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 3)
    events = api._edit_loaded_task.events
    assert events[1].t == events[2].t


def test_insert_loop_returns_false_with_no_loaded_task():
    api = Api()
    api._authenticated = True
    result = api.insert_loop(0, "count", 3)
    assert result["ok"] is False


# -- Move/delete safety for loops ---------------------------------------

def _build_loop_with_body(tmp_path, monkeypatch):
    """mute, LOOP_START(count=3), screenshot, LOOP_END, unmute."""
    api = _load_task(tmp_path, monkeypatch, [
        SpecialActionEvent(t=0.0, action_id="mute"),
        SpecialActionEvent(t=10.0, action_id="unmute"),
    ])
    api.insert_loop(1, "count", 3)
    api.insert_special_action(2, "screenshot")
    return api


def test_delete_via_loop_start_removes_whole_loop(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    events_before = api._edit_loaded_task.events
    assert _kinds(events_before) == ["special_action", "loop_start", "special_action", "loop_end", "special_action"]

    result = api.edit_delete_step(1)  # the LoopStartEvent's own visible step
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "special_action"]  # mute, unmute -- whole loop gone


def test_delete_via_loop_end_removes_whole_loop(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    loop_end_step_index = next(i for i, e in enumerate(events) if e.type == "loop_end")

    result = api.edit_delete_step(loop_end_step_index)
    assert result["ok"] is True
    assert _kinds(api._edit_loaded_task.events) == ["special_action", "special_action"]


def test_delete_step_inside_loop_body_unaffected_by_loop_structure(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    body_step_index = next(
        i for i, e in enumerate(events) if e.type == "special_action" and e.action_id == "screenshot")

    result = api.edit_delete_step(body_step_index)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "loop_start", "loop_end", "special_action"]


def test_delete_via_loop_start_removes_nested_content_too(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 3)         # outer loop
    api.insert_if_block(2, {"kind": "last_search_found"})  # nested inside the loop's own body
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "loop_start", "if", "end_if", "loop_end"]

    result = api.edit_delete_step(1)
    assert result["ok"] is True
    assert _kinds(api._edit_loaded_task.events) == ["special_action"]


def test_move_via_loop_start_moves_whole_loop_as_one_unit(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    result = api.edit_move_step(1, "down")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "special_action", "loop_start", "special_action", "loop_end"]


def test_move_via_loop_end_moves_whole_loop(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    loop_end_step_index = next(i for i, e in enumerate(events) if e.type == "loop_end")
    result = api.edit_move_step(loop_end_step_index, "down")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "special_action", "loop_start", "special_action", "loop_end"]


def test_move_loop_at_start_going_up_fails_cleanly(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(0, "count", 3)  # very first thing
    events_before = api._edit_loaded_task.events
    result = api.edit_move_step(0, "up")
    assert result["ok"] is False
    assert api._edit_loaded_task.events == events_before


def test_move_loop_at_end_going_down_fails_cleanly(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 3)  # very last thing
    events_before = api._edit_loaded_task.events
    result = api.edit_move_step(1, "down")
    assert result["ok"] is False
    assert api._edit_loaded_task.events == events_before


def test_move_nested_loop_stays_within_its_own_parent(tmp_path, monkeypatch):
    """A loop nested inside another loop's own body must move only
    within that parent, never escaping it."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 2)                 # outer loop_start/loop_end at steps 1/2
    api.insert_special_action(2, "screenshot")       # inside outer's body
    api.insert_loop(3, "count", 2)                   # nested loop, right after "screenshot"
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "loop_start", "special_action", "loop_start", "loop_end", "loop_end"]

    nested_loop_start_step_index = 3
    result = api.edit_move_step(nested_loop_start_step_index, "up")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "loop_start", "loop_start", "loop_end", "special_action", "loop_end"]


# -- Loop and conditional blocks interleaved -----------------------------

def test_loop_containing_if_block_delete_and_move_stay_independent(tmp_path, monkeypatch):
    """A loop and an if-block nested inside each other -- confirms
    each block type's own move/delete grouping stays correctly scoped
    to just its own structure, ignoring the OTHER kind of marker
    entirely."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 3)
    api.insert_if_block(2, {"kind": "last_search_found"})  # if-block inside the loop's own body
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "loop_start", "if", "end_if", "loop_end"]

    # Deleting the IF must remove JUST the if-block, leaving the
    # loop's own markers (now with an empty body) intact.
    if_step_index = next(i for i, e in enumerate(events) if e.type == "if")
    result = api.edit_delete_step(if_step_index)
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "loop_start", "loop_end"]


# -- Step-list indentation (shared depth counter across both block --
# -- types) --------------------------------------------------------------

def test_edit_conditional_depths_simple_loop(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    depths = api._edit_conditional_depths(events)
    kinds_and_depths = list(zip(_kinds(events), depths))
    assert kinds_and_depths == [
        ("special_action", 0), ("loop_start", 0), ("special_action", 1),
        ("loop_end", 0), ("special_action", 0),
    ]


def test_edit_conditional_depths_loop_containing_if_block_stack(tmp_path, monkeypatch):
    """Nesting from BOTH a loop and an if-block must stack together in
    the SAME depth counter, not track independently."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 3)
    api.insert_if_block(2, {"kind": "last_search_found"})
    api.insert_special_action(3, "screenshot")  # inside BOTH the loop's and the if's own body
    events = api._edit_loaded_task.events
    depths = api._edit_conditional_depths(events)
    kinds_and_depths = list(zip(_kinds(events), depths))
    assert kinds_and_depths == [
        ("special_action", 0),  # mute
        ("loop_start", 0),      # loop marker -- outer level
        ("if", 1),              # if marker -- one level in (inside the loop's own body)
        ("special_action", 2),  # screenshot -- two levels in (inside BOTH)
        ("end_if", 1),          # if's own end -- back to the loop's own body level
        ("loop_end", 0),        # loop's own end -- back to outer level
    ]


def test_edit_step_dict_includes_loop_flags(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    loop_start_step_index = next(i for i, e in enumerate(events) if e.type == "loop_start")
    loop_end_step_index = next(i for i, e in enumerate(events) if e.type == "loop_end")

    depths = api._edit_conditional_depths(events)
    start_dict = api._edit_step_dict(loop_start_step_index, depths)
    assert start_dict["isLoopStartEvent"] is True
    assert start_dict["isLoopEndEvent"] is False
    assert start_dict["isIfEvent"] is False

    end_dict = api._edit_step_dict(loop_end_step_index, depths)
    assert end_dict["isLoopEndEvent"] is True
    assert end_dict["isLoopStartEvent"] is False


def test_edit_state_dict_includes_loop_depth_per_step(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    state = api._edit_state_dict()
    depths = [s["conditionalDepth"] for s in state["steps"]]
    assert depths == [0, 0, 1, 0, 0]


# -- Overview tree (flowchart-style rendering data) -----------------------

def test_overview_tree_simple_loop(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    tree = api._build_task_overview_tree(api._edit_loaded_task.events)

    # mute, loop, unmute
    assert len(tree["children"]) == 3
    loop_node = tree["children"][1]
    assert loop_node["type"] == "loop"
    assert loop_node["label"].startswith("REPEAT ")
    assert len(loop_node["children"]) == 1
    assert loop_node["children"][0]["type"] == "step"
    assert loop_node["children"][0]["text"] == "Screenshot."


def test_overview_tree_nested_loop_inside_loop(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 2)
    api.insert_loop(2, "count", 3)  # nested, inside the outer loop's own body
    tree = api._build_task_overview_tree(api._edit_loaded_task.events)

    outer = tree["children"][1]
    assert outer["type"] == "loop"
    assert len(outer["children"]) == 1
    inner = outer["children"][0]
    assert inner["type"] == "loop"
    assert inner["children"] == []


def test_overview_tree_loop_containing_if_block(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 3)
    api.insert_if_block(2, {"kind": "last_search_found"})
    tree = api._build_task_overview_tree(api._edit_loaded_task.events)

    loop_node = tree["children"][1]
    assert loop_node["type"] == "loop"
    assert len(loop_node["children"]) == 1
    if_node = loop_node["children"][0]
    assert if_node["type"] == "if_block"


def test_overview_tree_if_block_containing_loop(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_if_block(1, {"kind": "last_search_found"})
    api.insert_loop(2, "count", 3)  # inside the if-branch's own body
    tree = api._build_task_overview_tree(api._edit_loaded_task.events)

    if_node = tree["children"][1]
    assert if_node["type"] == "if_block"
    if_branch_children = if_node["branches"][0]["children"]
    assert len(if_branch_children) == 1
    assert if_branch_children[0]["type"] == "loop"


def test_overview_tree_loop_label_matches_step_list_text(tmp_path, monkeypatch):
    api = _build_loop_with_body(tmp_path, monkeypatch)
    events = api._edit_loaded_task.events
    loop_start_event = next(e for e in events if e.type == "loop_start")

    tree = api._build_task_overview_tree(events)
    loop_node = tree["children"][1]
    assert loop_node["label"] == loop_start_event.description


def test_overview_tree_multiple_sibling_loops_at_top_level(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    api.insert_loop(1, "count", 2)
    api.insert_loop(3, "count", 5)  # separate, AFTER the first loop's own end
    events = api._edit_loaded_task.events
    assert _kinds(events) == ["special_action", "loop_start", "loop_end", "loop_start", "loop_end"]

    tree = api._build_task_overview_tree(events)
    assert len(tree["children"]) == 3  # mute, loop1, loop2
    assert tree["children"][1]["type"] == "loop"
    assert tree["children"][2]["type"] == "loop"
    assert tree["children"][1]["label"] != tree["children"][2]["label"]


# -- insert_loop: index variable + for_each ------------------------------
# See events.py's own LoopStartEvent docstring for the full feature.

def test_insert_loop_count_with_index_variable(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "count", 3, index_variable_name="i")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert events[1].index_variable_name == "i"


def test_insert_loop_index_variable_rejects_invalid_characters(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "count", 3, index_variable_name="bad name!")
    assert result["ok"] is False
    assert len(api._edit_loaded_task.events) == 1


def test_insert_loop_index_variable_blank_is_fine(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "count", 3, index_variable_name="")
    assert result["ok"] is True
    assert api._edit_loaded_task.events[1].index_variable_name == ""


def test_insert_loop_for_each(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "for_each", 1,
                              for_each_list_variable_name="files", item_variable_name="file")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert events[1].kind == "for_each"
    assert events[1].for_each_list_variable_name == "files"
    assert events[1].item_variable_name == "file"


def test_insert_loop_for_each_with_index_variable(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "for_each", 1, for_each_list_variable_name="files",
                              item_variable_name="file", index_variable_name="n")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert events[1].index_variable_name == "n"
    assert events[1].for_each_list_variable_name == "files"


def test_insert_loop_for_each_requires_both_names(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "for_each", 1, for_each_list_variable_name="files",
                              item_variable_name="")
    assert result["ok"] is False
    assert len(api._edit_loaded_task.events) == 1

    result2 = api.insert_loop(1, "for_each", 1, for_each_list_variable_name="",
                               item_variable_name="file")
    assert result2["ok"] is False
    assert len(api._edit_loaded_task.events) == 1


def test_insert_loop_for_each_rejects_invalid_list_variable_name(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "for_each", 1, for_each_list_variable_name="bad name",
                              item_variable_name="file")
    assert result["ok"] is False


def test_insert_loop_for_each_rejects_invalid_item_variable_name(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "for_each", 1, for_each_list_variable_name="files",
                              item_variable_name="bad name")
    assert result["ok"] is False


def test_insert_loop_count_ignores_for_each_fields_if_somehow_passed(tmp_path, monkeypatch):
    """Defensive: a "count" loop should never end up with stray
    for_each fields even if a malformed/unexpected call passed them
    in -- they're simply not this kind's own concern."""
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "count", 3, for_each_list_variable_name="stray",
                              item_variable_name="also_stray")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert events[1].for_each_list_variable_name == ""
    assert events[1].item_variable_name == ""


def test_insert_loop_while_ignores_for_each_fields(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "while", 1, condition_dict={"kind": "last_search_found"},
                              for_each_list_variable_name="stray", item_variable_name="also_stray")
    assert result["ok"] is True
    events = api._edit_loaded_task.events
    assert events[1].for_each_list_variable_name == ""
    assert events[1].item_variable_name == ""


def test_insert_loop_unknown_kind_including_for_each_typo(tmp_path, monkeypatch):
    api = _load_task(tmp_path, monkeypatch, [SpecialActionEvent(t=0.0, action_id="mute")])
    result = api.insert_loop(1, "foreach", 1)  # missing underscore -- not a real kind
    assert result["ok"] is False
