from argparse import Namespace

import pytest

from memory_asst import hotkeys
from memory_asst.cli import cmd_hkstart, cmd_hkstop


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(hotkeys, "CONFIG_PATH", tmp_path / "config.json")
    yield


def _args(update=False, reset=False):
    return Namespace(update=update, reset=reset)


def test_hkstart_plain_shows_defaults_and_current(capsys):
    cmd_hkstart(_args())
    out = capsys.readouterr().out
    assert "Default start hotkey: Ctrl+Alt+Shift+R" in out
    assert "Default stop hotkey:  Ctrl+Alt+Shift+T" in out
    assert "Current start hotkey: Ctrl+Alt+Shift+R (default)" in out


def test_hkstart_update_sets_chosen_hotkey(monkeypatch, capsys):
    # Candidate #3 is Ctrl+Alt+Shift+C per hotkeys.CANDIDATES ordering.
    monkeypatch.setattr("builtins.input", lambda *_: "3")
    cmd_hkstart(_args(update=True))
    out = capsys.readouterr().out
    assert "Available hotkeys:" in out
    assert hotkeys.get_start_hotkey() == hotkeys.CANDIDATES[2].hotkey
    assert "Start hotkey set to" in out


def test_hkstart_update_cancelled_with_empty_input(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "")
    cmd_hkstart(_args(update=True))
    assert hotkeys.get_start_hotkey() == hotkeys.DEFAULT_RECORD_TOGGLE  # unchanged


def test_hkstart_update_rejects_hotkey_already_used_by_stop(monkeypatch, capsys):
    # Default stop hotkey is candidate #2 (Ctrl+Alt+Shift+T).
    monkeypatch.setattr("builtins.input", lambda *_: "2")
    cmd_hkstart(_args(update=True))
    out = capsys.readouterr().out
    assert "already used by the other action" in out
    assert hotkeys.get_start_hotkey() == hotkeys.DEFAULT_RECORD_TOGGLE  # unchanged


def test_hkstart_reset_restores_default(monkeypatch):
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f11")
    cmd_hkstart(_args(reset=True))
    assert hotkeys.get_start_hotkey() == hotkeys.DEFAULT_RECORD_TOGGLE


def test_hkstop_update_sets_chosen_hotkey(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda *_: "3")
    cmd_hkstop(_args(update=True))
    assert hotkeys.get_stop_hotkey() == hotkeys.CANDIDATES[2].hotkey


def test_hkstop_reset_restores_default():
    hotkeys.set_stop_hotkey("<ctrl>+<alt>+f12")
    cmd_hkstop(_args(reset=True))
    assert hotkeys.get_stop_hotkey() == hotkeys._LEGACY_DEFAULT_STOP


def test_start_and_stop_customization_are_independent(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "3")  # candidate #3 (Ctrl+Alt+Shift+C)
    cmd_hkstart(_args(update=True))
    monkeypatch.setattr("builtins.input", lambda *_: "4")  # candidate #4 (Ctrl+Alt+Shift+P)
    cmd_hkstop(_args(update=True))
    assert hotkeys.get_start_hotkey() == hotkeys.CANDIDATES[2].hotkey
    assert hotkeys.get_stop_hotkey() == hotkeys.CANDIDATES[3].hotkey
