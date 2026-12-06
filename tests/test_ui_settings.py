"""Tests for ui_settings.py and Api.get_ui_setting/set_ui_setting."""

from memory_asst import ui_settings
from memory_asst.webui_app import Api


def test_get_default_when_never_set(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    assert ui_settings.get("foo", "bar") == "bar"
    assert ui_settings.get("foo") is None


def test_set_then_get_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    assert ui_settings.set("panelCollapsed:x", False) is True
    assert ui_settings.get("panelCollapsed:x") is False
    assert ui_settings.get("panelCollapsed:y", True) is True


def test_corrupt_file_falls_back_to_default(tmp_path, monkeypatch):
    path = tmp_path / "ui_settings.json"
    path.write_text("not json")
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", path)
    assert ui_settings.get("foo", "default") == "default"


def test_api_get_set_ui_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")
    api = Api()
    api._authenticated = True
    result = api.set_ui_setting("myKey", 42)
    assert result["ok"] is True
    assert api.get_ui_setting("myKey") == 42
    assert api.get_ui_setting("missingKey", "fallback") == "fallback"
