"""
Central activity log for the web UI -- records what happened, when it
started and ended, and how it concluded, across every section (Record,
Play, Queue, Edit Task). Deliberately its own module with zero
GUI-toolkit or pywebview dependency, same reasoning as gui_helpers.py:
keeps the actual logging logic testable on its own, and re-usable if
the front end ever changes again.

Session-only (in memory, not written to disk) unless explicitly
exported via export_text() -- there was no request to persist logs
across restarts, and an unbounded on-disk log nobody asked for is its
own maintenance burden (rotation, cleanup, disk space) that isn't
worth taking on speculatively.
"""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

# Caps memory growth over a very long-running session -- a macro tool
# left open for days doing scheduled/queued runs could otherwise
# accumulate an unbounded number of entries. Oldest entries are
# dropped first once this is exceeded; Export still lets you capture
# a session's history before it would roll off.
MAX_ENTRIES = 500


@dataclass
class LogEntry:
    id: int
    name: str          # Task or Queue name
    action: str        # e.g. "Record", "Play", "Cancel Recording", "Save to Queue"
    description: str
    section: str        # "record" | "play" | "queue" | "edit"
    started_at: datetime
    ended_at: Optional[datetime] = None
    status: str = "in_progress"   # "in_progress" | "completed" | "cancelled" | "failed"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "action": self.action,
            "description": self.description,
            "section": self.section,
            "startedAt": self.started_at.strftime("%Y-%m-%d %H:%M:%S"),
            "endedAt": self.ended_at.strftime("%Y-%m-%d %H:%M:%S") if self.ended_at else "",
            "status": self.status,
        }

    def to_line(self) -> str:
        line = (f"[{self.started_at.strftime('%Y-%m-%d %H:%M:%S')}] "
                f"{self.section.upper()} | {self.name} | {self.action} | "
                f"{self.status.upper()}")
        if self.ended_at is not None:
            line += f" | ended {self.ended_at.strftime('%Y-%m-%d %H:%M:%S')}"
        if self.description:
            line += f" | {self.description}"
        return line


class ActivityLog:
    """Not bound to any particular section's threading model -- entries
    can be started/finished from any worker thread across Record, Play,
    or Queue, so every mutating method here is protected by a single
    lock rather than assuming single-threaded access."""

    def __init__(self):
        self._entries: List[LogEntry] = []
        self._id_counter = itertools.count(1)
        self._lock = threading.Lock()

    def start(self, name: str, action: str, description: str, section: str) -> int:
        entry = LogEntry(
            id=next(self._id_counter),
            name=name,
            action=action,
            description=description,
            section=section,
            started_at=datetime.now(),
        )
        with self._lock:
            self._entries.append(entry)
            if len(self._entries) > MAX_ENTRIES:
                self._entries = self._entries[-MAX_ENTRIES:]
        return entry.id

    def finish(self, entry_id: int, status: str, description: Optional[str] = None) -> None:
        with self._lock:
            for entry in self._entries:
                if entry.id == entry_id:
                    entry.ended_at = datetime.now()
                    entry.status = status
                    if description is not None:
                        entry.description = description
                    return

    def append_description(self, entry_id: int, extra_text: str) -> None:
        """Adds to an entry's description after it was already
        started -- for information that isn't known yet at start()
        time. A screen recording's own duration is the motivating
        case: only knowable once its matching stop step is actually
        found mid-playback (see webui_app.py's on_step), well after
        the overall Play entry's own description was already set.
        Appended with a separating space if the entry already has some
        description text, set outright otherwise -- entry_id not
        found (already rolled off MAX_ENTRIES, or simply wrong) is a
        silent no-op, the same "never let a logging call itself raise
        and take down whatever real work it was describing" reasoning
        every other method here already follows.
        """
        with self._lock:
            for entry in self._entries:
                if entry.id == entry_id:
                    entry.description = (
                        f"{entry.description} {extra_text}" if entry.description else extra_text)
                    return

    def log_instant(self, name: str, action: str, description: str, section: str,
                     status: str = "completed") -> int:
        """For actions with no meaningful duration of their own (Save to
        Queue, Delete Queue Task(s), Reorder Queue, ...) -- starts and
        finishes in the same call, both timestamps identical."""
        entry_id = self.start(name, action, description, section)
        self.finish(entry_id, status)
        return entry_id

    def entries_desc(self) -> List[LogEntry]:
        """Newest first -- what you actually want to see at a glance."""
        with self._lock:
            return list(reversed(self._entries))

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def export_text(self) -> str:
        return "\n".join(e.to_line() for e in self.entries_desc())
