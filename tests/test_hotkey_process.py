"""Tests for hotkey_process.py's own diagnostic logging -- see that
module's own log_lifecycle_event docstring for the full "why a shared,
file-based log across both the parent process and this separate child
process" reasoning. These specifically confirm the log actually
reflects whether the low-level keyboard hook itself installed
successfully, not just whether the child process is alive -- a real,
reported gap: a hotkey_debug.log showing a clean start with no restart
logged was previously indistinguishable from "the hook silently never
worked at all", since only process liveness was ever logged before."""

import sys
import types
from pathlib import Path

import pytest

from memory_asst import hotkey_process


def test_log_lifecycle_event_writes_a_timestamped_line(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    hotkey_process.log_lifecycle_event("hello from a test")

    log_path = tmp_path / ".memory_asst" / "hotkey_debug.log"
    assert log_path.is_file()
    content = log_path.read_text(encoding="utf-8")
    assert "hello from a test" in content
    assert content.startswith("[")


def test_log_lifecycle_event_never_raises_on_a_broken_write(monkeypatch):
    def _raising_open(*a, **kw):
        raise OSError("simulated disk failure")

    monkeypatch.setattr("builtins.open", _raising_open)
    hotkey_process.log_lifecycle_event("this must not raise")  # would raise if not caught


def _install_fake_pynput_keyboard(monkeypatch, global_hotkeys_factory, listener_factory=None):
    """Installs a fake pynput.keyboard module into sys.modules so
    run_hotkey_process's own `from pynput import keyboard as kb`
    resolves to it -- avoids needing a real display/keyboard hook,
    which this sandbox doesn't have."""
    kb_mod = types.ModuleType("pynput.keyboard")
    kb_mod.GlobalHotKeys = global_hotkeys_factory
    kb_mod.Listener = listener_factory or (lambda on_press=None, on_release=None: _NoopListener())

    class _FakeKey:
        ctrl_l = ctrl_r = ctrl = object()
        alt_l = alt_r = alt = object()
        alt_gr = object()
        shift_l = shift_r = shift = object()
    kb_mod.Key = _FakeKey

    pynput_mod = types.ModuleType("pynput")
    pynput_mod.keyboard = kb_mod

    monkeypatch.setitem(sys.modules, "pynput", pynput_mod)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", kb_mod)
    return kb_mod


class _NoopListener:
    def start(self):
        pass


class _FakeGlobalHotKeysSuccess:
    """start() succeeds; join() returns immediately (rather than
    blocking forever, the real thing's own actual behavior) so the
    test doesn't hang."""
    def __init__(self, mapping):
        self.mapping = mapping

    def start(self):
        pass

    def join(self):
        return


class _FakeGlobalHotKeysStartFails:
    def __init__(self, mapping):
        self.mapping = mapping

    def start(self):
        raise RuntimeError("simulated hook installation failure")

    def join(self):
        return


def test_run_hotkey_process_logs_successful_hook_install(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _install_fake_pynput_keyboard(monkeypatch, _FakeGlobalHotKeysSuccess)

    hotkey_process.run_hotkey_process(action_queue=None, hotkey_map={"<ctrl>+<alt>+p": "play_toggle"})

    log_content = (tmp_path / ".memory_asst" / "hotkey_debug.log").read_text(encoding="utf-8")
    assert "entered, hotkey_map has 1 entries" in log_content
    assert "listener.start() succeeded -- hook installed" in log_content
    assert "listener.join() returned" in log_content
    assert "FAILED" not in log_content


def test_run_hotkey_process_logs_hook_install_failure(tmp_path, monkeypatch):
    """The actual, concrete gap this whole feature exists to close:
    without this, a hook that fails to install leaves NO trace
    anywhere once stderr stopped being reachable (see this module's
    own log_lifecycle_event docstring) -- a person's own
    hotkey_debug.log showing a clean "entered" line with nothing after
    it would be silently indistinguishable from "everything's fine"."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _install_fake_pynput_keyboard(monkeypatch, _FakeGlobalHotKeysStartFails)

    hotkey_process.run_hotkey_process(action_queue=None, hotkey_map={"<ctrl>+<alt>+p": "play_toggle"})

    log_content = (tmp_path / ".memory_asst" / "hotkey_debug.log").read_text(encoding="utf-8")
    assert "GlobalHotKeys listener FAILED" in log_content
    assert "simulated hook installation failure" in log_content
    # And it must NOT have logged a false "succeeded" line just
    # because it got that far in the function.
    assert "hook installed" not in log_content


def test_run_hotkey_process_logs_warning_for_empty_mapping(tmp_path, monkeypatch):
    """An empty hotkey_map would mean GlobalHotKeys installs a hook
    that can never actually fire anything -- confirmed worth flagging
    explicitly rather than looking identical to a healthy, populated
    mapping in the log."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _install_fake_pynput_keyboard(monkeypatch, _FakeGlobalHotKeysSuccess)

    hotkey_process.run_hotkey_process(action_queue=None, hotkey_map={})

    log_content = (tmp_path / ".memory_asst" / "hotkey_debug.log").read_text(encoding="utf-8")
    assert "WARNING -- mapping is EMPTY" in log_content


def test_run_hotkey_process_logs_pynput_import_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    # Force the `from pynput import keyboard as kb` import inside
    # run_hotkey_process to fail, simulating pynput genuinely missing
    # in the child's own environment.
    monkeypatch.setitem(sys.modules, "pynput", None)

    hotkey_process.run_hotkey_process(action_queue=None, hotkey_map={"<ctrl>+<alt>+p": "play_toggle"})

    log_content = (tmp_path / ".memory_asst" / "hotkey_debug.log").read_text(encoding="utf-8")
    assert "pynput import FAILED in child" in log_content
