"""
Scheduling for recorded tasks: run N times, at a specific time, on a
recurring cron-style schedule, or gated by a condition (e.g. only run
if a given window title is currently open).

Built on APScheduler's BackgroundScheduler so it plays nicely inside a
long-running process (a small tray app, a script left open, etc.)
without the caller having to manage threads directly.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Union

from .events import ClickEvent, ScrollEvent, KeyEvent, TypedTextEvent
from .player import Player, ReplayResult

AnyEvent = Union[ClickEvent, ScrollEvent, KeyEvent, TypedTextEvent]

Condition = Callable[[], bool]


@dataclass
class RunOutcome:
    run_index: int
    ran: bool
    skipped_reason: Optional[str]
    result: Optional[ReplayResult]


class RepeatRunner:
    """Runs a task `times` times, with a delay between runs, an optional
    condition gate, and abort-after-consecutive-failures safety."""

    def __init__(self, events: List[AnyEvent], player: Optional[Player] = None,
                 task_name: Optional[str] = None, task_dir=None):
        self.events = events
        self.player = player or Player()
        self.task_name = task_name
        # Passed straight through to Player.play() on every run -- see
        # that method's own docstring for what it's for (resolving an
        # ImageRecognitionEvent's saved template path). None (the
        # default, and all this class's own callers before this field
        # existed) degrades gracefully there, not an error -- see
        # Task.play/schedule_cron/schedule_at's own docstrings for
        # where a real value now comes from.
        self.task_dir = task_dir

    def run(self, times: int = 1, delay_between: float = 0.0,
            condition: Optional[Condition] = None,
            max_consecutive_failures: int = 3, stop_event=None,
            initial_variables: Optional[dict] = None,
            initial_list_variables: Optional[dict] = None) -> List[RunOutcome]:
        outcomes: List[RunOutcome] = []
        consecutive_failures = 0

        for i in range(times):
            if stop_event is not None and stop_event.is_set():
                break

            if condition is not None and not condition():
                outcomes.append(RunOutcome(
                    run_index=i, ran=False,
                    skipped_reason="condition not met", result=None,
                ))
            else:
                # The SAME initial_variables/initial_list_variables
                # seeded into EVERY repetition, not accumulated/
                # carried over from one repetition's own final state
                # into the next -- each repetition is an independent
                # run of the same task with the same starting inputs
                # (e.g. "search cats" on run 1 should mean "search
                # cats" on run 2 as well, not whatever run 1 happened
                # to leave the variable at by the time it finished).
                result = self.player.play(self.events, stop_event=stop_event,
                                           task_name=self.task_name, task_dir=self.task_dir,
                                           initial_variables=initial_variables,
                                           initial_list_variables=initial_list_variables)
                outcomes.append(RunOutcome(run_index=i, ran=True,
                                            skipped_reason=None, result=result))
                if result.failed > 0:
                    consecutive_failures += 1
                else:
                    consecutive_failures = 0

                if consecutive_failures >= max_consecutive_failures:
                    break

            if stop_event is not None and stop_event.is_set():
                break
            if i < times - 1 and delay_between > 0:
                time.sleep(delay_between)

        return outcomes


class TaskScheduler:
    """Thin wrapper around APScheduler for cron / interval / one-off
    scheduling of a RepeatRunner. Falls back to a clear ImportError if
    apscheduler isn't installed, rather than silently no-oping."""

    def __init__(self):
        self._scheduler = None

    def _ensure_scheduler(self):
        if self._scheduler is None:
            try:
                from apscheduler.schedulers.background import BackgroundScheduler  # type: ignore
            except ImportError as e:
                raise ImportError(
                    "APScheduler is required for scheduling. Install with: "
                    "pip install apscheduler"
                ) from e
            self._scheduler = BackgroundScheduler()
            self._scheduler.start()
        return self._scheduler

    def schedule_cron(self, runner: RepeatRunner, cron: str, times: int = 1,
                       delay_between: float = 0.0, condition: Optional[Condition] = None,
                       job_id: Optional[str] = None):
        from apscheduler.triggers.cron import CronTrigger  # type: ignore
        sched = self._ensure_scheduler()
        trigger = CronTrigger.from_crontab(cron)
        return sched.add_job(
            runner.run, trigger=trigger,
            kwargs=dict(times=times, delay_between=delay_between, condition=condition),
            id=job_id, replace_existing=True,
        )

    def schedule_at(self, runner: RepeatRunner, run_date, times: int = 1,
                     delay_between: float = 0.0, condition: Optional[Condition] = None,
                     job_id: Optional[str] = None):
        sched = self._ensure_scheduler()
        return sched.add_job(
            runner.run, "date", run_date=run_date,
            kwargs=dict(times=times, delay_between=delay_between, condition=condition),
            id=job_id, replace_existing=True,
        )

    def shutdown(self):
        if self._scheduler:
            self._scheduler.shutdown()
