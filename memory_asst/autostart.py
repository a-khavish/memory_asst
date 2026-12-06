"""
Registers (or removes) this app launching automatically when the person
logs into their OS -- the other half of "survives a reboot" alongside
schedule_persistence.py (what to run again) and tray.py (how it runs
without a window popping up). Called from webui_app.py's own
save_background_settings, kept in sync with background_settings.py's
own persisted preference: enabling background mode registers autostart,
disabling it removes the registration, so the two can never drift apart
(autostart left registered after someone turns background mode back off,
launching a window that then immediately hides itself with no tray
to reach it back from -- or the reverse, background mode "on" but
nothing actually launches it after a reboot).

# What gets registered

`{python interpreter} -m memory_asst.cli --launch --headless` --
NOT a hardcoded path to wherever a console-script entry point happened
to get installed (pip user install, a venv, a system install, and a
frozen/bundled executable would all put that in a different place, and
guessing wrong means a silently broken autostart entry that just never
runs). cli.py already supports this exact invocation directly (it has
its own `if __name__ == "__main__":` guard) -- confirmed directly from
its own source, not assumed. sys.executable is quoted (Windows paths to
python.exe routinely contain spaces, e.g. under "Program Files") since
both the Registry Run key and a .desktop file's own Exec= line need
correct quoting to treat the whole path as one argument, not split on
its own spaces.

On Windows specifically, pythonw.exe (the windowless interpreter, no
console window) is used instead of python.exe when it exists alongside
the interpreter currently running this code -- a background-launched
GUI app popping up a console window on every login would be exactly the
kind of visible, unexplained thing this project's own earlier design
discussion (see webui_app.py's own launch() docstring on why a tray icon
exists at all instead of zero footprint) was trying to avoid.

# Verification honesty

Linux's .desktop file writing is fully verified here -- real file I/O,
checked directly against the XDG Desktop Entry spec's own required
keys. The Windows Registry path (winreg) can only be checked for
API-correctness against Microsoft's own documented winreg usage; it
cannot be verified against a real Windows registry from this project's
own Linux-only sandbox, the same honest limit every other Windows-only
code path in this project has.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

_AUTOSTART_NAME = "memory_asst"
_LINUX_AUTOSTART_DIR = Path.home() / ".config" / "autostart"
_LINUX_DESKTOP_PATH = _LINUX_AUTOSTART_DIR / "memory_asst.desktop"

# HKEY_CURRENT_USER, not HKEY_LOCAL_MACHINE -- this only ever needs to
# autostart for the one person who set it up, and HKCU doesn't require
# administrator privileges the way HKLM's own Run key does.
_WINDOWS_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _resolve_windows_pythonw() -> Optional[str]:
    """pythonw.exe next to the interpreter currently running this code,
    if it exists -- see this module's own docstring for why that's
    preferred over python.exe for a background launch. Returns None
    (falls back to sys.executable itself) if there's no pythonw.exe
    alongside it (e.g. some non-standard Python installs only ship
    python.exe)."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return str(candidate) if candidate.is_file() else None


def _launch_command() -> str:
    """The full command line to register -- see this module's own
    docstring for why this specific invocation, not a console-script
    path."""
    if sys.platform == "win32":
        python_exe = _resolve_windows_pythonw() or sys.executable
    else:
        python_exe = sys.executable
    return f'"{python_exe}" -m memory_asst.cli --launch --headless'


def is_available() -> bool:
    return sys.platform in ("win32",) or sys.platform.startswith("linux")


def enable() -> bool:
    """Registers autostart for the current platform. Returns False
    (never raises) on any platform this isn't implemented for, or if
    the registration itself fails for any reason (permissions, a
    read-only filesystem, or -- on Windows -- the registry call
    itself failing) -- autostart is a convenience on top of the
    person's own explicit preference (background_settings.py), never
    something worth crashing the settings-save flow over."""
    if sys.platform == "win32":
        return _enable_windows()
    if sys.platform.startswith("linux"):
        return _enable_linux()
    return False


def disable() -> bool:
    """The inverse of enable() -- removes the registration if present.
    Returns True if nothing was registered in the first place (already
    in the desired end state), same "idempotent, not an error" contract
    as most of this project's own stop()/remove()-style functions."""
    if sys.platform == "win32":
        return _disable_windows()
    if sys.platform.startswith("linux"):
        return _disable_linux()
    return False


def is_enabled() -> bool:
    """Whether autostart is CURRENTLY registered with the OS -- not
    the same question as background_settings.load_settings()["enabled"]
    (the person's own stated preference); this checks the actual
    registration, so the Settings screen can show an honest answer even
    if the two have somehow drifted apart (e.g. someone manually deleted
    the .desktop file, or a previous save_background_settings call's
    own enable()/disable() step failed silently)."""
    if sys.platform == "win32":
        return _is_enabled_windows()
    if sys.platform.startswith("linux"):
        return _is_enabled_linux()
    return False


# -- Windows: HKCU Run key -------------------------------------------------------

def _enable_windows() -> bool:
    try:
        import winreg
        command = _launch_command()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _WINDOWS_RUN_KEY_PATH,
                                 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _AUTOSTART_NAME, 0, winreg.REG_SZ, command)
        return True
    except Exception:
        return False


def _disable_windows() -> bool:
    try:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WINDOWS_RUN_KEY_PATH,
                                 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, _AUTOSTART_NAME)
        except FileNotFoundError:
            pass  # already not registered -- the desired end state either way
        return True
    except Exception:
        return False


def _is_enabled_windows() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WINDOWS_RUN_KEY_PATH,
                             0, winreg.KEY_QUERY_VALUE) as key:
            winreg.QueryValueEx(key, _AUTOSTART_NAME)
        return True
    except Exception:
        return False


# -- Linux: XDG autostart .desktop file -------------------------------------------

def _desktop_entry_contents() -> str:
    """A minimal, spec-compliant Desktop Entry -- see
    https://specifications.freedesktop.org/autostart-spec/ for the
    keys this follows. X-GNOME-Autostart-enabled is not part of the
    formal freedesktop.org spec itself, but is checked by GNOME (and,
    for compatibility, several other desktop environments that copied
    the convention) IN ADDITION to the file simply existing -- omitting
    it means the entry silently doesn't run on exactly those desktops,
    so it's included even though it's non-standard everywhere else."""
    command = _launch_command()
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=memory_asst\n"
        "Comment=Background scheduler and hotkey listener for memory_asst\n"
        f"Exec={command}\n"
        "Terminal=false\n"
        "Hidden=false\n"
        "NoDisplay=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def _enable_linux() -> bool:
    try:
        _LINUX_AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
        _LINUX_DESKTOP_PATH.write_text(_desktop_entry_contents())
        return True
    except OSError:
        return False


def _disable_linux() -> bool:
    try:
        _LINUX_DESKTOP_PATH.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _is_enabled_linux() -> bool:
    return _LINUX_DESKTOP_PATH.is_file()
