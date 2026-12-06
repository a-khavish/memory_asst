"""Tests for notifications.py."""

import json
import threading

from memory_asst import notifications, ui_settings


class FakeTray:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def notify(self, message, title=None):
        if self.fail:
            raise RuntimeError("simulated tray failure")
        self.calls.append((message, title))
        return True


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_settings, "SETTINGS_PATH", tmp_path / "ui_settings.json")


# -- settings -----------------------------------------------------------

def test_load_settings_defaults(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    settings = notifications.load_settings()
    assert settings["desktopEnabled"] is True
    assert settings["webhookUrl"] == ""
    assert settings["eventsEnabled"]["started"] is True
    assert settings["eventsEnabled"]["about_to_start"] is False
    assert settings["leadTimeSeconds"] == 30


def test_save_and_reload_settings_roundtrip(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    saved = notifications.save_settings(
        desktop_enabled=False, webhook_url="https://example.com/hook",
        events_enabled={"started": False, "completed": True, "failed": True,
                         "about_to_start": True, "about_to_end": True},
        lead_time_seconds=60)
    assert saved["desktopEnabled"] is False
    assert saved["webhookUrl"] == "https://example.com/hook"
    assert saved["leadTimeSeconds"] == 60

    reloaded = notifications.load_settings()
    assert reloaded == saved


def test_save_settings_clamps_negative_lead_time(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    saved = notifications.save_settings(True, "", {}, lead_time_seconds=-5)
    assert saved["leadTimeSeconds"] == 0


def test_save_settings_rejects_malformed_webhook_url(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    try:
        notifications.save_settings(True, "example.com/hook", {}, lead_time_seconds=30)
        assert False, "expected a ValueError for a scheme-less webhook URL"
    except ValueError as e:
        assert "http://" in str(e) or "https://" in str(e)
    # Nothing should have been persisted by the rejected call.
    assert notifications.load_settings()["webhookUrl"] == ""


def test_save_settings_accepts_https_webhook_url(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    saved = notifications.save_settings(True, "https://example.com/hook", {}, lead_time_seconds=30)
    assert saved["webhookUrl"] == "https://example.com/hook"


def test_save_settings_accepts_blank_webhook_url(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    saved = notifications.save_settings(True, "   ", {}, lead_time_seconds=30)
    assert saved["webhookUrl"] == ""


def test_load_settings_ignores_corrupt_stored_value(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ui_settings.set("notifications", "not a dict")
    settings = notifications.load_settings()
    assert settings["desktopEnabled"] is True  # falls back to defaults


# -- notify: desktop channel ---------------------------------------------

def test_notify_calls_tray_when_enabled(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    tray = FakeTray()
    notifications.notify(tray, "started", "My Task")
    assert len(tray.calls) == 1
    assert "My Task" in tray.calls[0][0]


def test_notify_skips_disabled_event_type(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    notifications.save_settings(True, "", {"about_to_start": False}, 30)
    tray = FakeTray()
    notifications.notify(tray, "about_to_start", "My Task")
    assert tray.calls == []


def test_notify_skips_desktop_when_disabled_in_settings(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    notifications.save_settings(False, "", {"started": True}, 30)
    tray = FakeTray()
    notifications.notify(tray, "started", "My Task")
    assert tray.calls == []


def test_notify_handles_none_tray_gracefully(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    notifications.notify(None, "started", "My Task")  # must not raise


def test_notify_swallows_tray_exception(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    tray = FakeTray(fail=True)
    notifications.notify(tray, "started", "My Task")  # must not raise


def test_notify_message_override_replaces_generic_wording(tmp_path, monkeypatch):
    """The scheduler's own "session was locked" case (see webui_app.py's
    _run_scheduled_item/_schedule_worker) needs a more specific
    sentence than the generic per-event default -- confirmed here that
    passing message_override actually replaces it, not just adds to
    it, and that the event still has to be enabled/gated exactly like
    any other call under that same event_type."""
    _isolate(tmp_path, monkeypatch)
    tray = FakeTray()
    notifications.notify(tray, "failed", "My Task",
                          message_override="'My Task' failed -- the session was locked.")
    assert len(tray.calls) == 1
    assert tray.calls[0][0] == "'My Task' failed -- the session was locked."


def test_notify_message_override_still_respects_event_type_gating(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    notifications.save_settings(True, "", {"failed": False}, 30)
    tray = FakeTray()
    notifications.notify(tray, "failed", "My Task", message_override="custom text")
    assert tray.calls == []


def test_notify_without_message_override_uses_generic_wording(tmp_path, monkeypatch):
    """Regression check: omitting message_override (every pre-existing
    call site) must still produce exactly the same generic wording as
    before this parameter was added."""
    _isolate(tmp_path, monkeypatch)
    tray = FakeTray()
    notifications.notify(tray, "failed", "My Task")
    assert tray.calls[0][0] == "'My Task' failed."


def test_notify_unknown_event_type_does_not_raise(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    notifications.save_settings(True, "", {}, 30)
    tray = FakeTray()
    notifications.notify(tray, "some_unknown_event", "My Task")  # events_enabled lookup returns False -> no-op


# -- notify: webhook channel ---------------------------------------------

def test_notify_posts_webhook_when_configured(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    posted = {}

    def fake_post(url, event_type, task_name, details):
        posted["url"] = url
        posted["event_type"] = event_type
        posted["task_name"] = task_name
        posted["details"] = details
        return True

    monkeypatch.setattr(notifications, "_post_webhook", fake_post)
    notifications.save_settings(False, "https://example.com/hook", {"completed": True}, 30)
    notifications.notify(None, "completed", "My Task", details={"foo": "bar"})
    assert posted["url"] == "https://example.com/hook"
    assert posted["event_type"] == "completed"
    assert posted["task_name"] == "My Task"
    assert posted["details"] == {"foo": "bar"}


def test_notify_no_webhook_call_when_url_empty(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(notifications, "_post_webhook", lambda *a, **k: called.append(1))
    notifications.notify(None, "completed", "My Task")
    assert called == []


def test_post_webhook_sends_expected_json_payload():
    received = {}

    class Handler:
        def __call__(self, *args, **kwargs):
            pass

    import http.server

    class TestHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            received["body"] = json.loads(body)
            received["content_type"] = self.headers.get("Content-Type")
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass  # quiet test output

    server = http.server.HTTPServer(("127.0.0.1", 0), TestHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()

    ok = notifications._post_webhook(
        f"http://127.0.0.1:{port}/", "completed", "My Task", {"steps": 5})
    thread.join(timeout=5)

    assert ok is True
    assert received["body"]["event_type"] == "completed"
    assert received["body"]["task_name"] == "My Task"
    assert received["body"]["details"] == {"steps": 5}
    assert "timestamp" in received["body"]
    assert received["content_type"] == "application/json"


def test_post_webhook_returns_false_on_unreachable_url():
    ok = notifications._post_webhook(
        "http://127.0.0.1:1/unreachable", "completed", "My Task", None)
    assert ok is False


# -- notify: master on/off switch (Account section) ----------------------

def test_notify_noop_when_master_disabled(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ui_settings.set(notifications.MASTER_ENABLED_KEY, False)
    tray = FakeTray()
    called = []
    monkeypatch.setattr(notifications, "_post_webhook", lambda *a, **k: called.append(1))
    notifications.save_settings(True, "https://example.com/hook", {"started": True}, 30)
    notifications.notify(tray, "started", "My Task")
    assert tray.calls == []
    assert called == []


def test_notify_fires_when_master_explicitly_enabled(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ui_settings.set(notifications.MASTER_ENABLED_KEY, True)
    tray = FakeTray()
    notifications.notify(tray, "started", "My Task")
    assert len(tray.calls) == 1


def test_notify_fires_when_master_unset_defaults_true(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    # Never touched -- must behave exactly as before this setting existed.
    assert ui_settings.get(notifications.MASTER_ENABLED_KEY) is None
    tray = FakeTray()
    notifications.notify(tray, "started", "My Task")
    assert len(tray.calls) == 1


# -- Api master toggle methods ---------------------------------------------

def test_api_notifications_master_enabled_default_true(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from memory_asst.webui_app import Api
    api = Api()
    assert api.get_notifications_master_enabled() is True


def test_api_notifications_master_enabled_set_then_get_roundtrip(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from memory_asst.webui_app import Api
    api = Api()
    result = api.set_notifications_master_enabled(False)
    assert result["ok"] is True
    assert api.get_notifications_master_enabled() is False

    result = api.set_notifications_master_enabled(True)
    assert result["ok"] is True
    assert api.get_notifications_master_enabled() is True
