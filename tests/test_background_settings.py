from memory_asst import background_settings as bs


def test_defaults_to_disabled(monkeypatch, tmp_path):
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    assert bs.load_settings() == {"enabled": False}


def test_save_and_load_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")
    ok, err, settings = bs.save_settings(True)
    assert ok and err == ""
    assert settings == {"enabled": True}
    assert bs.load_settings() == {"enabled": True}


def test_load_falls_back_to_default_on_corrupt_file(monkeypatch, tmp_path):
    path = tmp_path / "background_settings.json"
    monkeypatch.setattr(bs, "SETTINGS_PATH", path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not valid json")
    assert bs.load_settings() == {"enabled": False}


def test_load_coerces_non_bool_enabled_value(monkeypatch, tmp_path):
    import json
    path = tmp_path / "background_settings.json"
    monkeypatch.setattr(bs, "SETTINGS_PATH", path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": 1}))
    assert bs.load_settings()["enabled"] is True


def test_save_settings_handles_os_error_gracefully(monkeypatch, tmp_path):
    monkeypatch.setattr(bs, "SETTINGS_PATH", tmp_path / "background_settings.json")

    def failing_mkdir(*a, **k):
        raise OSError("Permission denied")

    monkeypatch.setattr(bs.SETTINGS_PATH.parent.__class__, "mkdir", failing_mkdir)
    ok, err, settings = bs.save_settings(True)
    assert ok is False
    assert "Permission denied" in err
