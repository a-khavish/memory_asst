"""
Task: the high-level public API tying recording, description, replay,
and scheduling together.

    from memory_asst import Recorder, Task

    with Recorder() as r:
        ...  # user performs the task
    task = Task(r.stop())

    task.generate_description()   # fills each event's .description
    print(task.describe())        # human-readable markdown
    task.save("invoice_task.json")

    task2 = Task.load("invoice_task.json")
    task2.play(times=3, delay_between=5)
    task2.schedule_cron("0 9 * * MON-FRI", times=1)
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Union

from .events import ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent, event_from_dict
from .events import ImageRecognitionEvent
from .describe import generate_steps, render_markdown, Step
from .player import Player, ReplayResult
from .scheduler import RepeatRunner, TaskScheduler, Condition

AnyEvent = Union[ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent]

FORMAT_VERSION = 1

# Extreme > High > Medium > Low -- lower number sorts first. Used
# directly as a sort key by anything ordering tasks/queues by
# priority (the Schedule worker's own "who goes next when multiple
# things are due at once" logic, primarily -- see webui_app.py's own
# _schedule_worker). "low" is deliberately the default for a task with
# no priority ever explicitly set (older save files, mainly) -- an
# unset priority competing on equal footing with everything else would
# be a surprising, silent behavior change for every task recorded
# before this field existed; defaulting it to the bottom tier instead
# keeps old tasks running exactly where they always would have,
# neither jumping the queue nor holding anything else up.
PRIORITY_LEVELS = ("extreme", "high", "medium", "low")
PRIORITY_ORDER = {level: i for i, level in enumerate(PRIORITY_LEVELS)}
DEFAULT_PRIORITY = "low"


class Task:
    def __init__(self, events: List[AnyEvent], name: Optional[str] = None,
                 created_at: Optional[str] = None, record_delay: float = 0.0,
                 post_play_delay: float = 0.0,
                 include_delay_before: bool = True, include_delay_after: bool = True,
                 priority: str = DEFAULT_PRIORITY, allow_interrupt: bool = False,
                 recorded_desktop_size: Optional[List[int]] = None,
                 required_variables: Optional[List[str]] = None):
        self.events = events
        self.name = name or "untitled_task"
        self.created_at = created_at or datetime.now(timezone.utc).isoformat()
        # Set by load() below the moment a Task comes from a real file
        # on disk -- never set by the plain constructor (a Task built
        # in memory, e.g. straight from Recorder.stop(), has nowhere on
        # disk yet for a template to live relative to). Used only to
        # resolve an ImageRecognitionEvent's own template path at
        # playback time (see play()/schedule_cron()/schedule_at()
        # below, and Player.play()'s own task_dir docstring) -- None
        # here just means any such step falls back to its raw recorded
        # coordinates instead, the same graceful degradation task_dir
        # already has everywhere else.
        self._loaded_from_dir: Optional[Path] = None
        # The countdown (seconds) used before recording started -- e.g.
        # `-d 15`. Replayed as a pre-roll wait before playback by
        # default (see play()), so timing before the first action
        # matches the original recording session too, not just the
        # gaps between actions within it -- but only when
        # include_delay_before is also True; see that flag below.
        self.record_delay = record_delay
        # A delay configured at record time (not applied during recording
        # itself -- just captured as metadata), replayed as a post-roll
        # wait *after* playback finishes. Symmetric to record_delay:
        # that one is set up front and reused as a pre-roll; this one is
        # also set up front, and reused as the equivalent trailing pause
        # -- again, only when include_delay_after is also True.
        self.post_play_delay = post_play_delay
        # Whether record_delay/post_play_delay above should actually be
        # *applied* as a pre-roll/post-roll wait the next time this
        # task plays back (single Play, or as part of a Queue) --
        # set once, at record time, from the "Include delay before/
        # after recording in recording" checkboxes (see webui_app.py's
        # begin_record). Both values are still always saved and shown
        # (e.g. Play's read-only "Delay before/after recording"
        # fields) regardless of these flags -- they only control
        # whether that same number is *replayed* as a wait, not
        # whether it's remembered. Default True on both so a task
        # loaded from an older save file (with no such fields at all)
        # keeps behaving exactly as it always did.
        self.include_delay_before = include_delay_before
        self.include_delay_after = include_delay_after
        # Validated, not just stored as-is -- see PRIORITY_LEVELS'
        # own comment above for why an invalid value silently
        # defaulting to "low" (rather than raising) is the right
        # failure mode here: a task file hand-edited or corrupted to
        # contain garbage in this one field shouldn't make the whole
        # task fail to load, just fall back to the same safe bottom
        # tier an unset priority already gets.
        self.priority = priority if priority in PRIORITY_LEVELS else DEFAULT_PRIORITY
        # Opt-in, defaulting False: whether a HIGHER-priority scheduled
        # item is allowed to pause this task mid-run (at its next clean
        # step boundary, not mid-click/mid-keystroke) to run first, then
        # resume this one afterward -- see webui_app.py's own
        # _schedule_worker for the actual preemption mechanism this
        # flag gates. Deliberately per-task, not a single global switch
        # -- confirmed choice: the person recording a specific task is
        # the one who actually knows whether ITS remaining steps could
        # tolerate the desktop's window/focus state having changed out
        # from under it while paused (see that same docstring's own
        # risk explanation), which varies task to task, not something
        # one blanket setting could safely decide for every task at
        # once.
        self.allow_interrupt = bool(allow_interrupt)
        # The full virtual desktop's own (width, height) in pixels at
        # the moment this task was recorded -- captured once, up front
        # (see webui_app.py's own begin_record), independent of
        # whether this task has any Screen IR/OCR steps at all (those
        # already carry their own per-step recorded_desktop_size, used
        # for template matching -- this is a task-wide equivalent,
        # purely informational). None for a task recorded before this
        # field existed, or built directly in memory with no real
        # screen behind it (e.g. many of this project's own tests) --
        # never required for a task to load, save, or play; only ever
        # consulted for the resolution-mismatch warning shown when
        # importing a task exported from a different machine (see
        # webui_app.py's own import_task) -- a task missing this value
        # simply skips that warning, exactly as if the resolutions had
        # matched.
        self.recorded_desktop_size: Optional[List[int]] = recorded_desktop_size
        # Plain variable NAMES (not values) this task expects to be
        # seeded in before it runs -- e.g. a task that types
        # "{{search_term}}" into a search box declares "search_term"
        # here, so an external caller (see cli.py's own --var flag,
        # and Task.missing_required_variables below) can be told
        # exactly what it needs to provide, and refused with a clear,
        # specific error BEFORE playback starts if it doesn't, rather
        # than silently typing an empty string where a real value was
        # expected. Purely declarative/advisory -- nothing in
        # player.py's own playback actually enforces this list; a task
        # run directly (e.g. from the GUI's own Play, or a bare
        # Task.play() call with no initial_variables at all) still
        # works exactly as before, with any undeclared-and-unset
        # {{name}} placeholder simply substituting to "" like it always
        # has (see player.py's own _substitute_variables). This field
        # only matters to whichever caller chooses to check it first.
        # [] (not None) for a task with no declared inputs, or one
        # saved before this field existed -- never required to load,
        # save, or play a task.
        self.required_variables: List[str] = list(required_variables) if required_variables else []
        self._steps: Optional[List[Step]] = None
        self._scheduler: Optional[TaskScheduler] = None

    def missing_required_variables(self, provided: Optional[dict]) -> List[str]:
        """Returns the subset of this task's own required_variables
        (see that field's own docstring above) that AREN'T present in
        `provided` -- used by a caller (see cli.py's own --var flag)
        to validate BEFORE playback starts, rather than silently
        running with some variable left as an empty string where a
        real value was expected. Order-preserving (matches
        required_variables' own declared order, not provided's), so an
        error message listing them reads in the same order the task
        itself declares them. A name present in `provided` but mapped
        to "" still counts as "provided" here -- deliberately not
        checking for a non-empty value, since a genuinely empty string
        is sometimes a real, intentional input, not a missing one; this
        method only checks presence."""
        provided = provided or {}
        return [name for name in self.required_variables if name not in provided]

    # -- description ------------------------------------------------------

    def generate_description(self) -> List[Step]:
        """Auto-generate a step narrative (Option C: silent generation,
        user can review/edit `.description` on each event afterward)."""
        self._steps = generate_steps(self.events)
        return self._steps

    def describe(self, as_markdown: bool = True) -> str:
        if self._steps is None:
            self.generate_description()
        if as_markdown:
            return render_markdown(self._steps, title=self.name)
        return "\n".join(f"{s.index}. {s.text}" for s in self._steps)

    def edit_step(self, index: int, new_text: str):
        """Let the user correct a low-confidence or wrong auto-generated
        description, e.g. task.edit_step(3, 'Clicked the export icon')."""
        if self._steps is None:
            self.generate_description()
        for s in self._steps:
            if s.index == index:
                s.text = new_text
                s.confidence = "high"  # a human-written description is trusted
                s.event.description = new_text
                return
        raise IndexError(f"No step with index {index}")

    def low_confidence_steps(self) -> List[Step]:
        if self._steps is None:
            self.generate_description()
        return [s for s in self._steps if s.confidence == "low"]

    def review_interactively(self, all_steps: bool = False, input_func=input, print_func=print):
        """Walk the user through each step, showing the auto-generated
        default description and letting them type a replacement (Enter
        keeps the default). By default only prompts for click/scroll
        steps, since those are the ones with no reliable auto-generated
        name when the OS accessibility layer isn't available (typed
        text and named keys are already self-explanatory). Pass
        all_steps=True to review every step instead.

        Typing 'q' or 'quit' at any prompt stops the review immediately
        and keeps the default text for every remaining step -- with a
        long recording this can mean dozens of prompts, and nobody
        should be stuck working through all of them with no way out
        short of killing the process.

        input_func/print_func are overridable for testing without a
        real terminal.
        """
        if self._steps is None:
            self.generate_description()
        to_review = [s for s in self._steps
                     if all_steps or s.event.type in ("click", "scroll")]
        if not to_review:
            return
        print_func(f"Review {len(to_review)} recorded step(s). Press Enter to keep "
                    f"the default, type a new description, or type 'q' to stop "
                    f"reviewing and keep the defaults for the rest.")
        for step in to_review:
            answer = input_func(f"  {step.index}. {step.text}\n     rename> ").strip()
            if answer.lower() in ("q", "quit"):
                print_func(f"Stopped reviewing -- kept the default text for the "
                            f"remaining step(s).")
                break
            if answer:
                self.edit_step(step.index, answer)

    # -- persistence --------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "format_version": FORMAT_VERSION,
            "name": self.name,
            "created_at": self.created_at,
            "record_delay": self.record_delay,
            "post_play_delay": self.post_play_delay,
            "include_delay_before": self.include_delay_before,
            "include_delay_after": self.include_delay_after,
            "priority": self.priority,
            "allow_interrupt": self.allow_interrupt,
            "recorded_desktop_size": self.recorded_desktop_size,
            "required_variables": self.required_variables,
            "events": [e.to_dict() for e in self.events],
        }

    def save(self, path: Union[str, Path]):
        path = Path(path)
        path.write_text(json.dumps(self.to_dict(), indent=2, default=str))

    @classmethod
    def load(cls, path: Union[str, Path]) -> "Task":
        path = Path(path)
        data = json.loads(path.read_text())
        if data.get("format_version") != FORMAT_VERSION:
            raise ValueError(
                f"Unsupported task file format version: {data.get('format_version')}"
            )
        events = [event_from_dict(e) for e in data["events"]]
        task = cls(events, name=data.get("name"), created_at=data.get("created_at"),
                    record_delay=data.get("record_delay", 0.0),
                    post_play_delay=data.get("post_play_delay", 0.0),
                    # .get(..., True) rather than a bare default arg --
                    # a task file saved before these fields existed has
                    # neither key at all, and should keep behaving
                    # exactly as it always did (both delays applied),
                    # not silently stop applying them.
                    include_delay_before=data.get("include_delay_before", True),
                    include_delay_after=data.get("include_delay_after", True),
                    # Same reasoning -- a task file saved before this
                    # field existed has no "priority" key at all, and
                    # __init__'s own validation already falls back to
                    # DEFAULT_PRIORITY for anything missing/invalid.
                    priority=data.get("priority", DEFAULT_PRIORITY),
                    # A task file saved before this feature existed has
                    # no "allow_interrupt" key -- defaults False, the
                    # safe choice (never preemptable unless someone
                    # explicitly opted a task into it).
                    allow_interrupt=data.get("allow_interrupt", False),
                    # A task file saved before this field existed has
                    # no "recorded_desktop_size" key at all -- None is
                    # already this field's own default and correct
                    # fallback (see __init__'s own docstring: simply
                    # skips the resolution-mismatch warning on import,
                    # same as if the resolutions genuinely matched).
                    recorded_desktop_size=data.get("recorded_desktop_size"),
                    # A task file saved before this field existed has
                    # no "required_variables" key -- [] is already
                    # this field's own default and correct fallback
                    # (see __init__'s own docstring: purely advisory,
                    # never required for a task to load or play).
                    required_variables=data.get("required_variables"))
        # See _loaded_from_dir's own docstring in __init__ for why this
        # is set here (a real file on disk) and nowhere else.
        task._loaded_from_dir = path.parent
        return task

    # -- playback -------------------------------------------------------------

    def play(self, times: int = 1, delay_between: float = 0.0, speed: float = 1.0,
              condition: Optional[Condition] = None,
              max_consecutive_failures: int = 3, apply_record_delay: Optional[bool] = None,
              apply_post_play_delay: Optional[bool] = None, stop_event=None,
              initial_variables: Optional[dict] = None,
              initial_list_variables: Optional[dict] = None,
              persist_learned_locations_to: Optional[Union[str, Path]] = None):
        """persist_learned_locations_to: optional path -- if given,
        this task is re-saved to THAT path after playback, but only if
        something actually needs it: at least one ImageRecognitionEvent
        with persist_location=True (see that field's own docstring for
        the full "why a separate, explicit toggle" reasoning) whose own
        known_location genuinely changed during this run. A caller that
        always passes its own task file's path here (see cli.py's own
        play subcommand) gets correct, automatic persistence with zero
        cost on every run that didn't actually learn anything new --
        the snapshot-and-compare below is cheap, and nothing is written
        to disk unless it's genuinely warranted.

        Deliberately snapshotted here, in Task.play(), rather than
        inside player.py itself -- player.py never touches disk at all
        (a deliberate, existing design boundary), and this is the
        first layer up that actually has a real file path available to
        write to."""
        # Snapshot BEFORE playback -- see this method's own docstring
        # for why persistence is decided here, not inside player.py,
        # and snapshot_known_locations' own docstring for why this is
        # a shared, reusable helper rather than kept inline here.
        snapshot = (snapshot_known_locations(self.events)
                    if persist_learned_locations_to is not None else {})

        # None (the default) defers to this task's own saved
        # preference -- see include_delay_before/include_delay_after
        # above -- rather than unconditionally always applying both,
        # which was the old hardcoded behavior. An explicit True/False
        # still overrides that preference for this one call, same as
        # before.
        if apply_record_delay is None:
            apply_record_delay = self.include_delay_before
        if apply_post_play_delay is None:
            apply_post_play_delay = self.include_delay_after
        if apply_record_delay and self.record_delay > 0:
            wait = self.record_delay / max(speed, 0.001)
            print(f"Waiting {wait:.1f}s before starting playback "
                  f"(same delay used before this was recorded)...")
            time.sleep(wait)
        player = Player(speed=speed)
        runner = RepeatRunner(self.events, player=player, task_name=self.name,
                               task_dir=self._loaded_from_dir)
        outcome = runner.run(times=times, delay_between=delay_between,
                              condition=condition,
                              max_consecutive_failures=max_consecutive_failures,
                              stop_event=stop_event, initial_variables=initial_variables,
                              initial_list_variables=initial_list_variables)
        if apply_post_play_delay and self.post_play_delay > 0:
            wait = self.post_play_delay / max(speed, 0.001)
            print(f"Waiting {wait:.1f}s after playback finished "
                  f"(delay configured when this was recorded)...")
            time.sleep(wait)

        # Compare AFTER playback -- see this method's own docstring.
        # Events are mutated IN PLACE during playback (player.py's own
        # _run_image_recognition_event writes straight to evt.
        # known_location on the SAME object still referenced here in
        # self.events), so this snapshot comparison sees the real,
        # final state with no extra plumbing needed to get it back out
        # of the run.
        if persist_learned_locations_to is not None:
            if known_locations_changed(self.events, snapshot):
                self.save(persist_learned_locations_to)

        return outcome

    # -- scheduling -----------------------------------------------------------

    def schedule_cron(self, cron: str, times: int = 1, delay_between: float = 0.0,
                       condition: Optional[Condition] = None, speed: float = 1.0):
        if self._scheduler is None:
            self._scheduler = TaskScheduler()
        player = Player(speed=speed)
        runner = RepeatRunner(self.events, player=player, task_name=self.name,
                               task_dir=self._loaded_from_dir)
        return self._scheduler.schedule_cron(
            runner, cron, times=times, delay_between=delay_between,
            condition=condition, job_id=self.name,
        )

    def schedule_at(self, run_date, times: int = 1, delay_between: float = 0.0,
                     condition: Optional[Condition] = None, speed: float = 1.0):
        if self._scheduler is None:
            self._scheduler = TaskScheduler()
        player = Player(speed=speed)
        runner = RepeatRunner(self.events, player=player, task_name=self.name,
                               task_dir=self._loaded_from_dir)
        return self._scheduler.schedule_at(
            runner, run_date, times=times, delay_between=delay_between,
            condition=condition, job_id=self.name,
        )

    def stop_schedule(self):
        if self._scheduler:
            self._scheduler.shutdown()
            self._scheduler = None


# -- Screen IR "remember location" disk persistence -------------------------
# See events.py's own ImageRecognitionEvent.persist_location docstring for
# the full feature. Extracted here, as plain module-level functions, rather
# than kept inline inside Task.play() -- webui_app.py's own Play-screen
# worker (and, potentially, Queue/Schedule's own) calls Player.play()
# directly for its own reasons (live progress tracking, pause/resume, a
# person-facing repeat loop with its own status messages) rather than going
# through Task.play() at all, but still needs the EXACT same snapshot-
# before/compare-after logic to support this feature -- one tested
# implementation, reused everywhere a caller wraps its own Player.play()
# call(s), rather than several separately-written (and separately-
# bug-prone) copies of the same few lines.

def snapshot_known_locations(events) -> dict:
    """id(event) -> a COPY of its current known_location, for every
    ImageRecognitionEvent in `events` whose own persist_location is
    True. Call once, before playback -- pass the result to
    known_locations_changed below, once, after playback, to find out
    whether anything actually needs saving.

    id(event), not the event itself, as the key: dataclasses with
    list fields aren't hashable, and two DIFFERENT steps could
    otherwise coincidentally share the same known_location value,
    which would break a value-keyed snapshot."""
    return {
        id(e): list(e.known_location)
        for e in events
        if isinstance(e, ImageRecognitionEvent) and e.persist_location
    }


def known_locations_changed(events, snapshot: dict) -> bool:
    """True if any ImageRecognitionEvent with persist_location=True in
    `events` now has a DIFFERENT known_location than what `snapshot`
    (see snapshot_known_locations above) recorded before playback --
    the one, shared check every caller of this pair uses to decide
    whether a re-save is actually warranted."""
    return any(
        isinstance(e, ImageRecognitionEvent) and e.persist_location
        and list(e.known_location) != snapshot.get(id(e), [])
        for e in events
    )
