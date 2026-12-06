"""
Bounded, per-task history of Screen IR match scores from actual
playback runs -- a lightweight diagnostics trail, not a correctness-
critical data store. Lets a person see (in Edit Task's own step list --
see webui_app.py's own get_screen_ir_score_history) whether a step's
confidence has been trending down over recent runs, which is often the
first sign a template needs recapturing before it starts failing
outright.

Scope, deliberately: only real PLAYBACK runs are logged here (see
player.py's own _run_image_recognition_event/_run_ocr_text_event),
not "Test Now" clicks made while editing a step. A "Test Now" click
can happen before a step has ever been saved into a task at all (there
is no stable event_index yet to key history by), and even for an
already-saved step being re-edited, attributing an ad-hoc tuning click
to the same trend line as real unattended playback would blur two
genuinely different things: "how did this do the last N times it
actually ran for real" vs. "what did I get while poking at settings
just now". Keeping this to real playback keeps that trend line
honest.

Storage: one small JSON file per task, living ALONGSIDE that task's
own task.json (see Task.save's own docstring for that layout) --
travels with the task like everything else about it, needs no
separate database, and is simple enough to read/write with a plain
read-modify-write (no locking) -- acceptable for this data: a lost
update here is, at worst, one missing history entry, never anything
a person's actual task depends on.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

HISTORY_FILENAME = "screen_ir_score_history.json"

# How many recent entries are kept per step -- old ones are dropped
# (oldest first) once a step exceeds this, so the file can't grow
# without bound over a task's lifetime. 20 is enough for a meaningful
# recent trend without needing to show more than fits comfortably in
# a compact inline readout.
MAX_HISTORY_PER_STEP = 20


def _history_path(task_dir: Union[str, Path]) -> Path:
    return Path(task_dir) / HISTORY_FILENAME


def _load_all(task_dir: Union[str, Path]) -> Dict[str, List[Dict[str, Any]]]:
    path = _history_path(task_dir)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def record_match_score(task_dir: Union[str, Path], event_index: int,
                        found: bool, score: Optional[float], source: str = "playback") -> None:
    """Appends one entry for the step at `event_index` within this
    task. `score` is None when the search found nothing at all (see
    this module's own docstring on why a genuine near-miss score isn't
    always available to log here -- most search paths only return a
    real number on success). Never raises -- a failure to write this
    diagnostic trail must never be indistinguishable from a real
    playback failure, so any error here is silently swallowed, same
    fail-safe philosophy as the rest of this whole feature area (see
    e.g. _find_image_recognition_match's own docstring on OCR/image
    search failures degrading gracefully rather than raising)."""
    try:
        task_dir = Path(task_dir)
        all_history = _load_all(task_dir)
        key = str(event_index)
        entries = all_history.get(key, [])
        entries.append({
            "t": time.time(),
            "found": bool(found),
            "score": float(score) if score is not None else None,
            "source": source,
        })
        all_history[key] = entries[-MAX_HISTORY_PER_STEP:]
        with open(_history_path(task_dir), "w", encoding="utf-8") as f:
            json.dump(all_history, f)
    except Exception:
        pass


def get_recent_scores(task_dir: Union[str, Path], event_index: int,
                       limit: int = MAX_HISTORY_PER_STEP) -> List[Dict[str, Any]]:
    """Same data as get_match_score_history (oldest first), just
    trimmed to the most recent `limit` entries -- a thin convenience
    wrapper for a caller (e.g. a sparkline renderer) that only wants
    the last N points and would otherwise have to slice the result
    itself every time. limit <= 0 returns an empty list rather than
    everything -- a caller passing 0 clearly wants nothing shown, not
    the full history by accident."""
    if limit <= 0:
        return []
    history = get_match_score_history(task_dir, event_index)
    return history[-limit:]


def get_match_score_history(task_dir: Union[str, Path], event_index: int) -> List[Dict[str, Any]]:
    """The at-most-MAX_HISTORY_PER_STEP most recent entries for the
    step at `event_index`, oldest first -- same order they were
    recorded in, so a caller rendering them left-to-right shows the
    real chronological trend. [] (never an exception) if this task has
    no history file yet, or no entries for this specific step."""
    try:
        all_history = _load_all(task_dir)
        return list(all_history.get(str(event_index), []))
    except Exception:
        return []
