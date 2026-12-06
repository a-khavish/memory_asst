"""Tests for session_lock.py -- see that module's own docstring for the
full "why" and its honest verification-limits note. No real OS lock
state exists in this sandbox (no logind session, no D-Bus session bus,
and of course no real Windows desktop at all), so every test here
mocks the underlying OS call itself and checks is_session_locked's own
logic: which technique gets tried, in what order, how a result is
parsed, and -- critically -- that failure/unavailability always
degrades to None (fail-open) rather than ever raising or guessing."""

import subprocess
import sys
import types

import pytest

from memory_asst import session_lock


# -- is_available ------------------------------------------------------------

def test_is_available_true_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert session_lock.is_available() is True


def test_is_available_true_on_linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert session_lock.is_available() is True


def test_is_available_false_on_unsupported_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert session_lock.is_available() is False


# -- is_session_locked: platform dispatch -------------------------------------

def test_is_session_locked_dispatches_to_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(session_lock, "_is_locked_windows", lambda: True)
    assert session_lock.is_session_locked() is True


def test_is_session_locked_dispatches_to_linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(session_lock, "_is_locked_linux", lambda: False)
    assert session_lock.is_session_locked() is False


def test_is_session_locked_none_on_unsupported_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert session_lock.is_session_locked() is None


# -- Windows: OpenInputDesktop() via ctypes -----------------------------------
# Real ctypes.windll doesn't exist on this (Linux) sandbox at all --
# _is_locked_windows imports ctypes locally on every call, so a fake
# module installed into sys.modules["ctypes"] is picked up exactly the
# same way the real one would be on an actual Windows machine.

class _FakeUser32:
    def __init__(self, open_input_desktop_result):
        self._result = open_input_desktop_result
        self.closed = []

    def OpenInputDesktop(self, flags, inherit, access):
        return self._result

    def CloseDesktop(self, handle):
        self.closed.append(handle)
        return True


def _install_fake_ctypes(monkeypatch, open_input_desktop_result):
    fake_user32 = _FakeUser32(open_input_desktop_result)
    fake_windll = types.SimpleNamespace(user32=fake_user32)
    fake_ctypes = types.SimpleNamespace(windll=fake_windll)
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)
    return fake_user32


def test_windows_locked_when_open_input_desktop_fails(monkeypatch):
    """A NULL/0 handle back from OpenInputDesktop is the real signal a
    locked (or otherwise secure-desktop) session gives -- see this
    module's own docstring for why."""
    _install_fake_ctypes(monkeypatch, open_input_desktop_result=0)
    assert session_lock._is_locked_windows() is True


def test_windows_not_locked_when_open_input_desktop_succeeds(monkeypatch):
    fake_user32 = _install_fake_ctypes(monkeypatch, open_input_desktop_result=12345)
    assert session_lock._is_locked_windows() is False
    # The opened desktop handle is always closed again -- never leaked.
    assert fake_user32.closed == [12345]


def test_windows_returns_none_when_user32_unavailable(monkeypatch):
    """No windll attribute at all (exactly this Linux sandbox's own
    real ctypes module) -- must fail soft to None, never raise."""
    monkeypatch.delitem(sys.modules, "ctypes", raising=False)
    assert session_lock._is_locked_windows() is None


def test_windows_returns_none_on_unexpected_error(monkeypatch):
    class _BoomUser32:
        def OpenInputDesktop(self, *a):
            raise OSError("boom")

    fake_windll = types.SimpleNamespace(user32=_BoomUser32())
    fake_ctypes = types.SimpleNamespace(windll=fake_windll)
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)
    assert session_lock._is_locked_windows() is None


# -- Linux: logind LockedHint, falling back to ScreenSaver D-Bus -------------

def _fake_run(returncode=0, stdout=""):
    def _run(*args, **kwargs):
        return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr="")
    return _run


def test_linux_logind_reports_locked(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(0, "LockedHint=yes\n"))
    assert session_lock._is_locked_linux_logind() is True


def test_linux_logind_reports_unlocked(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(0, "LockedHint=no\n"))
    assert session_lock._is_locked_linux_logind() is False


def test_linux_logind_returns_none_on_nonzero_exit(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(1, ""))
    assert session_lock._is_locked_linux_logind() is None


def test_linux_logind_returns_none_when_binary_missing(monkeypatch):
    def _raise(*a, **kw):
        raise FileNotFoundError("no such file: loginctl")
    monkeypatch.setattr(subprocess, "run", _raise)
    assert session_lock._is_locked_linux_logind() is None


def test_linux_logind_returns_none_on_unparseable_output(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(0, "SomethingElse=1\n"))
    assert session_lock._is_locked_linux_logind() is None


def test_linux_screensaver_dbus_reports_locked(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(0, "b true\n"))
    assert session_lock._is_locked_linux_screensaver_dbus() is True


def test_linux_screensaver_dbus_reports_unlocked(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(0, "b false\n"))
    assert session_lock._is_locked_linux_screensaver_dbus() is False


def test_linux_screensaver_dbus_returns_none_when_binary_missing(monkeypatch):
    def _raise(*a, **kw):
        raise FileNotFoundError("no such file: busctl")
    monkeypatch.setattr(subprocess, "run", _raise)
    assert session_lock._is_locked_linux_screensaver_dbus() is None


def test_linux_falls_back_to_screensaver_when_logind_unavailable(monkeypatch):
    """The real integration point: _is_locked_linux tries logind
    first, and only falls through to the D-Bus ScreenSaver check when
    logind itself couldn't answer -- confirmed here by making logind
    fail and the D-Bus check succeed, and checking the D-Bus result is
    what's actually returned."""
    monkeypatch.setattr(session_lock, "_is_locked_linux_logind", lambda: None)
    monkeypatch.setattr(session_lock, "_is_locked_linux_screensaver_dbus", lambda: True)
    assert session_lock._is_locked_linux() is True


def test_linux_never_falls_back_when_logind_already_answered(monkeypatch):
    """logind saying False (genuinely not locked) must be trusted
    outright -- the D-Bus fallback must never even be consulted, let
    alone override a real answer."""
    dbus_calls = []
    monkeypatch.setattr(session_lock, "_is_locked_linux_logind", lambda: False)
    monkeypatch.setattr(
        session_lock, "_is_locked_linux_screensaver_dbus",
        lambda: dbus_calls.append(True) or True)
    assert session_lock._is_locked_linux() is False
    assert dbus_calls == []


def test_linux_returns_none_when_neither_technique_can_answer(monkeypatch):
    """The fail-open case this module's own docstring is built around:
    genuinely no way to tell on this environment (exactly this
    project's own dev sandbox -- no systemd/dbus at all) -- None, never
    a guess either way."""
    monkeypatch.setattr(session_lock, "_is_locked_linux_logind", lambda: None)
    monkeypatch.setattr(session_lock, "_is_locked_linux_screensaver_dbus", lambda: None)
    assert session_lock._is_locked_linux() is None


def test_linux_real_subprocess_calls_dont_raise_in_this_sandbox():
    """Not mocked at all -- runs the real subprocess calls against
    this actual sandbox (no systemd/dbus session here), confirming the
    whole real code path -- missing binaries and all -- degrades to
    None cleanly rather than raising, exactly as a genuinely minimal/
    headless Linux install would for a real user."""
    assert session_lock._is_locked_linux() is None
    assert session_lock.is_session_locked() is None
