"""
Tests for the "Use relative (%) coordinates" Screen IR feature: an
ImageRecognitionEvent's region can be stored as raw pixels (default,
backward-compatible) or as a percentage of recorded_desktop_size
(region_mode == "relative"), resolved back to absolute pixels against
the CURRENT screen size at playback time via
events.resolve_event_region.
"""

from memory_asst.events import (
    ImageRecognitionEvent, region_to_relative, region_to_absolute, resolve_event_region,
)


def test_region_to_relative_and_back_round_trips():
    region = [100, 200, 300, 400]
    desktop_size = [1000, 800]
    pct = region_to_relative(region, desktop_size)
    assert pct == [10.0, 25.0, 30.0, 50.0]
    back = region_to_absolute(pct, desktop_size)
    assert back == region


def test_region_to_relative_handles_degenerate_desktop_size():
    region = [10, 20, 30, 40]
    assert region_to_relative(region, [0, 0]) == region
    assert region_to_relative(region, []) == region


def test_resolve_event_region_pixels_mode_passthrough():
    evt = ImageRecognitionEvent(region=[10, 20, 30, 40], region_mode="pixels",
                                 recorded_desktop_size=[1920, 1080])
    assert resolve_event_region(evt) == [10, 20, 30, 40]


def test_resolve_event_region_relative_mode_converts_against_current_screen(monkeypatch):
    import memory_asst.events as events_mod
    import memory_asst.overlay as overlay_mod
    monkeypatch.setattr(overlay_mod, "_physical_screen_size", lambda: (2000, 1000))

    # Recorded at a smaller resolution, region occupies the left half
    # vertically centered -- as percentages, that's independent of the
    # ORIGINAL recorded_desktop_size once stored.
    evt = ImageRecognitionEvent(region=[0.0, 25.0, 50.0, 75.0], region_mode="relative",
                                 recorded_desktop_size=[1000, 500])
    resolved = resolve_event_region(evt)
    assert resolved == [0, 250, 1000, 750]


def test_resolve_event_region_falls_back_when_screen_size_unavailable(monkeypatch):
    import memory_asst.overlay as overlay_mod
    monkeypatch.setattr(overlay_mod, "_physical_screen_size", lambda: None)
    evt = ImageRecognitionEvent(region=[10.5, 20.5, 30.5, 40.5], region_mode="relative",
                                 recorded_desktop_size=[1000, 500])
    resolved = resolve_event_region(evt)
    assert resolved == [10, 20, 30, 40] or resolved == [11, 21, 31, 41]  # rounding, either is fine


def test_build_screen_ir_event_stores_relative_when_requested(tmp_path, monkeypatch):
    from memory_asst.webui_app import Api
    api = Api()
    api._authenticated = True
    result = {
        "region": [100, 200, 300, 400],
        "recorded_desktop_size": [1000, 800],
        "region_mode": "relative",
        "primary_actions": [],
        "fallback_actions": [],
        "template_source": "screenshot",
    }
    evt = api._build_screen_ir_event("step_0000.png", result)
    assert evt.region_mode == "relative"
    assert evt.region == [10.0, 25.0, 30.0, 50.0]


def test_build_screen_ir_event_defaults_to_pixels(tmp_path, monkeypatch):
    from memory_asst.webui_app import Api
    api = Api()
    api._authenticated = True
    result = {
        "region": [100, 200, 300, 400],
        "recorded_desktop_size": [1000, 800],
        "primary_actions": [],
        "fallback_actions": [],
        "template_source": "screenshot",
    }
    evt = api._build_screen_ir_event("step_0000.png", result)
    assert evt.region_mode == "pixels"
    assert evt.region == [100, 200, 300, 400]
