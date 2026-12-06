from unittest.mock import MagicMock

from memory_asst.events import ClickEvent
from memory_asst.player import ReplayResult
from memory_asst.scheduler import RepeatRunner


def make_fake_player(fail_on_runs=None):
    """A stand-in Player whose .play() we fully control, so we can test
    RepeatRunner's looping/condition/abort logic in isolation from real
    input simulation."""
    fail_on_runs = fail_on_runs or set()
    call_count = {"n": 0}

    player = MagicMock()

    def fake_play(events, stop_event=None, task_name=None, task_dir=None,
                  initial_variables=None, initial_list_variables=None):
        i = call_count["n"]
        call_count["n"] += 1
        failed = 1 if i in fail_on_runs else 0
        return ReplayResult(total_events=len(events), matched_by_element=0,
                             matched_by_coordinates=len(events) - failed,
                             failed=failed, errors=[] if not failed else ["boom"])

    player.play.side_effect = fake_play
    return player, call_count


def test_runs_requested_number_of_times():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    player, calls = make_fake_player()
    runner = RepeatRunner(events, player=player)
    outcomes = runner.run(times=4, delay_between=0.0)
    assert len(outcomes) == 4
    assert all(o.ran for o in outcomes)
    assert calls["n"] == 4


def test_condition_skips_run_without_calling_player():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    player, calls = make_fake_player()
    runner = RepeatRunner(events, player=player)

    gate = {"open": False}
    outcomes = runner.run(times=2, condition=lambda: gate["open"])
    assert all(not o.ran for o in outcomes)
    assert all(o.skipped_reason == "condition not met" for o in outcomes)
    assert calls["n"] == 0


def test_aborts_after_max_consecutive_failures():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    player, calls = make_fake_player(fail_on_runs={0, 1, 2, 3, 4})
    runner = RepeatRunner(events, player=player)
    outcomes = runner.run(times=10, max_consecutive_failures=3)
    # should stop after 3 consecutive failures, not run all 10
    assert len(outcomes) == 3
    assert calls["n"] == 3


def test_failure_streak_resets_on_success():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    # fail run 0, succeed run 1, fail runs 2,3,4 -> should NOT abort at
    # run index 2 because the streak reset after the success at run 1
    player, calls = make_fake_player(fail_on_runs={0, 2, 3, 4})
    runner = RepeatRunner(events, player=player)
    outcomes = runner.run(times=5, max_consecutive_failures=3)
    assert len(outcomes) == 5
    assert calls["n"] == 5


def test_mixed_condition_and_execution():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    player, calls = make_fake_player()
    runner = RepeatRunner(events, player=player)

    toggler = {"n": 0}

    def condition():
        toggler["n"] += 1
        return toggler["n"] % 2 == 0  # only even calls run

    outcomes = runner.run(times=4, condition=condition)
    ran_flags = [o.ran for o in outcomes]
    assert ran_flags == [False, True, False, True]


def test_run_passes_initial_variables_to_every_repetition():
    """The SAME initial_variables seeded into EVERY repetition, not
    carried over/accumulated from one repetition's own end state into
    the next."""
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    player, _ = make_fake_player()
    runner = RepeatRunner(events, player=player)

    runner.run(times=3, initial_variables={"search_term": "cats"})

    calls = player.play.call_args_list
    assert len(calls) == 3
    for call in calls:
        assert call.kwargs["initial_variables"] == {"search_term": "cats"}


def test_run_initial_variables_defaults_to_none():
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True, context=None)]
    player, _ = make_fake_player()
    runner = RepeatRunner(events, player=player)

    runner.run(times=1)

    call = player.play.call_args_list[0]
    assert call.kwargs["initial_variables"] is None
