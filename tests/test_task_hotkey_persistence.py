from memory_asst import task_hotkey_persistence as thp


def test_load_returns_empty_dict_when_no_file(monkeypatch, tmp_path):
    monkeypatch.setattr(thp, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(thp, "TASK_HOTKEYS_PATH", tmp_path / "does_not_exist.json")
    assert thp.load_task_hotkeys() == {}


def test_save_and_load_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(thp, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(thp, "TASK_HOTKEYS_PATH", tmp_path / "task_hotkeys.json")
    assignments = {
        "/recordings/foo/task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"},
        "/queues/bar": {"kind": "queue", "combo": "<ctrl>+<alt>+<shift>+e"},
    }
    thp.save_task_hotkeys(assignments)
    loaded = thp.load_task_hotkeys()
    assert loaded == assignments


def test_load_returns_empty_dict_on_corrupt_json(monkeypatch, tmp_path):
    path = tmp_path / "task_hotkeys.json"
    monkeypatch.setattr(thp, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(thp, "TASK_HOTKEYS_PATH", path)
    path.write_text("{not valid json")
    assert thp.load_task_hotkeys() == {}


def test_load_returns_empty_dict_when_top_level_not_a_dict(monkeypatch, tmp_path):
    path = tmp_path / "task_hotkeys.json"
    monkeypatch.setattr(thp, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(thp, "TASK_HOTKEYS_PATH", path)
    path.write_text("[1, 2, 3]")
    assert thp.load_task_hotkeys() == {}


def test_load_skips_malformed_entries_but_keeps_valid_ones(monkeypatch, tmp_path):
    path = tmp_path / "task_hotkeys.json"
    monkeypatch.setattr(thp, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(thp, "TASK_HOTKEYS_PATH", path)
    path.write_text(
        '{"/good/task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}, '
        '"/bad1": {"kind": "not_a_real_kind", "combo": "<ctrl>+w"}, '
        '"/bad2": {"kind": "task"}, '
        '"/bad3": "not even a dict", '
        '"/bad4": {"kind": "queue", "combo": ""}}'
    )
    loaded = thp.load_task_hotkeys()
    assert loaded == {"/good/task.json": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}


def test_save_strips_unknown_fields_and_malformed_entries(monkeypatch, tmp_path):
    monkeypatch.setattr(thp, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(thp, "TASK_HOTKEYS_PATH", tmp_path / "task_hotkeys.json")
    thp.save_task_hotkeys({
        "/a": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w", "name": "stray extra field"},
        "/b": {"kind": "bogus", "combo": "<ctrl>+w"},
    })
    loaded = thp.load_task_hotkeys()
    assert loaded == {"/a": {"kind": "task", "combo": "<ctrl>+<alt>+<shift>+w"}}


def test_clear_removes_file(monkeypatch, tmp_path):
    path = tmp_path / "task_hotkeys.json"
    monkeypatch.setattr(thp, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(thp, "TASK_HOTKEYS_PATH", path)
    thp.save_task_hotkeys({"/a": {"kind": "task", "combo": "<ctrl>+w"}})
    assert path.is_file()
    thp.clear_task_hotkeys()
    assert not path.is_file()


def test_clear_is_a_noop_when_file_never_existed(monkeypatch, tmp_path):
    monkeypatch.setattr(thp, "TASK_HOTKEYS_DIR", tmp_path)
    monkeypatch.setattr(thp, "TASK_HOTKEYS_PATH", tmp_path / "does_not_exist.json")
    thp.clear_task_hotkeys()  # must not raise
