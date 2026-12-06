import json
import time

from memory_asst.match_history import (
    record_match_score, get_match_score_history, get_recent_scores,
    MAX_HISTORY_PER_STEP, HISTORY_FILENAME,
)


def test_get_match_score_history_empty_when_no_file_exists(tmp_path):
    assert get_match_score_history(tmp_path, 0) == []


def test_record_and_retrieve_single_entry(tmp_path):
    record_match_score(tmp_path, 3, found=True, score=0.91)
    history = get_match_score_history(tmp_path, 3)
    assert len(history) == 1
    assert history[0]["found"] is True
    assert history[0]["score"] == 0.91
    assert history[0]["source"] == "playback"
    assert isinstance(history[0]["t"], float)


def test_record_not_found_stores_none_score(tmp_path):
    record_match_score(tmp_path, 0, found=False, score=None)
    history = get_match_score_history(tmp_path, 0)
    assert len(history) == 1
    assert history[0]["found"] is False
    assert history[0]["score"] is None


def test_history_keyed_independently_per_event_index(tmp_path):
    record_match_score(tmp_path, 0, found=True, score=0.9)
    record_match_score(tmp_path, 1, found=True, score=0.5)
    assert len(get_match_score_history(tmp_path, 0)) == 1
    assert len(get_match_score_history(tmp_path, 1)) == 1
    assert get_match_score_history(tmp_path, 0)[0]["score"] == 0.9
    assert get_match_score_history(tmp_path, 1)[0]["score"] == 0.5


def test_multiple_entries_accumulate_in_chronological_order(tmp_path):
    record_match_score(tmp_path, 0, found=True, score=0.80)
    record_match_score(tmp_path, 0, found=True, score=0.85)
    record_match_score(tmp_path, 0, found=True, score=0.90)
    history = get_match_score_history(tmp_path, 0)
    assert [e["score"] for e in history] == [0.80, 0.85, 0.90]


def test_history_trimmed_to_max_per_step(tmp_path):
    for i in range(MAX_HISTORY_PER_STEP + 10):
        record_match_score(tmp_path, 0, found=True, score=float(i))
    history = get_match_score_history(tmp_path, 0)
    assert len(history) == MAX_HISTORY_PER_STEP
    # Oldest entries dropped first -- the most RECENT ones survive.
    assert history[0]["score"] == 10.0
    assert history[-1]["score"] == float(MAX_HISTORY_PER_STEP + 9)


def test_record_match_score_never_raises_on_unwritable_dir(tmp_path):
    bad_dir = tmp_path / "does_not_exist" / "still_does_not_exist"
    record_match_score(bad_dir, 0, found=True, score=0.9)  # must not raise


def test_get_match_score_history_never_raises_on_corrupt_file(tmp_path):
    (tmp_path / HISTORY_FILENAME).write_text("not valid json{{{")
    assert get_match_score_history(tmp_path, 0) == []


def test_record_match_score_survives_corrupt_existing_file(tmp_path):
    (tmp_path / HISTORY_FILENAME).write_text("not valid json{{{")
    record_match_score(tmp_path, 0, found=True, score=0.9)  # must not raise
    history = get_match_score_history(tmp_path, 0)
    assert len(history) == 1
    assert history[0]["score"] == 0.9


def test_source_parameter_is_stored(tmp_path):
    record_match_score(tmp_path, 0, found=True, score=0.9, source="playback")
    history = get_match_score_history(tmp_path, 0)
    assert history[0]["source"] == "playback"


def test_history_file_is_valid_json_on_disk(tmp_path):
    record_match_score(tmp_path, 5, found=True, score=0.77)
    path = tmp_path / HISTORY_FILENAME
    assert path.exists()
    with open(path) as f:
        data = json.load(f)
    assert "5" in data
    assert data["5"][0]["score"] == 0.77


def test_accepts_string_or_path_task_dir(tmp_path):
    record_match_score(str(tmp_path), 0, found=True, score=0.9)
    assert len(get_match_score_history(str(tmp_path), 0)) == 1
    assert len(get_match_score_history(tmp_path, 0)) == 1


def test_get_recent_scores_trims_to_limit_keeping_most_recent(tmp_path):
    for i in range(10):
        record_match_score(tmp_path, 0, found=True, score=0.5 + i / 100)
    recent = get_recent_scores(tmp_path, 0, limit=3)
    assert len(recent) == 3
    # Oldest-first, same order as get_match_score_history -- the last
    # three of the ten entries recorded.
    assert [round(e["score"], 2) for e in recent] == [0.57, 0.58, 0.59]


def test_get_recent_scores_default_limit_matches_max_history(tmp_path):
    for i in range(25):
        record_match_score(tmp_path, 0, found=True, score=0.5)
    assert len(get_recent_scores(tmp_path, 0)) == MAX_HISTORY_PER_STEP


def test_get_recent_scores_zero_limit_returns_empty(tmp_path):
    record_match_score(tmp_path, 0, found=True, score=0.9)
    assert get_recent_scores(tmp_path, 0, limit=0) == []


def test_get_recent_scores_empty_when_no_history(tmp_path):
    assert get_recent_scores(tmp_path, 0) == []
