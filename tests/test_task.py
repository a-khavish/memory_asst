import json
from pathlib import Path

import pytest

from memory_asst.events import ClickEvent, TypedTextEvent, ElementContext
from memory_asst.task import Task, snapshot_known_locations, known_locations_changed


def make_sample_events():
    ctx = ElementContext(app_name="Notepad", window_title="Untitled",
                          element_name="Save", element_role="button")
    return [
        ClickEvent(t=0.0, x=800, y=15, pressed=True, context=ctx),
        TypedTextEvent(t=0.5, text="hello memory_asst"),
        ClickEvent(t=1.0, x=200, y=300, pressed=True, context=None),  # low-confidence
    ]


def test_save_and_load_roundtrip(tmp_path):
    task = Task(make_sample_events(), name="sample")
    path = tmp_path / "task.json"
    task.save(path)

    assert path.exists()
    raw = json.loads(path.read_text())
    assert raw["format_version"] == 1
    assert raw["name"] == "sample"
    assert len(raw["events"]) == 3

    loaded = Task.load(path)
    assert loaded.name == "sample"
    assert len(loaded.events) == 3
    assert isinstance(loaded.events[0], ClickEvent)
    assert loaded.events[0].context.element_name == "Save"


def test_describe_generates_markdown():
    task = Task(make_sample_events(), name="sample")
    md = task.describe()
    assert "# sample" in md
    assert "Save" in md
    assert "hello memory_asst" in md


def test_low_confidence_steps_detected():
    task = Task(make_sample_events())
    task.generate_description()
    low = task.low_confidence_steps()
    assert len(low) == 1
    assert low[0].index == 3  # third event, the context-less click


def test_edit_step_updates_text_and_event():
    task = Task(make_sample_events())
    task.generate_description()
    assert len(task.low_confidence_steps()) == 1  # sanity check before edit
    task.edit_step(3, "Clicked the hidden export icon")
    assert task.events[2].description == "Clicked the hidden export icon"
    assert any(s.text == "Clicked the hidden export icon" for s in task._steps)
    # a human-corrected step is trusted, so it should drop off the review list
    assert len(task.low_confidence_steps()) == 0


def test_edit_step_invalid_index_raises():
    task = Task(make_sample_events())
    task.generate_description()
    with pytest.raises(IndexError):
        task.edit_step(999, "nope")


def test_load_rejects_wrong_format_version(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"format_version": 999, "events": []}))
    with pytest.raises(ValueError):
        Task.load(path)


def test_task_default_name_and_created_at():
    task = Task(make_sample_events())
    assert task.name == "untitled_task"
    assert task.created_at  # non-empty ISO timestamp string


def test_record_delay_defaults_to_zero():
    task = Task(make_sample_events())
    assert task.record_delay == 0.0


def test_record_delay_roundtrips_through_save_load(tmp_path):
    task = Task(make_sample_events(), name="sample", record_delay=15.0)
    path = tmp_path / "task.json"
    task.save(path)

    raw = json.loads(path.read_text())
    assert raw["record_delay"] == 15.0

    loaded = Task.load(path)
    assert loaded.record_delay == 15.0


def test_load_defaults_record_delay_for_older_files_without_it(tmp_path):
    path = tmp_path / "old_task.json"
    path.write_text(json.dumps({
        "format_version": 1, "name": "old", "created_at": "2020-01-01",
        "events": [],
        # no "record_delay" key -- simulates a file saved before this feature
    }))
    loaded = Task.load(path)
    assert loaded.record_delay == 0.0


def test_play_applies_record_delay_by_default(monkeypatch):
    task = Task([], record_delay=2.0)
    slept = []
    monkeypatch.setattr("memory_asst.task.time.sleep", lambda s: slept.append(s))
    task.play(times=1)
    assert slept and abs(slept[0] - 2.0) < 0.001


def test_play_skips_record_delay_when_disabled(monkeypatch):
    task = Task([], record_delay=2.0)
    slept = []
    monkeypatch.setattr("memory_asst.task.time.sleep", lambda s: slept.append(s))
    task.play(times=1, apply_record_delay=False)
    assert slept == []


def test_play_scales_record_delay_by_speed(monkeypatch):
    task = Task([], record_delay=10.0)
    slept = []
    monkeypatch.setattr("memory_asst.task.time.sleep", lambda s: slept.append(s))
    task.play(times=1, speed=2.0)
    assert slept and abs(slept[0] - 5.0) < 0.001


# -- review_interactively -----------------------------------------------

def _make_click_heavy_task(num_clicks=15):
    events = []
    for i in range(num_clicks):
        events.append(ClickEvent(t=float(i), x=i, y=i, pressed=True, context=None))
        events.append(ClickEvent(t=float(i) + 0.1, x=i, y=i, pressed=False, context=None))
    return Task(events, name="click_heavy")


def test_review_interactively_prompts_once_per_step():
    task = _make_click_heavy_task(num_clicks=5)
    task.generate_description()
    # Both the press AND the release of each click are now their own
    # describable step (see describe.py) -- 5 clicks means 10 steps to
    # review, not 5.
    answers = iter([""] * 10)  # keep every default
    prompts = []
    task.review_interactively(
        input_func=lambda prompt: (prompts.append(prompt), next(answers))[1],
        print_func=lambda *a: None,
    )
    assert len(prompts) == 10


def test_review_interactively_announces_step_count_upfront():
    task = _make_click_heavy_task(num_clicks=15)
    task.generate_description()
    printed = []
    task.review_interactively(
        input_func=lambda prompt: "",
        print_func=lambda *a: printed.append(" ".join(str(x) for x in a)),
    )
    # 15 clicks -> 30 steps (press + release each now describable --
    # see describe.py), so the upfront count announced should be 30,
    # not 15.
    assert any("30" in line for line in printed)


def test_review_interactively_q_stops_early_and_keeps_defaults(monkeypatch):
    """Reproduces the reported 'looked like a hang' scenario: a
    recording with many click steps used to force the user through
    every single prompt with no way out short of killing the process.
    Typing 'q' at any point must stop immediately."""
    task = _make_click_heavy_task(num_clicks=15)
    task.generate_description()
    call_count = {"n": 0}

    def fake_input(prompt):
        call_count["n"] += 1
        if call_count["n"] == 3:
            return "q"
        return ""

    task.review_interactively(input_func=fake_input, print_func=lambda *a: None)
    # Stopped after the 3rd prompt -- never asked about steps 4-15.
    assert call_count["n"] == 3


def test_review_interactively_no_steps_to_review_does_not_prompt():
    task = Task([TypedTextEvent(t=0.0, text="hello")], name="no_clicks")
    task.generate_description()
    calls = []
    task.review_interactively(
        input_func=lambda prompt: calls.append(prompt) or "",
        print_func=lambda *a: None,
    )
    assert calls == []


# -- priority ---------------------------------------------------------------

def test_default_priority_is_low():
    task = Task(make_sample_events(), name="t")
    assert task.priority == "low"


def test_valid_priority_is_kept():
    from memory_asst.task import PRIORITY_LEVELS
    for level in PRIORITY_LEVELS:
        task = Task(make_sample_events(), name="t", priority=level)
        assert task.priority == level


def test_invalid_priority_falls_back_to_low():
    task = Task(make_sample_events(), name="t", priority="not-a-real-priority")
    assert task.priority == "low"


def test_priority_roundtrips_through_save_and_load(tmp_path):
    task = Task(make_sample_events(), name="t", priority="extreme")
    path = tmp_path / "task.json"
    task.save(path)
    loaded = Task.load(path)
    assert loaded.priority == "extreme"


def test_priority_included_in_to_dict():
    task = Task(make_sample_events(), name="t", priority="high")
    assert task.to_dict()["priority"] == "high"


def test_loading_a_task_file_with_no_priority_key_defaults_to_low(tmp_path):
    """A task file saved before this field existed has no "priority"
    key at all -- must load as "low" (the safe bottom tier), not
    raise, and not silently compete on equal footing with everything
    recorded after this feature existed."""
    task = Task(make_sample_events(), name="t")
    path = tmp_path / "task.json"
    data = task.to_dict()
    del data["priority"]
    path.write_text(json.dumps(data))
    loaded = Task.load(path)
    assert loaded.priority == "low"


def test_priority_order_ranks_extreme_first():
    from memory_asst.task import PRIORITY_ORDER
    assert PRIORITY_ORDER["extreme"] < PRIORITY_ORDER["high"]
    assert PRIORITY_ORDER["high"] < PRIORITY_ORDER["medium"]
    assert PRIORITY_ORDER["medium"] < PRIORITY_ORDER["low"]


# -- allow_interrupt (tier-2 preemption opt-in) ------------------------------

def test_default_allow_interrupt_is_false():
    task = Task(make_sample_events(), name="t")
    assert task.allow_interrupt is False


def test_allow_interrupt_can_be_set_true():
    task = Task(make_sample_events(), name="t", allow_interrupt=True)
    assert task.allow_interrupt is True


def test_allow_interrupt_roundtrips_through_save_and_load(tmp_path):
    task = Task(make_sample_events(), name="t", allow_interrupt=True)
    path = tmp_path / "task.json"
    task.save(path)
    loaded = Task.load(path)
    assert loaded.allow_interrupt is True


def test_loading_a_task_file_with_no_allow_interrupt_key_defaults_false(tmp_path):
    """A task file saved before this feature existed has no
    "allow_interrupt" key at all -- must default to False (never
    preemptable), the safe choice."""
    task = Task(make_sample_events(), name="t")
    path = tmp_path / "task.json"
    data = task.to_dict()
    del data["allow_interrupt"]
    path.write_text(json.dumps(data))
    loaded = Task.load(path)
    assert loaded.allow_interrupt is False


# -- recorded_desktop_size -- task-wide resolution metadata, used for --
# -- the import/export resolution-mismatch warning ----------------------

def test_task_recorded_desktop_size_defaults_to_none():
    task = Task(make_sample_events(), name="t")
    assert task.recorded_desktop_size is None


def test_task_recorded_desktop_size_round_trips_through_save_and_load(tmp_path):
    task = Task(make_sample_events(), name="t", recorded_desktop_size=[1920, 1080])
    path = tmp_path / "task.json"
    task.save(path)
    loaded = Task.load(path)
    assert loaded.recorded_desktop_size == [1920, 1080]


def test_loading_a_task_file_with_no_recorded_desktop_size_key_defaults_to_none(tmp_path):
    """A task file saved before this field existed has no
    "recorded_desktop_size" key at all -- must default to None (see
    __init__'s own docstring: simply skips the resolution-mismatch
    warning on import, same as if the resolutions had matched)."""
    task = Task(make_sample_events(), name="t")
    path = tmp_path / "task.json"
    data = task.to_dict()
    del data["recorded_desktop_size"]
    path.write_text(json.dumps(data))
    loaded = Task.load(path)
    assert loaded.recorded_desktop_size is None


def test_task_to_dict_includes_recorded_desktop_size():
    task = Task(make_sample_events(), name="t", recorded_desktop_size=[2560, 1440])
    d = task.to_dict()
    assert d["recorded_desktop_size"] == [2560, 1440]


# -- required_variables (declared inputs) -- see Task's own docstring --
# for the full feature (cli.py's own --var flag/output-json). --------

def test_task_required_variables_defaults_to_empty_list():
    task = Task(make_sample_events(), name="t")
    assert task.required_variables == []


def test_task_required_variables_round_trips_through_save_and_load(tmp_path):
    task = Task(make_sample_events(), name="t", required_variables=["search_term", "status"])
    path = tmp_path / "task.json"
    task.save(path)
    loaded = Task.load(path)
    assert loaded.required_variables == ["search_term", "status"]


def test_loading_a_task_file_with_no_required_variables_key_defaults_to_empty_list(tmp_path):
    """A task file saved before this field existed has no
    "required_variables" key at all -- must default to [], not
    crash."""
    task = Task(make_sample_events(), name="t")
    path = tmp_path / "task.json"
    data = task.to_dict()
    del data["required_variables"]
    path.write_text(json.dumps(data))
    loaded = Task.load(path)
    assert loaded.required_variables == []


def test_task_to_dict_includes_required_variables():
    task = Task(make_sample_events(), name="t", required_variables=["a", "b"])
    d = task.to_dict()
    assert d["required_variables"] == ["a", "b"]


def test_task_required_variables_copies_the_input_list():
    """The constructor must copy the list it's given, not alias it --
    mutating the caller's own list afterward shouldn't affect the
    task."""
    names = ["search_term"]
    task = Task(make_sample_events(), name="t", required_variables=names)
    names.append("status")
    assert task.required_variables == ["search_term"]


# -- missing_required_variables --------------------------------------------

def test_missing_required_variables_all_missing():
    task = Task(make_sample_events(), name="t", required_variables=["a", "b", "c"])
    assert task.missing_required_variables({}) == ["a", "b", "c"]


def test_missing_required_variables_some_provided():
    task = Task(make_sample_events(), name="t", required_variables=["a", "b", "c"])
    assert task.missing_required_variables({"b": "x"}) == ["a", "c"]


def test_missing_required_variables_all_provided():
    task = Task(make_sample_events(), name="t", required_variables=["a", "b"])
    assert task.missing_required_variables({"a": "1", "b": "2"}) == []


def test_missing_required_variables_none_provided_arg():
    task = Task(make_sample_events(), name="t", required_variables=["a"])
    assert task.missing_required_variables(None) == ["a"]


def test_missing_required_variables_empty_string_value_counts_as_provided():
    """A deliberately empty value still counts as "provided" -- this
    method only checks presence, not truthiness, since a genuinely
    empty string can be a real, intentional input."""
    task = Task(make_sample_events(), name="t", required_variables=["a"])
    assert task.missing_required_variables({"a": ""}) == []


def test_missing_required_variables_preserves_declared_order():
    task = Task(make_sample_events(), name="t", required_variables=["z", "a", "m"])
    assert task.missing_required_variables({}) == ["z", "a", "m"]


def test_missing_required_variables_no_required_variables_at_all():
    task = Task(make_sample_events(), name="t")
    assert task.missing_required_variables({"anything": "x"}) == []


# -- persist_learned_locations_to (remember_location disk persistence) --
# See events.py's own ImageRecognitionEvent.persist_location docstring
# and Task.play's own docstring for the full feature.

def test_task_play_persists_learned_location_when_it_changed(tmp_path, monkeypatch):
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="t.png", persist_location=True,
                                 region=[10, 10, 20, 20])
    task = Task([evt], name="t")
    path = tmp_path / "t.json"
    task.save(path)

    def fake_run(self, **kwargs):
        evt.known_location = [99, 99, 20, 20]  # simulate a learned change mid-run
        return []

    monkeypatch.setattr("memory_asst.scheduler.RepeatRunner.run", fake_run)
    task.play(times=1, persist_learned_locations_to=path)

    reloaded = Task.load(path)
    assert reloaded.events[0].known_location == [99, 99, 20, 20]


def test_task_play_does_not_persist_when_location_unchanged(tmp_path, monkeypatch):
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="t.png", persist_location=True,
                                 region=[10, 10, 20, 20], known_location=[10, 10, 20, 20])
    task = Task([evt], name="t")
    path = tmp_path / "t.json"
    task.save(path)
    original_mtime = path.stat().st_mtime_ns

    def fake_run(self, **kwargs):
        return []  # known_location never touched during this run

    monkeypatch.setattr("memory_asst.scheduler.RepeatRunner.run", fake_run)
    task.play(times=1, persist_learned_locations_to=path)

    assert path.stat().st_mtime_ns == original_mtime  # never re-saved


def test_task_play_does_not_persist_without_persist_location_flag(tmp_path, monkeypatch):
    """remember_location + auto_learn_location alone (no
    persist_location) must still only update in memory -- confirms
    this really is a separate, third, explicit opt-in."""
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="t.png", remember_location=True,
                                 auto_learn_location=True, persist_location=False,
                                 region=[10, 10, 20, 20])
    task = Task([evt], name="t")
    path = tmp_path / "t.json"
    task.save(path)
    original_mtime = path.stat().st_mtime_ns

    def fake_run(self, **kwargs):
        evt.known_location = [99, 99, 20, 20]
        return []

    monkeypatch.setattr("memory_asst.scheduler.RepeatRunner.run", fake_run)
    task.play(times=1, persist_learned_locations_to=path)

    assert path.stat().st_mtime_ns == original_mtime  # never re-saved
    reloaded = Task.load(path)
    assert reloaded.events[0].known_location == []  # on-disk copy never learned anything


def test_task_play_never_persists_when_path_is_none(tmp_path, monkeypatch):
    from memory_asst.events import ImageRecognitionEvent

    evt = ImageRecognitionEvent(t=0.0, template="t.png", persist_location=True,
                                 region=[10, 10, 20, 20])
    task = Task([evt], name="t")
    path = tmp_path / "t.json"
    task.save(path)
    original_mtime = path.stat().st_mtime_ns

    def fake_run(self, **kwargs):
        evt.known_location = [99, 99, 20, 20]
        return []

    monkeypatch.setattr("memory_asst.scheduler.RepeatRunner.run", fake_run)
    task.play(times=1)  # persist_learned_locations_to not given at all

    assert path.stat().st_mtime_ns == original_mtime


def test_task_play_persists_full_current_state_of_all_qualifying_events(tmp_path, monkeypatch):
    """When ANYTHING changed, the save captures the CURRENT state of
    every qualifying event, not just the one that changed."""
    from memory_asst.events import ImageRecognitionEvent

    evt1 = ImageRecognitionEvent(t=0.0, template="a.png", persist_location=True,
                                  region=[1, 1, 10, 10], known_location=[5, 5, 10, 10])
    evt2 = ImageRecognitionEvent(t=1.0, template="b.png", persist_location=True,
                                  region=[2, 2, 10, 10])
    task = Task([evt1, evt2], name="t")
    path = tmp_path / "t.json"
    task.save(path)

    def fake_run(self, **kwargs):
        evt2.known_location = [77, 77, 10, 10]  # only evt2 changes
        return []

    monkeypatch.setattr("memory_asst.scheduler.RepeatRunner.run", fake_run)
    task.play(times=1, persist_learned_locations_to=path)

    reloaded = Task.load(path)
    assert reloaded.events[0].known_location == [5, 5, 10, 10]  # evt1's own unchanged state saved too
    assert reloaded.events[1].known_location == [77, 77, 10, 10]


# -- snapshot_known_locations / known_locations_changed ----------------
# See task.py's own module-level docstring for these two -- shared,
# reusable helpers for the "remember location" disk-persistence feature,
# used by Task.play() itself AND by webui_app.py's own Play-screen worker
# (which calls Player.play() directly, not through Task.play()).

def test_snapshot_known_locations_only_includes_persist_location_true():
    from memory_asst.events import ImageRecognitionEvent

    e1 = ImageRecognitionEvent(t=0.0, template="a.png", persist_location=True,
                                known_location=[1, 2, 3, 4])
    e2 = ImageRecognitionEvent(t=1.0, template="b.png", persist_location=False,
                                known_location=[5, 6, 7, 8])
    snapshot = snapshot_known_locations([e1, e2])
    assert snapshot == {id(e1): [1, 2, 3, 4]}


def test_snapshot_known_locations_empty_when_nothing_qualifies():
    from memory_asst.events import SpecialActionEvent
    assert snapshot_known_locations([SpecialActionEvent(t=0.0, action_id="screenshot")]) == {}


def test_known_locations_changed_true_when_a_qualifying_event_moved():
    from memory_asst.events import ImageRecognitionEvent

    e = ImageRecognitionEvent(t=0.0, template="a.png", persist_location=True,
                               known_location=[1, 2, 3, 4])
    snapshot = snapshot_known_locations([e])
    e.known_location = [99, 99, 3, 4]
    assert known_locations_changed([e], snapshot) is True


def test_known_locations_changed_false_when_nothing_moved():
    from memory_asst.events import ImageRecognitionEvent

    e = ImageRecognitionEvent(t=0.0, template="a.png", persist_location=True,
                               known_location=[1, 2, 3, 4])
    snapshot = snapshot_known_locations([e])
    assert known_locations_changed([e], snapshot) is False


def test_known_locations_changed_false_for_non_qualifying_event_that_changed():
    """A known_location change on an event WITHOUT persist_location
    must never trigger a "changed" result -- only qualifying events
    are ever considered."""
    from memory_asst.events import ImageRecognitionEvent

    e = ImageRecognitionEvent(t=0.0, template="a.png", persist_location=False,
                               known_location=[1, 2, 3, 4])
    snapshot = snapshot_known_locations([e])  # empty -- e doesn't qualify
    e.known_location = [99, 99, 3, 4]
    assert known_locations_changed([e], snapshot) is False
