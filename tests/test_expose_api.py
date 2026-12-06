import tempfile
from pathlib import Path

import pytest

from memory_asst import expose_api


@pytest.fixture(autouse=True)
def isolated_settings_path(monkeypatch):
    tmpdir = Path(tempfile.mkdtemp())
    monkeypatch.setattr(expose_api, "SETTINGS_PATH", tmpdir / "expose_api.json")
    yield


# -- load_settings / defaults -------------------------------------------------

def test_default_settings_disabled_and_record_hidden():
    settings = expose_api.load_settings()
    assert settings["enabled"] is False
    assert settings["port"] == expose_api.DEFAULT_PORT
    # Expose API is always forced private; Account and Record both
    # default private but are still user-toggleable; everything else
    # defaults visible. See expose_api.py's _ALWAYS_HIDDEN_SECTIONS /
    # _DEFAULT_PRIVATE_SECTIONS.
    assert settings["visibility"]["record"] is True
    assert settings["visibility"]["expose-api"] is True
    assert settings["visibility"]["account"] is True
    for section in expose_api.ALL_SECTIONS:
        if section not in expose_api._DEFAULT_PRIVATE_SECTIONS:
            assert settings["visibility"][section] is False


def test_load_settings_survives_missing_file():
    assert not expose_api.SETTINGS_PATH.exists()
    settings = expose_api.load_settings()
    assert settings == expose_api._default_settings()


def test_load_settings_survives_corrupt_file():
    expose_api.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    expose_api.SETTINGS_PATH.write_text("{not valid json")
    settings = expose_api.load_settings()
    assert settings == expose_api._default_settings()


# -- validate_port -------------------------------------------------------------

def test_validate_port_accepts_normal_port():
    assert expose_api.validate_port(8765) == ""


def test_validate_port_rejects_out_of_range():
    assert expose_api.validate_port(0) != ""
    assert expose_api.validate_port(70000) != ""


def test_validate_port_rejects_non_numeric():
    assert expose_api.validate_port("not a number") != ""
    assert expose_api.validate_port(None) != ""


def test_validate_port_warns_on_privileged_port():
    assert expose_api.validate_port(80) != ""


# -- save_settings / reset_settings --------------------------------------------

def test_save_settings_persists():
    ok, error, settings = expose_api.save_settings(True, 9999, {"play": True})
    assert ok is True
    assert error == ""
    reloaded = expose_api.load_settings()
    assert reloaded["enabled"] is True
    assert reloaded["port"] == 9999
    assert reloaded["visibility"]["play"] is True


def test_save_settings_rejects_invalid_port_when_enabled():
    ok, error, settings = expose_api.save_settings(True, 999999, {})
    assert ok is False
    assert error != ""
    # Must not have overwritten the previous (default) settings.
    assert expose_api.load_settings() == expose_api._default_settings()


def test_save_settings_skips_port_validation_when_disabled():
    """An out-of-range port shouldn't block saving if the API isn't
    even being turned on -- the port field is meaningless while
    disabled."""
    ok, error, settings = expose_api.save_settings(False, 999999, {})
    assert ok is True


def test_save_settings_record_defaults_private_but_is_toggleable():
    """Record used to be forced permanently hidden; it's a real
    (non-forced) default now instead -- omitting it falls back to
    private, but it can be explicitly set visible, and that choice
    persists. See expose_api.py's module docstring's 'Section
    visibility, and Expose API's own special case'."""
    ok, error, settings = expose_api.save_settings(True, 9999, {"play": True})
    assert settings["visibility"]["record"] is True  # omitted -> defaults private

    ok, error, settings = expose_api.save_settings(True, 9999, {"record": False})
    assert ok is True
    assert settings["visibility"]["record"] is False
    reloaded = expose_api.load_settings()
    assert reloaded["visibility"]["record"] is False


# -- public_access_keep_alive: Public Access's own persisted toggle ------------

def test_public_access_keep_alive_defaults_false():
    assert expose_api.load_settings()["public_access_keep_alive"] is False


def test_save_public_access_keep_alive_persists_true():
    settings = expose_api.save_public_access_keep_alive(True)
    assert settings["public_access_keep_alive"] is True
    reloaded = expose_api.load_settings()
    assert reloaded["public_access_keep_alive"] is True


def test_save_public_access_keep_alive_persists_false():
    expose_api.save_public_access_keep_alive(True)
    settings = expose_api.save_public_access_keep_alive(False)
    assert settings["public_access_keep_alive"] is False
    reloaded = expose_api.load_settings()
    assert reloaded["public_access_keep_alive"] is False


def test_save_public_access_keep_alive_does_not_disturb_other_settings():
    """A defense-in-depth property this session specifically fixed a
    real bug for: toggling this one field must never reset or lose
    anything else already saved (port, visibility, Network API's own
    enabled state)."""
    expose_api.save_settings(True, 9999, {"play": False, "queue": True})
    expose_api.save_public_access_keep_alive(True)
    reloaded = expose_api.load_settings()
    assert reloaded["enabled"] is True
    assert reloaded["port"] == 9999
    assert reloaded["visibility"]["play"] is False
    assert reloaded["visibility"]["queue"] is True
    assert reloaded["public_access_keep_alive"] is True


def test_save_settings_preserves_existing_public_access_keep_alive():
    """The reverse direction of the bug above: saving the Network API
    port/visibility form (a completely different action, a different
    button in the UI) must not silently reset Public Access's own
    separate, already-saved keep-alive choice back to its default."""
    expose_api.save_public_access_keep_alive(True)
    expose_api.save_settings(True, 8080, {"play": True})
    reloaded = expose_api.load_settings()
    assert reloaded["public_access_keep_alive"] is True


def test_save_settings_preserves_keep_alive_when_it_was_false_too():
    expose_api.save_public_access_keep_alive(False)
    expose_api.save_settings(True, 8080, {"play": True})
    reloaded = expose_api.load_settings()
    assert reloaded["public_access_keep_alive"] is False


def test_reset_settings_clears_public_access_keep_alive():
    expose_api.save_public_access_keep_alive(True)
    expose_api.reset_settings()
    reloaded = expose_api.load_settings()
    assert reloaded["public_access_keep_alive"] is False


def test_load_settings_tolerates_missing_public_access_keep_alive_key():
    """A settings file saved before this field existed (or hand-
    edited) has no "public_access_keep_alive" key at all -- must
    default to False, not raise or leave it missing."""
    expose_api.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    expose_api.SETTINGS_PATH.write_text('{"enabled": true, "port": 9999}')
    settings = expose_api.load_settings()
    assert settings["public_access_keep_alive"] is False
    assert settings["enabled"] is True


# -- send_link_settings (WhatsApp/Email public URL auto-send) -----------------

def test_send_link_settings_default_both_false():
    settings = expose_api.load_settings()["send_link_settings"]
    assert settings == {"whatsapp_enabled": False, "email_enabled": False}


def test_save_send_link_settings_persists_both_true():
    settings = expose_api.save_send_link_settings(True, True)
    assert settings["send_link_settings"] == {"whatsapp_enabled": True, "email_enabled": True}
    reloaded = expose_api.load_settings()
    assert reloaded["send_link_settings"] == {"whatsapp_enabled": True, "email_enabled": True}


def test_save_send_link_settings_persists_independently():
    settings = expose_api.save_send_link_settings(True, False)
    assert settings["send_link_settings"] == {"whatsapp_enabled": True, "email_enabled": False}


def test_save_send_link_settings_does_not_disturb_other_settings():
    expose_api.save_settings(True, 9999, {"play": False, "queue": True})
    expose_api.save_public_access_keep_alive(True)
    expose_api.save_send_link_settings(True, True)
    reloaded = expose_api.load_settings()
    assert reloaded["enabled"] is True
    assert reloaded["port"] == 9999
    assert reloaded["visibility"]["play"] is False
    assert reloaded["public_access_keep_alive"] is True
    assert reloaded["send_link_settings"] == {"whatsapp_enabled": True, "email_enabled": True}


def test_save_settings_preserves_existing_send_link_settings():
    """Same reasoning as the equivalent public_access_keep_alive test
    -- saving the unrelated Network API port/visibility form must not
    silently reset this independent toggle."""
    expose_api.save_send_link_settings(True, True)
    expose_api.save_settings(True, 8080, {"play": True})
    reloaded = expose_api.load_settings()
    assert reloaded["send_link_settings"] == {"whatsapp_enabled": True, "email_enabled": True}


def test_reset_settings_clears_send_link_settings():
    expose_api.save_send_link_settings(True, True)
    expose_api.reset_settings()
    reloaded = expose_api.load_settings()
    assert reloaded["send_link_settings"] == {"whatsapp_enabled": False, "email_enabled": False}


def test_load_settings_tolerates_missing_send_link_settings_key():
    expose_api.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    expose_api.SETTINGS_PATH.write_text('{"enabled": true, "port": 9999}')
    settings = expose_api.load_settings()
    assert settings["send_link_settings"] == {"whatsapp_enabled": False, "email_enabled": False}


def test_load_settings_tolerates_malformed_send_link_settings_value():
    """A hand-edited or corrupted settings file where send_link_
    settings isn't even a dict must not raise -- falls back to the
    same safe default."""
    expose_api.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    expose_api.SETTINGS_PATH.write_text('{"enabled": true, "send_link_settings": "not-a-dict"}')
    settings = expose_api.load_settings()
    assert settings["send_link_settings"] == {"whatsapp_enabled": False, "email_enabled": False}


def test_save_settings_forces_expose_api_hidden_regardless_of_input():
    """Same tamper-resistance guarantee as Record used to have, for
    the same self-referential reason -- see _ALWAYS_HIDDEN_SECTIONS."""
    ok, error, settings = expose_api.save_settings(
        True, 9999, {"expose-api": False, "play": True})
    assert ok is True
    assert settings["visibility"]["expose-api"] is True
    reloaded = expose_api.load_settings()
    assert reloaded["visibility"]["expose-api"] is True


def test_save_settings_account_defaults_private_but_is_toggleable():
    """Unlike Record/Expose API, Account is a real (non-forced) default
    -- omitting it falls back to private, but it can be explicitly set
    visible, and that choice persists."""
    ok, error, settings = expose_api.save_settings(True, 9999, {"play": True})
    assert settings["visibility"]["account"] is True  # omitted -> defaults private

    ok, error, settings = expose_api.save_settings(True, 9999, {"account": False})
    assert ok is True
    assert settings["visibility"]["account"] is False
    reloaded = expose_api.load_settings()
    assert reloaded["visibility"]["account"] is False


def test_save_settings_screen_recording_defaults_private_but_is_toggleable():
    """Screen Recording joins Record/Account as default-private (raw
    screen-capture footage, not just task metadata) but is a real,
    toggleable setting, not forced -- same pattern as Record/Account
    above."""
    ok, error, settings = expose_api.save_settings(True, 9999, {"play": True})
    assert settings["visibility"]["screen-recording"] is True  # omitted -> defaults private

    ok, error, settings = expose_api.save_settings(True, 9999, {"screen-recording": False})
    assert ok is True
    assert settings["visibility"]["screen-recording"] is False
    reloaded = expose_api.load_settings()
    assert reloaded["visibility"]["screen-recording"] is False


def test_all_sections_includes_screen_recording():
    assert "screen-recording" in expose_api.ALL_SECTIONS


def test_save_settings_default_port_when_falsy():
    ok, error, settings = expose_api.save_settings(True, None, {})
    assert ok is True
    assert settings["port"] == expose_api.DEFAULT_PORT


def test_reset_settings_restores_defaults():
    expose_api.save_settings(True, 9999, {"play": True, "manage": True})
    expose_api.reset_settings()
    reloaded = expose_api.load_settings()
    assert reloaded == expose_api._default_settings()


# -- _is_record_method / _is_forced_hidden_method / _is_account_method ---------

def test_is_record_method_matches_record_actions():
    assert expose_api._is_record_method("begin_record") is True
    assert expose_api._is_record_method("stop_record") is True
    assert expose_api._is_record_method("cancel_record") is True


def test_is_record_method_does_not_match_unrelated_methods():
    assert expose_api._is_record_method("begin_play") is False
    assert expose_api._is_record_method("get_expose_api_state") is False
    assert expose_api._is_record_method("select_play_task_by_path") is False


def test_is_forced_hidden_method_matches_only_expose_api():
    assert expose_api._is_forced_hidden_method("get_expose_api_state") is True
    assert expose_api._is_forced_hidden_method("save_expose_api_settings") is True
    assert expose_api._is_forced_hidden_method("reset_expose_api_settings") is True
    # Public Access's own control methods carry the exact same
    # "reconfigures this very connection" self-referential risk as
    # Expose API's settings above -- same unconditional block, not a
    # visibility-setting-dependent one.
    assert expose_api._is_forced_hidden_method("download_cloudflared") is True
    assert expose_api._is_forced_hidden_method("get_cloudflared_download_status") is True
    assert expose_api._is_forced_hidden_method("enable_public_access") is True
    assert expose_api._is_forced_hidden_method("disable_public_access") is True
    # Record used to be forced-hidden here too; it's conditionally
    # blocked (via do_POST's own visibility check) now instead, so
    # it's correctly NOT covered by the *unconditional* check anymore.
    assert expose_api._is_forced_hidden_method("begin_record") is False
    assert expose_api._is_forced_hidden_method("select_play_task_by_path") is False
    assert expose_api._is_forced_hidden_method("change_password") is False


def test_is_account_method_matches_account_actions_only():
    assert expose_api._is_account_method("change_password") is True
    assert expose_api._is_account_method("change_username") is True
    assert expose_api._is_account_method("get_current_username") is True
    assert expose_api._is_account_method("begin_play") is False
    assert expose_api._is_account_method("get_expose_api_state") is False


def test_is_screen_recording_method_matches_management_actions_only():
    assert expose_api._is_screen_recording_method("export_screen_recordings") is True
    assert expose_api._is_screen_recording_method("delete_screen_recordings") is True
    assert expose_api._is_screen_recording_method("rename_screen_recording") is True
    assert expose_api._is_screen_recording_method("choose_screen_recording_save_dir") is True
    assert expose_api._is_screen_recording_method("begin_play") is False
    assert expose_api._is_screen_recording_method("get_expose_api_state") is False


def test_is_settings_method_matches_settings_actions_only():
    assert expose_api._is_settings_method("save_background_settings") is True
    assert expose_api._is_settings_method("get_background_settings_state") is True
    assert expose_api._is_settings_method("save_notification_settings") is True
    assert expose_api._is_settings_method("set_notifications_master_enabled") is True
    assert expose_api._is_settings_method("begin_play") is False
    assert expose_api._is_settings_method("get_expose_api_state") is False


def test_settings_section_defaults_private():
    assert "settings" in expose_api.ALL_SECTIONS
    assert "settings" in expose_api._DEFAULT_PRIVATE_SECTIONS
    assert expose_api.load_settings()["visibility"]["settings"] is True


# -- ExposeApiServer.is_remote_call ----------------------------------------------

def test_is_remote_call_false_by_default():
    server = expose_api.ExposeApiServer(api=object())
    assert server.is_remote_call() is False


def test_is_remote_call_true_only_inside_mark_remote_call():
    server = expose_api.ExposeApiServer(api=object())
    with server._mark_remote_call("some-token"):
        assert server.is_remote_call() is True
    assert server.is_remote_call() is False


def test_is_remote_call_authenticated_reflects_the_stored_token():
    server = expose_api.ExposeApiServer(api=object())
    token = server.issue_session()

    with server._mark_remote_call(token):
        assert server.is_remote_call_authenticated() is True
    with server._mark_remote_call("not-a-real-token"):
        assert server.is_remote_call_authenticated() is False
    with server._mark_remote_call(None):
        assert server.is_remote_call_authenticated() is False
    # Outside any remote call at all -- nothing to be authenticated as.
    assert server.is_remote_call_authenticated() is False


def test_invalidate_current_session_only_removes_that_one_token():
    server = expose_api.ExposeApiServer(api=object())
    token_a = server.issue_session()
    token_b = server.issue_session()

    with server._mark_remote_call(token_a):
        server.invalidate_current_session()

    assert server.is_valid_session(token_a) is False
    assert server.is_valid_session(token_b) is True  # untouched


# -- ExposeApiServer session handling (no real network I/O) --------------------

def test_server_session_lifecycle_without_starting_the_socket():
    server = expose_api.ExposeApiServer(api=object())
    assert server.is_running() is False
    assert server.is_valid_session("anything") is False

    token = server.issue_session()
    assert server.is_valid_session(token) is True
    assert server.is_valid_session("wrong-token") is False
    assert server.is_valid_session(None) is False

    server.invalidate_all_sessions()
    assert server.is_valid_session(token) is False


def test_server_start_and_stop_real_socket():
    """The one test in this file that actually opens a real socket --
    confirms the server starts, is reachable, refuses a request with
    no session, and stops cleanly (freeing the port)."""
    import urllib.request
    import json as _json

    class _FakeApi:
        def get_auth_state(self):
            return {"needsSetup": False, "authenticated": False}

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)  # port 0 -- let the OS pick a free one
    # ThreadingHTTPServer with port 0 binds to an OS-assigned free port;
    # recover the actual port it landed on for the request below.
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/get_auth_state",
            data=b'{"args": []}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            body = _json.loads(resp.read())
        assert body == {"needsSetup": False, "authenticated": False}

        # A method that isn't login/get_auth_state must be refused
        # without a valid session.
        req2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/get_initial_state",
            data=b'{"args": []}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req2, timeout=3)
            assert False, "expected a 401"
        except urllib.error.HTTPError as e:
            assert e.code == 401
    finally:
        server.stop()
    assert server.is_running() is False


def test_server_binds_all_interfaces_not_just_loopback():
    """The whole point of the Network API -- see expose_api.py's
    module docstring's 'Scope' section. Binding to 0.0.0.0 (rather
    than 127.0.0.1) is what makes it reachable from another device on
    the LAN, not just this machine; this confirms the actual bind
    address rather than just "a client on localhost can reach it",
    which 127.0.0.1 would satisfy too."""
    class _FakeApi:
        def get_auth_state(self):
            return {}

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    try:
        assert ok is True, error
        assert server._httpd.server_address[0] == "0.0.0.0"
    finally:
        server.stop()


def test_server_blocks_expose_api_account_and_record_methods_over_http():
    """Expose API's own settings methods are refused unconditionally;
    Account's and Record's methods are each refused only while that
    section's own visibility setting is private (the default for both)
    -- see do_POST's handling of _EXPOSE_API_METHOD_NAMES /
    _is_account_method / _is_record_method."""
    import urllib.request
    import urllib.error

    class _FakeApi:
        def get_auth_state(self):
            return {}

        def login(self, username, password):
            return {"ok": True}

        def get_expose_api_state(self):
            return {"should": "never reach here"}

        def get_current_username(self):
            return {"username": "should never reach here"}

        def begin_record(self):
            return {"ok": True}

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]

        def post(path, cookie=None):
            headers = {"Content-Type": "application/json"}
            if cookie:
                headers["Cookie"] = f"memory_asst_session={cookie}"
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=b'{"args": []}',
                headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=3) as resp:
                    return resp.status
            except urllib.error.HTTPError as e:
                return e.code

        token = server.issue_session()

        # Expose API's own settings: always refused, session or not.
        assert post("/api/get_expose_api_state", cookie=token) == 403

        # Account: refused by default (Account defaults private).
        assert post("/api/get_current_username", cookie=token) == 403

        # Record: also refused by default (Record defaults private too
        # now, though it's toggleable -- unlike Expose API above).
        assert post("/api/begin_record", cookie=token) == 403

        # Once Account/Record are explicitly made visible, the same
        # methods go through -- Expose API never does, at any setting.
        expose_api.save_settings(True, port, {"account": False, "record": False})
        assert post("/api/get_current_username", cookie=token) == 200
        assert post("/api/begin_record", cookie=token) == 200
        assert post("/api/get_expose_api_state", cookie=token) == 403
    finally:
        server.stop()


def test_server_blocks_screen_recording_and_settings_methods_over_http_by_default():
    """Both sections default private -- their own Api methods must be
    refused over HTTP out of the box, exactly the same "checkbox has
    real server-side teeth" guarantee Account/Record already have,
    not just the checkbox rendering in the UI and the video/media
    stream being gated (see the screen-recording-video media test
    just above -- that alone left every OTHER screen-recording method,
    and the entirety of Settings, with zero enforcement)."""
    import urllib.request
    import urllib.error

    class _FakeApi:
        def get_auth_state(self):
            return {}

        def export_screen_recordings(self, paths=None):
            return {"ok": True, "should": "never reach here"}

        def save_background_settings(self, enabled=True):
            return {"ok": True, "should": "never reach here"}

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]

        def post(path, cookie=None):
            headers = {"Content-Type": "application/json"}
            if cookie:
                headers["Cookie"] = f"memory_asst_session={cookie}"
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}", data=b'{"args": []}',
                headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=3) as resp:
                    return resp.status
            except urllib.error.HTTPError as e:
                return e.code

        token = server.issue_session()

        assert post("/api/export_screen_recordings", cookie=token) == 403
        assert post("/api/save_background_settings", cookie=token) == 403

        # Once explicitly made visible, the same methods go through.
        expose_api.save_settings(True, port, {"screen-recording": False, "settings": False})
        assert post("/api/export_screen_recordings", cookie=token) == 200
        assert post("/api/save_background_settings", cookie=token) == 200
    finally:
        server.stop()


def test_server_media_endpoint_requires_session_and_resolves_via_get_media_file():
    import urllib.request
    import urllib.error

    class _FakeApi:
        def get_auth_state(self):
            return {}

        def get_media_file(self, name):
            if name == "edit-video":
                return video_path
            return None

    tmpdir = Path(tempfile.mkdtemp())
    video_path = tmpdir / "recording.mp4"
    video_path.write_bytes(b"fake mp4 bytes")

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]

        # No session cookie -> refused.
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/media/edit-video", timeout=3)
            assert False, "expected a 401"
        except urllib.error.HTTPError as e:
            assert e.code == 401

        token = server.issue_session()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/media/edit-video")
        req.add_header("Cookie", f"memory_asst_session={token}")
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.status == 200
            assert resp.read() == b"fake mp4 bytes"

        # Unknown name -> 404, not a crash.
        req2 = urllib.request.Request(f"http://127.0.0.1:{port}/media/unknown-thing")
        req2.add_header("Cookie", f"memory_asst_session={token}")
        try:
            urllib.request.urlopen(req2, timeout=3)
            assert False, "expected a 404"
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        server.stop()


def test_server_media_endpoint_blocks_screen_recording_video_when_section_private():
    """screen-recording-video is gated the same way edit-video/
    describe-video already are -- and Screen Recording defaults
    private (see _DEFAULT_PRIVATE_SECTIONS), so a fresh install must
    refuse it out of the box, not just once someone remembers to
    lock it down."""
    import urllib.request
    import urllib.error

    class _FakeApi:
        def get_auth_state(self):
            return {}

        def get_media_file(self, name):
            if name == "screen-recording-video":
                return video_path
            return None

    tmpdir = Path(tempfile.mkdtemp())
    video_path = tmpdir / "demo.mp4"
    video_path.write_bytes(b"fake mp4 bytes")

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]
        token = server.issue_session()

        # Default settings: screen-recording is private -> 403.
        req = urllib.request.Request(f"http://127.0.0.1:{port}/media/screen-recording-video")
        req.add_header("Cookie", f"memory_asst_session={token}")
        try:
            urllib.request.urlopen(req, timeout=3)
            assert False, "expected a 403"
        except urllib.error.HTTPError as e:
            assert e.code == 403

        # Made visible -> now resolves.
        expose_api.save_settings(True, port, {"screen-recording": False})
        req2 = urllib.request.Request(f"http://127.0.0.1:{port}/media/screen-recording-video")
        req2.add_header("Cookie", f"memory_asst_session={token}")
        with urllib.request.urlopen(req2, timeout=3) as resp:
            assert resp.status == 200
            assert resp.read() == b"fake mp4 bytes"
    finally:
        server.stop()


def test_remote_session_is_isolated_from_desktop_auth_state():
    """The core bug this whole session mechanism exists to prevent: a
    remote client's own login/logout must never be conflated with --
    or silently inherit -- the desktop window's separate, shared
    "authenticated" flag. Mirrors webui_app.Api's actual
    get_auth_state/login/logout logic just closely enough to exercise
    is_remote_call/is_remote_call_authenticated/
    invalidate_current_session for real, without constructing the
    full (heavyweight) Api class."""
    import http.cookiejar
    import json
    import urllib.request

    class _FakeApi:
        def __init__(self):
            # Stands in for the desktop window's own, already-logged-in
            # state -- must stay untouched by anything a remote client
            # does below.
            self.desktop_authenticated = True

        def get_auth_state(self):
            if server.is_remote_call():
                return {"authenticated": server.is_remote_call_authenticated()}
            return {"authenticated": self.desktop_authenticated}

        def login(self, username, password):
            if username == "u" and password == "p":
                return {"ok": True}
            return {"ok": False, "error": "bad credentials"}

        def logout(self):
            if server.is_remote_call():
                server.invalidate_current_session()
                return {"ok": True}
            self.desktop_authenticated = False
            return {"ok": True}

    api = _FakeApi()
    server = expose_api.ExposeApiServer(api=api)
    ok, error = server.start(0)
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        def post(opener_or_urllib, path, payload):
            req = urllib.request.Request(
                f"{base}{path}", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            with opener_or_urllib.open(req, timeout=3) if hasattr(opener_or_urllib, "open") \
                    else urllib.request.urlopen(req, timeout=3) as resp:
                return json.loads(resp.read())

        # A fresh remote client, before ever logging in, must NOT be
        # told it's authenticated just because the desktop happens to
        # be -- this is the exact bug being guarded against.
        body = post(urllib.request, "/api/get_auth_state", {"args": []})
        assert body == {"authenticated": False}

        # Log in with a cookie jar so the session cookie persists
        # across requests, the way a real browser would.
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        body = post(opener, "/api/login", {"args": ["u", "p"]})
        assert body == {"ok": True}
        assert len(jar) == 1  # a real session cookie was actually issued

        # Using that same cookie, this session now reports authenticated.
        body = post(opener, "/api/get_auth_state", {"args": []})
        assert body == {"authenticated": True}

        # Logging out over this same connection must not touch the
        # desktop's own, separately-tracked authenticated flag.
        body = post(opener, "/api/logout", {"args": []})
        assert body == {"ok": True}
        assert api.desktop_authenticated is True  # untouched

        # And the same (now-invalidated) cookie no longer authenticates.
        body = post(opener, "/api/get_auth_state", {"args": []})
        assert body == {"authenticated": False}
    finally:
        server.stop()


# -- session expiry: fixed duration from login ----------------------------------
# Confirmed request: remote sessions must not stay authenticated permanently --
# a fixed duration from login, not an inactivity timeout. These lock in that
# behavior directly, including a real (not mocked) time-based expiry check.

def test_issue_session_stores_a_future_expiry_not_just_true():
    server = expose_api.ExposeApiServer(api=object())
    token = server.issue_session()
    stored = server._sessions[token]
    assert stored is not True  # the old shape -- must be a real timestamp now
    assert isinstance(stored, float)


def test_session_is_valid_immediately_after_issuing():
    server = expose_api.ExposeApiServer(api=object())
    token = server.issue_session()
    assert server.is_valid_session(token) is True


def test_session_expires_after_its_real_duration_passes(monkeypatch):
    """A genuine time-based check -- monkeypatches time.monotonic
    itself (not the session's own internal state) so this exercises
    the real comparison logic in is_valid_session, not a shortcut."""
    server = expose_api.ExposeApiServer(api=object())
    fake_now = [1000.0]
    monkeypatch.setattr(expose_api.time, "monotonic", lambda: fake_now[0])

    token = server.issue_session()
    assert server.is_valid_session(token) is True

    # Advance past the fixed duration.
    fake_now[0] += expose_api.ExposeApiServer.SESSION_DURATION_SECONDS + 1
    assert server.is_valid_session(token) is False


def test_session_still_valid_just_before_expiry(monkeypatch):
    server = expose_api.ExposeApiServer(api=object())
    fake_now = [1000.0]
    monkeypatch.setattr(expose_api.time, "monotonic", lambda: fake_now[0])

    token = server.issue_session()
    fake_now[0] += expose_api.ExposeApiServer.SESSION_DURATION_SECONDS - 1
    assert server.is_valid_session(token) is True


def test_expired_session_is_removed_from_the_dict_on_check(monkeypatch):
    """Lazy cleanup -- see is_valid_session's own docstring: an
    expired token is removed the moment something checks it, not left
    to accumulate forever."""
    server = expose_api.ExposeApiServer(api=object())
    fake_now = [1000.0]
    monkeypatch.setattr(expose_api.time, "monotonic", lambda: fake_now[0])

    token = server.issue_session()
    assert token in server._sessions
    fake_now[0] += expose_api.ExposeApiServer.SESSION_DURATION_SECONDS + 1
    server.is_valid_session(token)
    assert token not in server._sessions


def test_expiry_is_fixed_from_login_not_extended_by_activity(monkeypatch):
    """The core distinction from an inactivity timeout: repeatedly
    checking a session (simulating ongoing activity) must NOT push its
    expiry further out -- it still expires at the same fixed point
    relative to when it was originally issued."""
    server = expose_api.ExposeApiServer(api=object())
    fake_now = [1000.0]
    monkeypatch.setattr(expose_api.time, "monotonic", lambda: fake_now[0])

    token = server.issue_session()
    # "Activity" -- check validity several times as time passes, well
    # within the duration, the way real requests would.
    for _ in range(5):
        fake_now[0] += 60
        assert server.is_valid_session(token) is True

    # Now jump straight to just past the ORIGINAL fixed expiry --
    # still expired, despite all that "activity" above.
    fake_now[0] = 1000.0 + expose_api.ExposeApiServer.SESSION_DURATION_SECONDS + 1
    assert server.is_valid_session(token) is False


def test_multiple_sessions_expire_independently(monkeypatch):
    server = expose_api.ExposeApiServer(api=object())
    fake_now = [1000.0]
    monkeypatch.setattr(expose_api.time, "monotonic", lambda: fake_now[0])

    token_a = server.issue_session()
    fake_now[0] += expose_api.ExposeApiServer.SESSION_DURATION_SECONDS / 2
    token_b = server.issue_session()  # issued later -- later expiry

    fake_now[0] = 1000.0 + expose_api.ExposeApiServer.SESSION_DURATION_SECONDS + 1
    assert server.is_valid_session(token_a) is False  # expired
    assert server.is_valid_session(token_b) is True   # not yet


def test_real_http_request_rejected_once_session_has_genuinely_expired(monkeypatch):
    """The full real path: a real socket, a real login issuing a real
    cookie via a real HTTP response, a real authenticated request
    succeeding with that cookie, then -- once real (monkeypatched)
    time has advanced past the fixed session duration -- that exact
    same cookie being genuinely rejected with a real 401 over the real
    HTTP layer, not just at the ExposeApiServer object level."""
    import urllib.request
    import urllib.error
    import http.cookiejar
    import json as _json

    class _FakeApi:
        def get_auth_state(self):
            return {"needsSetup": False, "authenticated": False}

        def login(self, username, password):
            return {"ok": True}

        def get_initial_state(self):
            return {"ok": True, "data": "secret"}

    fake_now = [1000.0]
    monkeypatch.setattr(expose_api.time, "monotonic", lambda: fake_now[0])

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    try:
        assert ok is True, error
        port = server._httpd.server_address[1]

        cookie_jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))

        # Real login -- issues a real cookie via a real HTTP response.
        login_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/login",
            data=_json.dumps({"args": ["user", "pass"]}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(login_req, timeout=3) as resp:
            assert resp.status == 200
        assert len(cookie_jar) == 1

        # Authenticated request succeeds with the real cookie the
        # browser's own cookie jar is now carrying.
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/get_initial_state",
            data=b'{"args": []}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=3) as resp:
            body = _json.loads(resp.read())
        assert body == {"ok": True, "data": "secret"}

        # Advance real (monkeypatched) time past the fixed session
        # duration -- the exact same cookie, same browser session, no
        # explicit logout.
        fake_now[0] += expose_api.ExposeApiServer.SESSION_DURATION_SECONDS + 1

        req2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/get_initial_state",
            data=b'{"args": []}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            opener.open(req2, timeout=3)
            assert False, "expected a 401 once the session had expired"
        except urllib.error.HTTPError as e:
            assert e.code == 401
    finally:
        server.stop()


# -- security hardening: CSRF (Origin/SameSite), body-size cap, --------------
# security headers, generic error bodies. These exercise the real socket
# server end to end, the same way the session-lifecycle tests above do.
# See expose_api.py's do_POST / _origin_allowed / end_headers / _send_json.

def _hardening_server():
    """A tiny real-socket server whose fake Api exposes exactly the
    methods these tests need: an always-open login, an authenticated
    echo method, and one method that raises (to prove 500s don't leak
    the exception text)."""
    import urllib.request  # noqa: F401 -- imported by callers

    class _FakeApi:
        def get_auth_state(self):
            return {"authenticated": False}

        def login(self, username, password):
            return {"ok": True}

        def echo(self, value="ok"):
            return {"value": value}

        def boom(self):
            raise RuntimeError("super secret internal detail /home/someone/x")

    server = expose_api.ExposeApiServer(api=_FakeApi())
    ok, error = server.start(0)
    assert ok is True, error
    return server, server._httpd.server_address[1]


def test_security_headers_present_on_every_response():
    import urllib.request

    server, port = _hardening_server()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/get_auth_state",
            data=b'{"args": []}', headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("X-Frame-Options") == "DENY"
            assert resp.headers.get("Referrer-Policy") == "no-referrer"
            assert resp.headers.get("Cache-Control") == "no-store"
    finally:
        server.stop()


def test_session_cookie_is_samesite_strict_and_httponly():
    import urllib.request

    server, port = _hardening_server()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/login",
            data=b'{"args": ["u", "p"]}',
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=3) as resp:
            set_cookie = resp.headers.get("Set-Cookie", "")
        assert "memory_asst_session=" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=Strict" in set_cookie
    finally:
        server.stop()


def test_cross_origin_post_is_refused():
    """A browser attaches an Origin header to cross-site POSTs; a
    mismatch against the request Host must be refused (CSRF guard)."""
    import urllib.request
    import urllib.error

    server, port = _hardening_server()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/get_auth_state",
            data=b'{"args": []}',
            headers={"Content-Type": "application/json", "Origin": "http://evil.example.com"},
            method="POST")
        try:
            urllib.request.urlopen(req, timeout=3)
            assert False, "expected a 403 for a mismatched Origin"
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        server.stop()


def test_same_origin_post_is_allowed():
    """The app's own pages send Origin == Host; that must pass."""
    import urllib.request

    server, port = _hardening_server()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/get_auth_state",
            data=b'{"args": []}',
            headers={"Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{port}"},
            method="POST")
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.status == 200
    finally:
        server.stop()


def test_oversized_body_is_refused_before_reading():
    """A declared Content-Length above the cap is rejected with 413,
    without the server trying to read the (absurd) body into memory."""
    import http.client

    server, port = _hardening_server()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        # Declare a huge body but don't actually send it -- the server
        # must reject on the declared length alone, before reading.
        conn.putrequest("POST", "/api/echo")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(expose_api._MAX_REQUEST_BODY_BYTES + 1))
        conn.endheaders()
        # Send nothing further; the server should already be responding 413.
        resp = conn.getresponse()
        assert resp.status == 413
        conn.close()
    finally:
        server.stop()


def test_internal_error_does_not_leak_exception_text():
    import urllib.request
    import urllib.error
    import json as _json

    server, port = _hardening_server()
    try:
        token = server.issue_session()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/boom",
            data=b'{"args": []}',
            headers={"Content-Type": "application/json",
                     "Cookie": f"memory_asst_session={token}"},
            method="POST")
        try:
            urllib.request.urlopen(req, timeout=3)
            assert False, "expected a 500"
        except urllib.error.HTTPError as e:
            assert e.code == 500
            body = _json.loads(e.read())
        # Generic message only -- the raw exception text (and the file
        # path it embeds) must never reach the remote client.
        assert body == {"error": "Internal server error."}
        assert "secret" not in _json.dumps(body)
    finally:
        server.stop()


def test_non_object_json_body_is_rejected():
    import urllib.request
    import urllib.error

    server, port = _hardening_server()
    try:
        # A valid JSON document that isn't an object -- args/kwargs
        # can't be pulled from it, so it's a malformed request.
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/get_auth_state",
            data=b'[1, 2, 3]',
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=3)
            assert False, "expected a 400"
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        server.stop()


def test_html_responses_carry_a_content_security_policy():
    import urllib.request

    server, port = _hardening_server()
    try:
        # "/" -> index.html (a real file in webui/); confirms the CSP
        # header is attached to the served document.
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as resp:
            csp = resp.headers.get("Content-Security-Policy", "")
            ctype = resp.headers.get("Content-Type", "")
        assert ctype.startswith("text/html")
        assert "default-src 'self'" in csp
        assert "object-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "script-src 'self'" in csp
    finally:
        server.stop()


def test_static_assets_get_correct_content_types():
    import urllib.request

    server, port = _hardening_server()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/app.js", timeout=3) as resp:
            assert resp.headers.get("Content-Type") == "application/javascript"
            # A JS sub-resource is not a document -- no CSP needed on it.
            assert resp.headers.get("Content-Security-Policy") is None
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/style.css", timeout=3) as resp:
            assert resp.headers.get("Content-Type") == "text/css"
    finally:
        server.stop()


# -- live push (Server-Sent Events) -------------------------------------------
# See expose_api.py's /events endpoint and broadcast(). These cover the
# access boundary (session required, deny-by-default allowlist, per-section
# visibility gating) and real end-to-end delivery over a socket.

def test_broadcast_is_a_noop_while_the_server_is_not_running():
    server = expose_api.ExposeApiServer(api=object())
    # No exception, and nothing queued anywhere -- there are no clients.
    server.broadcast("renderRecordState", [{"a": 1}])
    assert server.sse_client_count() == 0


def test_broadcast_only_queues_allowlisted_push_names():
    import queue as _queue
    server = expose_api.ExposeApiServer(api=object())
    server._httpd = object()  # pretend running, without a real socket
    q = _queue.Queue(maxsize=10)
    assert server._register_sse(q) is True
    try:
        # Not in _BROADCAST_ALLOWED -- must never leave the machine.
        server.broadcast("renderAuthState", [{"authenticated": True}])
        server.broadcast("renderExposeApiState", [{"port": 8765}])
        server.broadcast("renderHotkeyCustomizeState", [{}])
        server.broadcast("totallyMadeUp", [1])
        assert q.empty()
        # An allowlisted, non-section-scoped push does go out.
        server.broadcast("showFloatingToast", ["hello", "success"])
        payload = _json_loads(q.get_nowait())
        assert payload == {"fn": "showFloatingToast", "args": ["hello", "success"]}
    finally:
        server._httpd = None
        server._unregister_sse(q)


def _json_loads(s):
    import json as _json
    return _json.loads(s)


def test_broadcast_respects_per_section_visibility():
    """A push belonging to a section marked private must not be sent --
    the same boundary the /api/* path enforces, applied to pushes."""
    import queue as _queue
    server = expose_api.ExposeApiServer(api=object())
    server._httpd = object()
    q = _queue.Queue(maxsize=10)
    server._register_sse(q)
    try:
        # Record defaults to PRIVATE -- its pushes must be withheld.
        expose_api.save_settings(True, 8765, {"record": True, "manage": False})
        server.broadcast("renderRecordState", [{"recording": True}])
        assert q.empty()
        # Manage is visible here -- its pushes go out.
        server.broadcast("renderManageState", [{"tasks": []}])
        assert _json_loads(q.get_nowait())["fn"] == "renderManageState"
        # Flip Record to visible and it starts flowing.
        expose_api.save_settings(True, 8765, {"record": False, "manage": False})
        server.broadcast("renderRecordState", [{"recording": True}])
        assert _json_loads(q.get_nowait())["fn"] == "renderRecordState"
    finally:
        server._httpd = None
        server._unregister_sse(q)


def test_sse_client_registration_is_capped():
    import queue as _queue
    server = expose_api.ExposeApiServer(api=object())
    queues = [_queue.Queue(maxsize=5) for _ in range(expose_api._MAX_SSE_CLIENTS)]
    for q in queues:
        assert server._register_sse(q) is True
    assert server.sse_client_count() == expose_api._MAX_SSE_CLIENTS
    # One past the cap is refused (the handler answers 503 on this).
    assert server._register_sse(_queue.Queue()) is False
    server._unregister_sse(queues[0])
    # Freeing one makes room again.
    assert server._register_sse(_queue.Queue()) is True


def test_broadcast_drops_for_a_full_slow_client_without_raising():
    import queue as _queue
    server = expose_api.ExposeApiServer(api=object())
    server._httpd = object()
    q = _queue.Queue(maxsize=1)
    server._register_sse(q)
    try:
        server.broadcast("showFloatingToast", ["first", "success"])
        # Queue is now full; further pushes must be dropped, not raise.
        server.broadcast("showFloatingToast", ["second", "success"])
        server.broadcast("showFloatingToast", ["third", "success"])
        assert _json_loads(q.get_nowait())["args"][0] == "first"
        assert q.empty()
    finally:
        server._httpd = None
        server._unregister_sse(q)


def test_events_endpoint_requires_a_session():
    import urllib.request
    import urllib.error

    server, port = _hardening_server()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/events")
        try:
            urllib.request.urlopen(req, timeout=3)
            assert False, "expected a 401 without a session"
        except urllib.error.HTTPError as e:
            assert e.code == 401
    finally:
        server.stop()


def test_events_endpoint_streams_a_broadcast_end_to_end():
    """A real socket test: connect with a valid session, broadcast, and
    confirm the frame arrives on the stream."""
    import http.client
    import threading as _threading

    server, port = _hardening_server()
    try:
        token = server.issue_session()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest("GET", "/events")
        conn.putheader("Cookie", f"memory_asst_session={token}")
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 200
        assert resp.getheader("Content-Type").startswith("text/event-stream")

        # The handler registers its queue before writing the preamble, so
        # once we've read that, a broadcast is guaranteed to reach us.
        assert resp.readline().startswith(b": connected")

        def _later():
            server.broadcast("showFloatingToast", ["streamed!", "success"])
        _threading.Timer(0.2, _later).start()

        # Read until the data frame (skipping any keepalive comments).
        payload = None
        for _ in range(10):
            line = resp.readline()
            if line.startswith(b"data: "):
                payload = _json_loads(line[len(b"data: "):].decode())
                break
        assert payload == {"fn": "showFloatingToast", "args": ["streamed!", "success"]}
        conn.close()
    finally:
        server.stop()
