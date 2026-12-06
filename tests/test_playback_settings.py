import tempfile
from pathlib import Path

import pytest

from memory_asst import playback_settings


@pytest.fixture(autouse=True)
def isolated_settings_path(monkeypatch):
    tmpdir = Path(tempfile.mkdtemp())
    monkeypatch.setattr(playback_settings, "SETTINGS_PATH", tmpdir / "playback_settings.json")
    yield


# -- load_settings / defaults -------------------------------------------------

def test_default_settings_match_players_old_hardcoded_defaults():
    settings = playback_settings.load_settings()
    assert settings["settle_ms"] == 30
    assert settings["speed"] == 1.0


def test_load_settings_survives_missing_file():
    assert not playback_settings.SETTINGS_PATH.exists()
    assert playback_settings.load_settings() == playback_settings._default_settings()


def test_load_settings_survives_corrupt_file():
    playback_settings.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    playback_settings.SETTINGS_PATH.write_text("{not valid json")
    assert playback_settings.load_settings() == playback_settings._default_settings()


def test_load_settings_ignores_out_of_range_stored_values():
    playback_settings.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    playback_settings.SETTINGS_PATH.write_text('{"settle_ms": 99999, "speed": -3}')
    settings = playback_settings.load_settings()
    assert settings["settle_ms"] == playback_settings.DEFAULT_SETTLE_MS
    assert settings["speed"] == playback_settings.DEFAULT_SPEED


def test_load_settings_ignores_non_numeric_stored_values():
    playback_settings.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    playback_settings.SETTINGS_PATH.write_text('{"settle_ms": "fast", "speed": "x"}')
    settings = playback_settings.load_settings()
    assert settings["settle_ms"] == playback_settings.DEFAULT_SETTLE_MS
    assert settings["speed"] == playback_settings.DEFAULT_SPEED


# -- validate_settle_ms --------------------------------------------------------

def test_validate_settle_ms_accepts_in_range():
    assert playback_settings.validate_settle_ms(0) == (True, "")
    assert playback_settings.validate_settle_ms(30) == (True, "")
    assert playback_settings.validate_settle_ms(500) == (True, "")


def test_validate_settle_ms_rejects_out_of_range():
    ok, err = playback_settings.validate_settle_ms(-1)
    assert not ok and err
    ok, err = playback_settings.validate_settle_ms(501)
    assert not ok and err


def test_validate_settle_ms_rejects_non_numeric():
    ok, err = playback_settings.validate_settle_ms("fast")
    assert not ok and err


# -- validate_speed -------------------------------------------------------------

def test_validate_speed_accepts_in_range():
    assert playback_settings.validate_speed(0.1) == (True, "")
    assert playback_settings.validate_speed(1.0) == (True, "")
    assert playback_settings.validate_speed(5.0) == (True, "")


def test_validate_speed_rejects_out_of_range():
    ok, err = playback_settings.validate_speed(0)
    assert not ok and err
    ok, err = playback_settings.validate_speed(5.1)
    assert not ok and err


def test_validate_speed_rejects_non_numeric():
    ok, err = playback_settings.validate_speed("fast")
    assert not ok and err


# -- save_settings / reset_settings ---------------------------------------------

def test_save_settings_persists_and_round_trips():
    ok, err, settings = playback_settings.save_settings(80, 2.0, verify_focus=True)
    assert ok and err == ""
    assert settings == {"settle_ms": 80.0, "speed": 2.0, "verify_focus": True,
                         "restore_window_state": False}
    assert playback_settings.load_settings() == {"settle_ms": 80.0, "speed": 2.0,
                                                    "verify_focus": True,
                                                    "restore_window_state": False}


def test_save_settings_rejects_bad_settle_and_leaves_disk_unchanged():
    playback_settings.save_settings(30, 1.0)
    ok, err, settings = playback_settings.save_settings(9999, 1.0)
    assert not ok and err
    # Unchanged -- still whatever was saved before the bad call.
    assert playback_settings.load_settings() == {"settle_ms": 30.0, "speed": 1.0, "verify_focus": False, "restore_window_state": False}


def test_save_settings_rejects_bad_speed_and_leaves_disk_unchanged():
    playback_settings.save_settings(30, 1.0)
    ok, err, settings = playback_settings.save_settings(30, 0)
    assert not ok and err
    assert playback_settings.load_settings() == {"settle_ms": 30.0, "speed": 1.0, "verify_focus": False, "restore_window_state": False}


def test_save_settings_verify_focus_defaults_to_false():
    ok, err, settings = playback_settings.save_settings(30, 1.0)
    assert ok
    assert settings["verify_focus"] is False


def test_load_settings_coerces_non_bool_verify_focus():
    playback_settings.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    playback_settings.SETTINGS_PATH.write_text('{"verify_focus": "yes"}')
    settings = playback_settings.load_settings()
    assert settings["verify_focus"] is True  # truthy string -> True, never raises


def test_reset_settings_restores_defaults():
    playback_settings.save_settings(80, 2.0)
    settings = playback_settings.reset_settings()
    assert settings == playback_settings._default_settings()
    assert playback_settings.load_settings() == playback_settings._default_settings()


# -- restore_window_state -------------------------------------------------------

def test_restore_window_state_defaults_to_false():
    assert playback_settings.load_settings()["restore_window_state"] is False


def test_save_settings_persists_restore_window_state():
    ok, err, settings = playback_settings.save_settings(30, 1.0, restore_window_state=True)
    assert ok
    assert settings["restore_window_state"] is True
    assert playback_settings.load_settings()["restore_window_state"] is True


def test_save_settings_restore_window_state_independent_of_verify_focus():
    ok, err, settings = playback_settings.save_settings(
        30, 1.0, verify_focus=True, restore_window_state=False)
    assert ok
    assert settings["verify_focus"] is True
    assert settings["restore_window_state"] is False


def test_load_settings_coerces_non_bool_restore_window_state():
    import json
    playback_settings.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    playback_settings.SETTINGS_PATH.write_text(json.dumps(
        {"settle_ms": 30, "speed": 1.0, "verify_focus": False, "restore_window_state": 1}))
    assert playback_settings.load_settings()["restore_window_state"] is True


def test_reset_settings_clears_restore_window_state():
    playback_settings.save_settings(30, 1.0, restore_window_state=True)
    reset = playback_settings.reset_settings()
    assert reset["restore_window_state"] is False
