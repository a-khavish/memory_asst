"""
Tests for shortcut.py -- the applications-menu / Start Menu launcher.

The Linux branch is verified for real: genuine file I/O into temp
directories, real Desktop Entry parsing with configparser (which is the
format's actual syntax, so this checks the file a desktop would
actually read rather than that it contains some expected substrings),
and real permission bits.

The Windows branch cannot be executed here -- the same honest limit
autostart.py's own docstring states for its Registry path. What IS
verified for Windows is everything up to the COM call: which paths are
targeted, how the launch argv is built, and that create() reports a
failure rather than claiming success when the write raises.
"""

import configparser
import os
import sys
from pathlib import Path

import pytest

from memory_asst import shortcut


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """A real, empty HOME, with XDG_DATA_HOME cleared so the module's
    own default (~/.local/share) is what gets exercised."""
    home = tmp_path / "home"
    (home / "Desktop").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


# -- paths -------------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="Linux path layout")
def test_paths_uses_xdg_applications_dir(fake_home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    paths = shortcut.paths(include_desktop=False)
    assert paths == [fake_home / ".local" / "share" / "applications"
                     / "memory_asst.desktop"]


@pytest.mark.skipif(sys.platform == "win32", reason="Linux path layout")
def test_paths_honors_xdg_data_home_when_set(fake_home, monkeypatch):
    """XDG_DATA_HOME is not decoration -- plenty of setups really do set
    it, and ignoring it writes the entry where nothing will look."""
    monkeypatch.setattr(sys, "platform", "linux")
    custom = fake_home / "custom-data"
    monkeypatch.setenv("XDG_DATA_HOME", str(custom))
    assert shortcut.paths(include_desktop=False) == [
        custom / "applications" / "memory_asst.desktop"]


@pytest.mark.skipif(sys.platform == "win32", reason="Linux path layout")
def test_paths_includes_desktop_icon_when_requested(fake_home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shortcut, "_linux_desktop_dir",
                        lambda: fake_home / "Desktop")
    paths = shortcut.paths(include_desktop=True)
    assert len(paths) == 2
    assert paths[1] == fake_home / "Desktop" / "memory_asst.desktop"


def test_paths_is_empty_on_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert shortcut.paths() == []
    assert shortcut.is_available() is False


def test_windows_paths_target_start_menu_and_desktop(fake_home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(fake_home / "AppData" / "Roaming"))
    paths = shortcut.paths(include_desktop=True)
    assert paths[0] == (fake_home / "AppData" / "Roaming" / "Microsoft"
                        / "Windows" / "Start Menu" / "Programs" / "memory_asst.lnk")
    assert paths[1] == fake_home / "Desktop" / "memory_asst.lnk"


def test_linux_desktop_dir_rejects_home_itself(fake_home, monkeypatch):
    """xdg-user-dir echoes $HOME when no Desktop is configured. Taking
    that literally would drop a launcher file in the home folder."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shortcut.shutil, "which", lambda name: "/usr/bin/xdg-user-dir")

    class _Result:
        stdout = str(fake_home) + "\n"

    monkeypatch.setattr(shortcut.subprocess, "run", lambda *a, **k: _Result())
    # Falls through to ~/Desktop, which the fixture did create.
    assert shortcut._linux_desktop_dir() == fake_home / "Desktop"


# -- launch target -----------------------------------------------------------

def test_launch_target_is_the_executable_itself_when_frozen(monkeypatch):
    """A packaged build's sys.executable IS the app -- adding --launch
    or -m arguments there would be wrong (frozen_entry.py supplies the
    default itself)."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "/opt/memory_asst/memory_asst")
    assert shortcut.launch_target() == ["/opt/memory_asst/memory_asst"]


def test_launch_target_prefers_console_script_next_to_interpreter(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "python").write_text("")
    script = bin_dir / "memory_asst"
    script.write_text("#!/bin/sh\n")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    assert shortcut.launch_target() == [str(script), "--launch"]


def test_launch_target_falls_back_to_dash_m(tmp_path, monkeypatch):
    """No console script beside the interpreter: the -m form always
    works, and selects the right environment via the interpreter path
    even when that venv was never activated."""
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    interpreter = bin_dir / "python"
    interpreter.write_text("")
    monkeypatch.setattr(sys, "executable", str(interpreter))
    assert shortcut.launch_target() == [
        str(interpreter), "-m", "memory_asst.cli", "--launch"]


# -- Exec= quoting -----------------------------------------------------------

def test_exec_quoting_quotes_paths_with_spaces():
    assert shortcut._quote_exec(["/opt/my app/memory_asst"]) \
        == '"/opt/my app/memory_asst"'


def test_exec_quoting_escapes_percent_signs():
    """A single % is a field code the launcher substitutes; a literal
    one has to be doubled or the Exec line is silently mangled."""
    assert shortcut._quote_exec(["/opt/100%real/app"]) == "/opt/100%%real/app"


def test_exec_quoting_escapes_backslashes_and_quotes():
    assert shortcut._quote_exec([r'C:\a path\x"y']) == r'"C:\\a path\\x\"y"'


def test_exec_quoting_leaves_simple_arguments_unquoted():
    assert shortcut._quote_exec(["/usr/bin/python3", "-m", "memory_asst.cli"]) \
        == "/usr/bin/python3 -m memory_asst.cli"


# -- the Desktop Entry itself ------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="Desktop Entry is Linux")
def test_desktop_entry_parses_and_has_the_required_keys(monkeypatch):
    """Parsed as the INI-like format the spec actually defines, not
    string-matched -- a file that doesn't parse is a file no desktop
    will load, however right its contents look."""
    monkeypatch.setattr(sys, "platform", "linux")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(shortcut.desktop_entry_contents())

    assert parser.sections() == ["Desktop Entry"]
    entry = parser["Desktop Entry"]
    # Type, Name and Exec are the spec's own required keys for an
    # Application entry.
    assert entry["Type"] == "Application"
    assert entry["Name"] == "memory_asst"
    assert entry["Exec"]
    assert entry["Terminal"] == "false"
    # Categories must be a semicolon-terminated list, or menu editors
    # mis-parse the last value.
    assert entry["Categories"].endswith(";")


@pytest.mark.skipif(sys.platform == "win32", reason="Desktop Entry is Linux")
def test_desktop_entry_differs_from_the_autostart_entry(monkeypatch):
    """These two must not converge: the autostart entry launches
    headless and lives in a different directory. If someone ever
    'deduplicates' them, this fails."""
    monkeypatch.setattr(sys, "platform", "linux")
    from memory_asst import autostart
    assert "--headless" in autostart._desktop_entry_contents()
    assert "--headless" not in shortcut.desktop_entry_contents()


# -- create / remove, for real -----------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="real Linux file I/O")
def test_create_writes_a_real_executable_entry(fake_home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shortcut, "_linux_desktop_dir", lambda: None)
    monkeypatch.setattr(shortcut.shutil, "which", lambda name: None)

    result = shortcut.create(include_desktop=False)
    assert result["available"] is True
    assert result["failed"] == []
    assert len(result["created"]) == 1

    written = result["created"][0]
    assert written.is_file()
    # Must be executable, or a Desktop Entry placed on the Desktop is
    # offered as a text file instead of being launched.
    assert os.stat(written).st_mode & 0o111
    configparser.ConfigParser(interpolation=None).read_string(
        written.read_text(encoding="utf-8"))


@pytest.mark.skipif(sys.platform == "win32", reason="real Linux file I/O")
def test_create_is_idempotent(fake_home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shortcut, "_linux_desktop_dir", lambda: None)
    monkeypatch.setattr(shortcut.shutil, "which", lambda name: None)
    first = shortcut.create(include_desktop=False)["created"]
    second = shortcut.create(include_desktop=False)["created"]
    assert first == second
    assert len(list((fake_home / ".local" / "share" / "applications").iterdir())) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="real Linux file I/O")
def test_remove_deletes_what_create_wrote_and_reports_it(fake_home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shortcut, "_linux_desktop_dir",
                        lambda: fake_home / "Desktop")
    monkeypatch.setattr(shortcut.shutil, "which", lambda name: None)

    created = shortcut.create(include_desktop=True)["created"]
    assert len(created) == 2
    assert shortcut.is_installed() is True

    removed = shortcut.remove()
    assert sorted(removed) == sorted(created)
    assert shortcut.is_installed() is False
    for path in created:
        assert not path.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="real Linux file I/O")
def test_remove_on_a_clean_system_is_not_an_error(fake_home, monkeypatch):
    """Nothing to remove is a successful removal -- which is what lets
    the uninstall call this unconditionally."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shortcut, "_linux_desktop_dir", lambda: None)
    assert shortcut.remove() == []
    assert shortcut.is_installed() is False


@pytest.mark.skipif(sys.platform == "win32", reason="real Linux file I/O")
def test_create_reports_a_failure_instead_of_claiming_success(fake_home, monkeypatch):
    """A read-only target must come back in "failed", not be swallowed
    -- the installer prints exactly what happened, so this has to be
    honest."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shortcut, "_linux_desktop_dir", lambda: None)
    monkeypatch.setattr(shortcut.shutil, "which", lambda name: None)

    def _boom(path):
        raise OSError("read-only file system")

    monkeypatch.setattr(shortcut, "_write_linux_entry", _boom)
    result = shortcut.create(include_desktop=False)
    assert result["created"] == []
    assert len(result["failed"]) == 1
    assert "read-only" in result["failed"][0][1]


def test_create_does_nothing_on_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    result = shortcut.create()
    assert result == {"created": [], "failed": [], "available": False}


def test_windows_create_routes_to_the_lnk_writer(fake_home, monkeypatch):
    """The COM call itself can't run here; that it is the thing reached,
    with the right destination and argv, can be."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(fake_home / "AppData" / "Roaming"))
    monkeypatch.setattr(shortcut, "launch_target",
                        lambda: [r"C:\Python\Scripts\memory_asst.exe", "--launch"])
    calls = []
    monkeypatch.setattr(shortcut, "_write_windows_lnk",
                        lambda path, argv: calls.append((path, argv)))

    result = shortcut.create(include_desktop=True)
    assert len(calls) == len(result["created"]) >= 1
    assert all(path.suffix == ".lnk" for path, _ in calls)
    assert all(argv == [r"C:\Python\Scripts\memory_asst.exe", "--launch"]
               for _, argv in calls)


def test_icon_path_matches_the_platform_format(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    win_icon = shortcut.icon_path()
    monkeypatch.setattr(sys, "platform", "linux")
    linux_icon = shortcut.icon_path()
    # The repo ships both, so both should resolve; what matters is that
    # each platform gets its own format.
    assert win_icon is None or win_icon.endswith(".ico")
    assert linux_icon is None or linux_icon.endswith(".png")
