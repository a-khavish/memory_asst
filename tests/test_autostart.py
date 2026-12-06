import sys
import shlex

from memory_asst import autostart


def test_is_available_true_on_linux(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert autostart.is_available() is True


def test_is_available_true_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert autostart.is_available() is True


def test_is_available_false_on_unsupported_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert autostart.is_available() is False


def test_launch_command_uses_module_invocation():
    command = autostart._launch_command()
    assert "-m memory_asst.cli --launch --headless" in command


def test_launch_command_quotes_the_python_executable():
    command = autostart._launch_command()
    assert command.startswith('"')
    # The quoted path itself must be shlex-parseable as one token.
    parts = shlex.split(command)
    assert parts[1:] == ["-m", "memory_asst.cli", "--launch", "--headless"]


# -- Linux: real file I/O, checked against the actual generated content --------

def test_enable_linux_writes_a_real_desktop_file(monkeypatch, tmp_path):
    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")

    result = autostart._enable_linux()
    assert result is True
    path = autostart_dir / "memory_asst.desktop"
    assert path.is_file()


def test_enable_linux_desktop_file_has_required_xdg_keys(monkeypatch, tmp_path):
    """Checked against the actual freedesktop.org autostart spec's own
    required keys, not just "a file exists somewhere.\""""
    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")
    autostart._enable_linux()

    contents = (autostart_dir / "memory_asst.desktop").read_text()
    assert contents.startswith("[Desktop Entry]\n")
    assert "Type=Application" in contents
    assert "Name=" in contents
    assert "Exec=" in contents
    # GNOME-specific but widely honored -- see _desktop_entry_contents's
    # own docstring for why this is included despite not being part of
    # the formal spec.
    assert "X-GNOME-Autostart-enabled=true" in contents


def test_enable_linux_exec_line_matches_launch_command(monkeypatch, tmp_path):
    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")
    autostart._enable_linux()

    contents = (autostart_dir / "memory_asst.desktop").read_text()
    exec_line = next(line for line in contents.splitlines() if line.startswith("Exec="))
    assert exec_line == f"Exec={autostart._launch_command()}"


def test_enable_linux_creates_autostart_dir_if_missing(monkeypatch, tmp_path):
    autostart_dir = tmp_path / "does" / "not" / "exist" / "yet"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")
    assert not autostart_dir.exists()
    result = autostart._enable_linux()
    assert result is True
    assert (autostart_dir / "memory_asst.desktop").is_file()


def test_is_enabled_linux_reflects_real_file_presence(monkeypatch, tmp_path):
    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")
    assert autostart._is_enabled_linux() is False
    autostart._enable_linux()
    assert autostart._is_enabled_linux() is True


def test_disable_linux_removes_the_file(monkeypatch, tmp_path):
    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")
    autostart._enable_linux()
    assert autostart._is_enabled_linux() is True
    result = autostart._disable_linux()
    assert result is True
    assert autostart._is_enabled_linux() is False


def test_disable_linux_is_idempotent_when_nothing_registered(monkeypatch, tmp_path):
    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")
    result = autostart._disable_linux()  # nothing was ever enabled
    assert result is True


def test_enable_disable_via_public_dispatch_on_linux(monkeypatch, tmp_path):
    """Confirms enable()/disable()/is_enabled()'s own platform
    dispatch actually reaches the Linux implementation, not just the
    private functions directly."""
    monkeypatch.setattr(sys, "platform", "linux")
    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")

    assert autostart.is_enabled() is False
    assert autostart.enable() is True
    assert autostart.is_enabled() is True
    assert autostart.disable() is True
    assert autostart.is_enabled() is False


def test_enable_linux_handles_permission_error_gracefully(monkeypatch, tmp_path):
    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(autostart, "_LINUX_AUTOSTART_DIR", autostart_dir)
    monkeypatch.setattr(autostart, "_LINUX_DESKTOP_PATH", autostart_dir / "memory_asst.desktop")

    def failing_write(self, contents):
        raise OSError("Permission denied")

    monkeypatch.setattr(type(autostart._LINUX_DESKTOP_PATH), "write_text", failing_write)
    result = autostart._enable_linux()  # must not raise
    assert result is False


# -- Windows: dispatch reachability (real winreg calls can't run on this sandbox) --

def test_windows_dispatch_reaches_windows_functions_not_linux(monkeypatch):
    """Confirms enable()/disable()/is_enabled() route to the Windows
    implementations when sys.platform says Windows, without needing a
    real Windows registry to prove the routing itself is correct."""
    monkeypatch.setattr(sys, "platform", "win32")
    calls = []
    monkeypatch.setattr(autostart, "_enable_windows", lambda: calls.append("enable") or True)
    monkeypatch.setattr(autostart, "_disable_windows", lambda: calls.append("disable") or True)
    monkeypatch.setattr(autostart, "_is_enabled_windows", lambda: calls.append("is_enabled") or True)

    autostart.enable()
    autostart.disable()
    autostart.is_enabled()
    assert calls == ["enable", "disable", "is_enabled"]


def test_windows_enable_returns_false_on_any_exception(monkeypatch):
    """winreg itself doesn't even exist as an importable module on
    Linux -- confirms _enable_windows fails soft (via its own blanket
    except Exception) rather than raising ImportError straight out,
    the one thing genuinely testable about the Windows path from this
    sandbox."""
    result = autostart._enable_windows()
    assert result is False


def test_windows_disable_returns_false_on_any_exception():
    result = autostart._disable_windows()
    assert result is False


def test_windows_is_enabled_returns_false_on_any_exception():
    result = autostart._is_enabled_windows()
    assert result is False


def test_resolve_windows_pythonw_returns_none_when_not_win32(monkeypatch):
    """_resolve_windows_pythonw itself doesn't check sys.platform (its
    caller, _launch_command, already gates on that) -- confirms it
    simply returns None when there's no matching pythonw.exe file next
    to the current interpreter, which is always true on this Linux
    sandbox regardless."""
    assert autostart._resolve_windows_pythonw() is None
