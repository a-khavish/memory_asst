import time

import pytest

from memory_asst.activity_log import ActivityLog, MAX_ENTRIES


def test_start_creates_in_progress_entry():
    log = ActivityLog()
    entry_id = log.start("my_task", "Play", "1 loop(s)", "play")
    entries = log.entries_desc()
    assert len(entries) == 1
    assert entries[0].id == entry_id
    assert entries[0].name == "my_task"
    assert entries[0].action == "Play"
    assert entries[0].status == "in_progress"
    assert entries[0].ended_at is None


def test_finish_sets_status_and_ended_at():
    log = ActivityLog()
    entry_id = log.start("my_task", "Play", "", "play")
    log.finish(entry_id, "completed")
    entry = log.entries_desc()[0]
    assert entry.status == "completed"
    assert entry.ended_at is not None
    assert entry.ended_at >= entry.started_at


def test_finish_can_update_description():
    log = ActivityLog()
    entry_id = log.start("my_task", "Play", "starting...", "play")
    log.finish(entry_id, "completed", description="Done: 3 matched, 0 failed.")
    entry = log.entries_desc()[0]
    assert entry.description == "Done: 3 matched, 0 failed."


def test_finish_unknown_id_is_a_safe_noop():
    log = ActivityLog()
    log.start("a", "Play", "", "play")
    log.finish(99999, "completed")  # doesn't raise
    assert log.entries_desc()[0].status == "in_progress"


def test_log_instant_starts_and_finishes_together():
    log = ActivityLog()
    log.log_instant("my_queue", "Save Queue", "3 tasks", "queue")
    entry = log.entries_desc()[0]
    assert entry.status == "completed"
    assert entry.ended_at is not None
    assert entry.started_at == entry.ended_at or entry.ended_at >= entry.started_at


def test_log_instant_default_status_is_completed_but_overridable():
    log = ActivityLog()
    log.log_instant("a", "Delete Queue Task(s)", "", "queue", status="failed")
    assert log.entries_desc()[0].status == "failed"


def test_entries_desc_is_newest_first():
    log = ActivityLog()
    log.start("first", "Record", "", "record")
    log.start("second", "Record", "", "record")
    log.start("third", "Record", "", "record")
    names = [e.name for e in log.entries_desc()]
    assert names == ["third", "second", "first"]


def test_clear_empties_the_log():
    log = ActivityLog()
    log.start("a", "Record", "", "record")
    log.start("b", "Record", "", "record")
    log.clear()
    assert log.entries_desc() == []


def test_export_text_contains_key_fields_newest_first():
    log = ActivityLog()
    id1 = log.start("task_a", "Play", "loop info", "play")
    log.finish(id1, "completed")
    log.log_instant("task_b", "Save to Queue", "", "play")
    text = log.export_text()
    lines = text.split("\n")
    assert len(lines) == 2
    # newest (task_b) first
    assert "task_b" in lines[0]
    assert "Save to Queue" in lines[0]
    assert "task_a" in lines[1]
    assert "Play" in lines[1]
    assert "COMPLETED" in lines[1]
    assert "loop info" in lines[1]


def test_export_text_empty_log():
    log = ActivityLog()
    assert log.export_text() == ""


def test_max_entries_caps_memory_and_keeps_newest():
    log = ActivityLog()
    for i in range(MAX_ENTRIES + 10):
        log.start(f"task_{i}", "Record", "", "record")
    entries = log.entries_desc()
    assert len(entries) == MAX_ENTRIES
    # the oldest ones (task_0..task_9) should have been dropped, newest kept
    names = {e.name for e in entries}
    assert "task_0" not in names
    assert f"task_{MAX_ENTRIES + 9}" in names


def test_thread_safety_concurrent_starts_dont_corrupt_or_lose_entries():
    import threading

    log = ActivityLog()
    errors = []

    def worker(n):
        try:
            for i in range(20):
                log.start(f"t{n}_{i}", "Record", "", "record")
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len(log.entries_desc()) == 200
    ids = [e.id for e in log.entries_desc()]
    assert len(ids) == len(set(ids))  # no duplicate/corrupted ids


def test_append_description_adds_to_existing_text():
    log = ActivityLog()
    entry_id = log.start("task1", "Play", "2 loop(s).", "play")

    log.append_description(entry_id, "Screen recording: 00:00:05.")

    entry = log.entries_desc()[0]
    assert entry.description == "2 loop(s). Screen recording: 00:00:05."


def test_append_description_sets_outright_when_no_existing_text():
    log = ActivityLog()
    entry_id = log.start("task1", "Play", "", "play")

    log.append_description(entry_id, "Screen recording: 00:00:05.")

    entry = log.entries_desc()[0]
    assert entry.description == "Screen recording: 00:00:05."


def test_append_description_silent_no_op_for_unknown_id():
    log = ActivityLog()
    log.start("task1", "Play", "hi", "play")
    log.append_description(999999, "should not raise")  # must not raise
    assert log.entries_desc()[0].description == "hi"


def test_append_description_works_on_a_finished_entry_too():
    log = ActivityLog()
    entry_id = log.start("task1", "Play", "1 loop(s).", "play")
    log.finish(entry_id, "completed")

    log.append_description(entry_id, "Screen recording: 00:00:10.")

    entry = log.entries_desc()[0]
    assert entry.description == "1 loop(s). Screen recording: 00:00:10."
