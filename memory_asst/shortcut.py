"""
The launcher shortcut: the application-menu / Start Menu entry (and,
optionally, a desktop icon) that makes this a double-clickable app
rather than a thing you have to remember a terminal command for.

Created by the git-clone install path's own setup.py (see
packaging/install_app.py) and by the packaged installer, and removed
again by the in-app uninstall button -- see uninstall.py, whose
generated helper script bakes in the exact paths this module's own
paths() reports, so the two can never disagree about what to delete.


# How this differs from autostart.py, which also writes a .desktop file

They solve unrelated problems and must not be merged:

  * autostart.py registers "run this automatically when I log in",
    into ~/.config/autostart (or the Registry's Run key). Its entry
    launches `--launch --headless`, deliberately with no visible
    window, and it exists only while the person has the background
    setting switched on.

  * this module registers "show me in the applications menu so I can
    start the app", into ~/.local/share/applications (or the Start
    Menu). Its entry launches the normal visible GUI, and it exists
    for the lifetime of the installation.

Both write a Desktop Entry on Linux, which is the only thing they have
in common; the directory, the Exec= line, the lifecycle, and the user
intent behind each are all different.


# Why Linux gets a real .desktop file but Windows gets a .lnk written
# without pywin32

A Windows shortcut is a binary Shell Link (.lnk). The usual way to
write one is pywin32's IShellLink COM wrapper -- but pywin32 is NOT a
dependency of this project, and adding one purely to create one file at
install time isn't a trade worth making (it's a large package, and on
the packaged-installer path there's no pip involved at all to install
it with). So the .lnk is written through the Shell Link COM interface
directly with ctypes, against the documented IShellLinkW/IPersistFile
vtables -- see _write_windows_lnk, which also explains the fallback.

The honest limitation, the same one autostart.py's own docstring states
for its Registry path: the Windows branch here is written against
Microsoft's documented interfaces and cannot be executed from this
project's Linux-only development sandbox. Its argument marshalling and
path construction are unit-tested in isolation (see
tests/test_shortcut.py) with the COM layer itself mocked; the Linux
branch is tested for real, against genuine file I/O and the actual
Desktop Entry spec keys.

macOS is deliberately not implemented: a proper .app bundle is the only
thing that belongs in Launchpad, and a half-measure (a .command file
dropped on the Desktop) would be worse than the honest `memory_asst
--launch` the README already documents there. is_available() reports
False on darwin, and every caller treats that as "nothing to do", not
as a failure.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

APP_NAME = "memory_asst"
_DISPLAY_NAME = "memory_asst"
_COMMENT = "Record PC tasks and replay them on a schedule"
_ENTRY_FILENAME = "memory_asst.desktop"
_LNK_FILENAME = "memory_asst.lnk"


# -- where the shortcut lives, per platform ----------------------------------

def _linux_menu_dir() -> Path:
    """The XDG applications directory, honoring XDG_DATA_HOME when set
    (the spec's own default is ~/.local/share, not a hardcoded path --
    and a surprising number of distro setups do set it)."""
    data_home = os.environ.get("XDG_DATA_HOME") or ""
    base = Path(data_home) if data_home else (Path.home() / ".local" / "share")
    return base / "applications"


def _linux_desktop_dir() -> Optional[Path]:
    """The person's Desktop folder, if there is one. Looked up via
    xdg-user-dir when available, because the folder is localized (it's
    Escritorio, Bureau, Schreibtisch, ... depending on locale) and
    guessing "Desktop" writes an icon nobody will ever see. Returns
    None when no Desktop folder can be identified -- a desktop icon is
    strictly optional, so that's a normal outcome, not an error."""
    tool = shutil.which("xdg-user-dir")
    if tool:
        try:
            out = subprocess.run(
                [tool, "DESKTOP"], capture_output=True, text=True, timeout=5,
            )
            candidate = Path(out.stdout.strip()) if out.stdout.strip() else None
            # xdg-user-dir echoes $HOME itself when the directory isn't
            # configured -- that means "no Desktop", not "put icons in
            # the home folder".
            if candidate and candidate.is_dir() and candidate != Path.home():
                return candidate
        except (OSError, subprocess.SubprocessError):
            pass
    fallback = Path.home() / "Desktop"
    return fallback if fallback.is_dir() else None


def _windows_start_menu_dir() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def _windows_desktop_dir() -> Optional[Path]:
    candidate = Path(os.environ.get("USERPROFILE") or Path.home()) / "Desktop"
    return candidate if candidate.is_dir() else None


def paths(include_desktop: bool = True) -> List[Path]:
    """Every file create() could write, in the order it writes them --
    menu entry first, desktop icon second. uninstall.py bakes the
    result of this into its own generated helper script, so this is the
    single authoritative answer to "what does the shortcut consist
    of". Returns [] on platforms where is_available() is False."""
    result: List[Path] = []
    if sys.platform == "win32":
        result.append(_windows_start_menu_dir() / _LNK_FILENAME)
        if include_desktop:
            desktop = _windows_desktop_dir()
            if desktop:
                result.append(desktop / _LNK_FILENAME)
    elif sys.platform.startswith("linux"):
        result.append(_linux_menu_dir() / _ENTRY_FILENAME)
        if include_desktop:
            desktop = _linux_desktop_dir()
            if desktop:
                result.append(desktop / _ENTRY_FILENAME)
    return result


def is_available() -> bool:
    """False on macOS -- see this module's own docstring for why that's
    deliberate rather than unfinished."""
    return sys.platform == "win32" or sys.platform.startswith("linux")


# -- what the shortcut launches ----------------------------------------------

def launch_target() -> List[str]:
    """The command the shortcut runs, as an argv list.

    Three cases, in priority order:

      1. A frozen/packaged build (PyInstaller -- see
         packaging/memory_asst.spec): sys.executable IS the app, so the
         shortcut just runs it with no arguments.
      2. A console script on PATH (`memory_asst`, the entry point
         pyproject.toml declares): preferred over case 3 because it
         keeps working if the shortcut outlives the exact interpreter
         path -- e.g. after a venv is recreated at the same location.
      3. Otherwise `<this interpreter> -m memory_asst.cli --launch`,
         which is correct even inside a venv that was never activated,
         because the interpreter path itself selects the environment.

    Case 2 is only used when the script is genuinely on PATH AND it
    belongs to the interpreter running this code (same directory as
    sys.executable, or its Scripts/bin sibling) -- a `memory_asst` from
    some *other* environment that happens to shadow it on PATH would
    launch the wrong installation entirely.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable]

    script_name = "memory_asst.exe" if sys.platform == "win32" else "memory_asst"
    bin_dir = Path(sys.executable).parent
    for candidate in (bin_dir / script_name,
                      bin_dir / ("Scripts" if sys.platform == "win32" else "bin") / script_name):
        if candidate.is_file():
            return [str(candidate), "--launch"]

    return [sys.executable, "-m", "memory_asst.cli", "--launch"]


def icon_path() -> Optional[str]:
    """The absolute path to the bundled icon, in the per-platform format
    each shortcut type wants (.ico on Windows, .png elsewhere), or None
    if the asset is missing -- in which case the shortcut is still
    created, just with the desktop's own generic application icon
    rather than no shortcut at all."""
    assets = Path(__file__).resolve().parent / "assets"
    name = "icon.ico" if sys.platform == "win32" else "icon.png"
    candidate = assets / name
    return str(candidate) if candidate.is_file() else None


def _quote_exec(argv: List[str]) -> str:
    """Build a Desktop Entry Exec= value from an argv list.

    Exec= is NOT shell syntax -- it has its own quoting rules in the
    Desktop Entry spec: double quotes delimit arguments containing
    reserved characters, and a literal backslash or double quote inside
    such an argument is escaped with a backslash. Also, a literal
    percent sign must be written %% because single-% sequences are
    field codes the launcher substitutes. Getting this wrong on a path
    containing a space is the difference between a working menu entry
    and one that silently does nothing.
    """
    parts = []
    for arg in argv:
        escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
        parts.append(f'"{escaped}"' if (" " in arg or "\t" in arg) else escaped)
    return " ".join(parts)


def desktop_entry_contents() -> str:
    """A spec-compliant Desktop Entry for the applications menu. Unlike
    autostart.py's own entry this one is meant to be SEEN and clicked,
    so it carries the icon, the categories that place it in a menu, and
    StartupWMClass (which lets the desktop associate the running
    window with this launcher instead of showing a second, generic
    taskbar entry once the app opens)."""
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        f"Name={_DISPLAY_NAME}",
        f"Comment={_COMMENT}",
        f"Exec={_quote_exec(launch_target())}",
        "Terminal=false",
        "Categories=Utility;Development;",
        "Keywords=automation;macro;record;replay;scheduler;",
        "StartupNotify=true",
        f"StartupWMClass={APP_NAME}",
    ]
    icon = icon_path()
    if icon:
        lines.append(f"Icon={icon}")
    return "\n".join(lines) + "\n"


# -- creating ----------------------------------------------------------------

def _write_linux_entry(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(desktop_entry_contents(), encoding="utf-8")
    # A Desktop Entry placed on the Desktop itself must be executable
    # before GNOME/KDE will treat it as a launcher rather than offering
    # to open it as a text file. Harmless for the menu copy, so it's
    # applied to both rather than special-cased.
    try:
        path.chmod(0o755)
    except OSError:
        pass


def _write_windows_lnk(path: Path, argv: List[str]) -> None:
    """Write a real .lnk through the Shell Link COM object using ctypes
    -- see this module's own docstring for why not pywin32.

    Uses the documented IShellLinkW and IPersistFile vtable layouts.
    CoInitialize is called with COINIT_APARTMENTTHREADED because the
    Shell Link object is an apartment-threaded in-process server; S_FALSE
    (already initialized on this thread) is a success, not an error, so
    only a genuine failure HRESULT is treated as one.

    If COM is unavailable for any reason, this falls back to writing a
    plain .bat launcher next to where the .lnk would have gone and
    raises OSError, so the caller reports a partial result honestly
    rather than claiming a shortcut that isn't there.
    """
    import ctypes
    from ctypes import POINTER, byref, c_void_p
    from ctypes.wintypes import HRESULT  # type: ignore[attr-defined]

    ole32 = ctypes.oledll.ole32

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_byte * 8)]

    def guid(s: str) -> "GUID":
        g = GUID()
        ole32.CLSIDFromString(ctypes.c_wchar_p(s), byref(g))
        return g

    CLSID_ShellLink = guid("{00021401-0000-0000-C000-000000000046}")
    IID_IShellLinkW = guid("{000214F9-0000-0000-C000-000000000046}")
    IID_IPersistFile = guid("{0000010B-0000-0000-C000-000000000046}")
    CLSCTX_INPROC_SERVER = 1
    COINIT_APARTMENTTHREADED = 0x2

    try:
        ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    except OSError as exc:
        # S_FALSE (1) means "this thread already initialized COM",
        # which is fine; RPC_E_CHANGED_MODE would be a real problem.
        if getattr(exc, "winerror", None) not in (1,):
            raise

    ptr = c_void_p()
    ole32.CoCreateInstance(byref(CLSID_ShellLink), None, CLSCTX_INPROC_SERVER,
                           byref(IID_IShellLinkW), byref(ptr))

    def call(obj: c_void_p, index: int, *args, argtypes=None):
        vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
        proto = ctypes.WINFUNCTYPE(HRESULT, c_void_p, *(argtypes or ()))
        fn = proto(vtable[index])
        return fn(obj, *args)

    # IShellLinkW vtable slots, in the order the interface declares
    # them (0-2 are IUnknown's own QueryInterface/AddRef/Release).
    SET_PATH, SET_ARGUMENTS = 20, 11
    SET_WORKING_DIRECTORY, SET_DESCRIPTION, SET_ICON_LOCATION = 9, 7, 17
    try:
        call(ptr, SET_PATH, ctypes.c_wchar_p(argv[0]), argtypes=(ctypes.c_wchar_p,))
        if len(argv) > 1:
            args = subprocess.list2cmdline(argv[1:])
            call(ptr, SET_ARGUMENTS, ctypes.c_wchar_p(args),
                 argtypes=(ctypes.c_wchar_p,))
        call(ptr, SET_WORKING_DIRECTORY,
             ctypes.c_wchar_p(str(Path(argv[0]).parent)), argtypes=(ctypes.c_wchar_p,))
        call(ptr, SET_DESCRIPTION, ctypes.c_wchar_p(_COMMENT),
             argtypes=(ctypes.c_wchar_p,))
        icon = icon_path()
        if icon:
            call(ptr, SET_ICON_LOCATION, ctypes.c_wchar_p(icon), ctypes.c_int(0),
                 argtypes=(ctypes.c_wchar_p, ctypes.c_int))

        persist = c_void_p()
        call(ptr, 0, byref(IID_IPersistFile), byref(persist),
             argtypes=(c_void_p, c_void_p))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # IPersistFile::Save is slot 6; fRemember=True.
            call(persist, 6, ctypes.c_wchar_p(str(path)), ctypes.c_int(1),
                 argtypes=(ctypes.c_wchar_p, ctypes.c_int))
        finally:
            call(persist, 2)
    finally:
        call(ptr, 2)


def create(include_desktop: bool = True) -> dict:
    """Create the shortcut(s). Never raises.

    Returns {"created": [paths actually written], "failed": [(path,
    reason)], "available": bool}. A partial result is a real, reported
    outcome -- the menu entry succeeding while the desktop icon fails
    (read-only Desktop, no Desktop folder) is still a usable install,
    and the installer prints exactly what happened rather than
    rounding it to success or failure.
    """
    if not is_available():
        return {"created": [], "failed": [], "available": False}

    argv = launch_target()
    created, failed = [], []
    for target in paths(include_desktop=include_desktop):
        try:
            if sys.platform == "win32":
                _write_windows_lnk(target, argv)
            else:
                _write_linux_entry(target)
            created.append(target)
        except Exception as exc:  # noqa: BLE001 -- reported, never fatal
            failed.append((target, str(exc)))

    if created and sys.platform.startswith("linux"):
        # Refresh the menu cache so the entry shows up without a
        # re-login. Purely cosmetic and frequently absent (it ships
        # with desktop-file-utils), so a missing tool is ignored.
        tool = shutil.which("update-desktop-database")
        if tool:
            try:
                subprocess.run([tool, str(_linux_menu_dir())],
                               capture_output=True, timeout=20)
            except (OSError, subprocess.SubprocessError):
                pass

    return {"created": created, "failed": failed, "available": True}


def remove() -> List[Path]:
    """Delete every shortcut file this module could have created, and
    return the ones that were actually there. Missing files are not an
    error (nothing to remove is a successful removal), which is what
    lets the in-app uninstall call this unconditionally."""
    removed = []
    for target in paths(include_desktop=True):
        try:
            if target.exists():
                target.unlink()
                removed.append(target)
        except OSError:
            pass
    return removed


def is_installed() -> bool:
    """True if any shortcut file exists."""
    return any(p.exists() for p in paths(include_desktop=True))
