"""
Tests for display_server.py -- deciding whether this session can
support global input capture at all.

The detection itself is pure environment inspection, so every case is
exercised against a real dict rather than mocked: the env parameter
exists precisely so these can be genuine inputs.

The case that matters most, and the one that motivated the module, is
XWayland: on a Wayland session DISPLAY is also set, so an X11 client
connects successfully and then silently receives no global events.
Anything that treats DISPLAY as proof of X11 gets that exactly wrong,
which is why it has its own test below.
"""

import sys

import pytest

from memory_asst import display_server


pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="display server detection only applies on Linux",
)


# -- session_type ------------------------------------------------------------

def test_detects_a_declared_wayland_session():
    assert display_server.session_type({"XDG_SESSION_TYPE": "wayland"}) \
        == display_server.WAYLAND


def test_detects_a_declared_x11_session():
    assert display_server.session_type({"XDG_SESSION_TYPE": "x11"}) \
        == display_server.X11


def test_display_being_set_does_not_make_a_wayland_session_x11():
    """THE case this module exists for. XWayland sets DISPLAY on a
    Wayland session, so a client connects, waits, and receives nothing
    -- while every naive check reports a healthy X11 session."""
    env = {"XDG_SESSION_TYPE": "wayland",
           "WAYLAND_DISPLAY": "wayland-0",
           "DISPLAY": ":0"}
    assert display_server.session_type(env) == display_server.WAYLAND
    assert display_server.is_wayland(env) is True
    assert display_server.input_capture_supported(env) is False


def test_wayland_display_alone_is_enough_without_a_declaration():
    """A session with no XDG_SESSION_TYPE at all -- a bare login, a
    multiplexer, a service -- still has the socket to go on."""
    assert display_server.session_type({"WAYLAND_DISPLAY": "wayland-0",
                                        "DISPLAY": ":0"}) \
        == display_server.WAYLAND


def test_an_explicit_x11_declaration_wins_over_a_stale_wayland_display():
    """A leftover WAYLAND_DISPLAY in an inherited environment must not
    override the session manager's own statement about what it
    started."""
    assert display_server.session_type({"XDG_SESSION_TYPE": "x11",
                                        "WAYLAND_DISPLAY": "wayland-0",
                                        "DISPLAY": ":0"}) \
        == display_server.X11


def test_display_alone_is_x11():
    assert display_server.session_type({"DISPLAY": ":0"}) == display_server.X11


def test_no_display_information_at_all_is_unknown():
    assert display_server.session_type({}) == display_server.UNKNOWN


def test_case_and_whitespace_in_the_declaration_are_tolerated():
    assert display_server.session_type({"XDG_SESSION_TYPE": "  Wayland  "}) \
        == display_server.WAYLAND


def test_an_empty_declaration_falls_through_to_the_sockets():
    assert display_server.session_type({"XDG_SESSION_TYPE": "",
                                        "WAYLAND_DISPLAY": "wayland-0"}) \
        == display_server.WAYLAND


# -- what callers actually ask -----------------------------------------------

def test_capture_is_supported_on_x11():
    assert display_server.input_capture_supported({"XDG_SESSION_TYPE": "x11"}) is True


def test_capture_is_not_supported_on_wayland():
    assert display_server.input_capture_supported(
        {"XDG_SESSION_TYPE": "wayland"}) is False


def test_unknown_counts_as_supported():
    """Headless CI, a container, an unusual session manager. Refusing
    to work on a guess would be worse than attempting it and failing
    honestly -- and this project's own test suite runs in exactly such
    an environment."""
    assert display_server.input_capture_supported({}) is True


def test_reads_the_real_environment_when_given_nothing(monkeypatch):
    """The production call passes no argument; this confirms it
    genuinely consults os.environ rather than only working when handed
    a dict by a test."""
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert display_server.is_wayland() is True

    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert display_server.is_wayland() is False


# -- the messages ------------------------------------------------------------

def test_startup_warning_is_silent_on_x11(monkeypatch):
    """The normal case must add no noise whatsoever."""
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert display_server.startup_warning() is None


def test_startup_warning_explains_itself_on_wayland(monkeypatch):
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    warning = display_server.startup_warning()
    assert warning
    lowered = warning.lower()
    # Must name the cause, state the consequence, and give a way out --
    # a warning missing any of the three leaves someone stuck.
    assert "wayland" in lowered
    assert "x11" in lowered
    assert "recording" in lowered


def test_the_record_message_does_not_blame_the_person():
    """The message this replaces asked "did you interact with anything
    while recording?", which blames someone for a thing that could not
    have worked however hard they tried. If that phrasing ever comes
    back for this case, this fails."""
    message = display_server.wayland_message("record")
    assert "did you interact" not in message.lower()
    assert "wayland" in message.lower()
    assert message.startswith("Nothing could be recorded")


def test_both_message_contexts_carry_the_same_explanation_and_fix():
    """The wording is centralised so the CLI, the Record screen and the
    startup warning cannot drift into describing this differently."""
    for context in ("record", "general"):
        message = display_server.wayland_message(context)
        assert "deliberate security feature" in message
        assert "X11 session" in message


def test_not_applicable_off_linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert display_server.session_type({"WAYLAND_DISPLAY": "wayland-0"}) \
        == display_server.NOT_APPLICABLE
    assert display_server.is_wayland({"WAYLAND_DISPLAY": "wayland-0"}) is False
    assert display_server.input_capture_supported({}) is True
