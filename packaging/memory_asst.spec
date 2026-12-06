# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for the packaged installer -- install method 2, the
one that asks nothing of the person beyond running it (no Python, no
pip, no git). Build it with packaging/build_installer.py rather than
calling pyinstaller directly; that script checks its prerequisites,
passes the right --distpath, and then wraps this bundle's output into
the actual per-platform installer.

Builds ONEDIR, not onefile, deliberately:

  * Startup. A onefile build unpacks its entire payload to a temp
    directory on every single launch. This bundle contains opencv,
    numpy, and pygame -- that is tens of megabytes of shared libraries
    to extract each time, turning an instant launch into a multi-second
    one for no benefit.

  * Uninstallability. uninstall.py removes a packaged install by
    deleting the install directory, which it will only do when it finds
    the marker file the installer planted there (see
    detect_frozen_install_dir). A onedir install IS that directory. A
    onefile build has no install directory of its own -- the exe could
    be sitting anywhere, among anyone's files -- so the automatic
    uninstall would have to refuse, which is precisely the outcome the
    packaged path exists to avoid.

  * Screen-recording and OCR both shell out to external binaries
    (ffmpeg, tesseract) and the app downloads ffmpeg into its own data
    directory at runtime (ffmpeg_installer.py). Those paths assume a
    stable place on disk, not a temp directory that changes identity
    between runs.

The collect_* helpers are used rather than hand-listing hidden imports
wherever a package loads things dynamically, because hand-listing is
how a frozen build ends up missing one backend on one platform and
failing only there, after shipping.
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT_ROOT = Path(SPECPATH).parent
PACKAGE_DIR = PROJECT_ROOT / "memory_asst"
IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"

# -- data files --------------------------------------------------------------
# The whole web UI and every bundled asset. These are read at runtime by
# path (see webui_app.py and expose_api.py's LocalMediaServer), so they
# must land in the bundle at the SAME relative layout the package has,
# which is what the "memory_asst/..." destinations below preserve.
datas = []
for sub in ("webui", "assets"):
    source = PACKAGE_DIR / sub
    if source.is_dir():
        for path in source.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                relative = path.relative_to(PACKAGE_DIR).parent
                datas.append((str(path), str(Path("memory_asst") / relative)))

# pywebview ships JS it injects into the webview, and pystray/PIL carry
# their own data; all three resolve those by package path at runtime.
for package in ("webview", "pystray"):
    try:
        datas += collect_data_files(package)
    except Exception:
        pass

# -- hidden imports ----------------------------------------------------------
# Every one of these is selected at RUNTIME by platform or availability,
# so PyInstaller's static analysis cannot see them from the import graph.
hiddenimports = [
    # multiprocessing's spawn path, used by hotkey_process.py.
    "multiprocessing.spawn",
    "multiprocessing.popen_spawn_win32" if IS_WINDOWS
    else "multiprocessing.popen_fork",
    # Optional at runtime: present if the person installed the extra,
    # and the app degrades cleanly when absent (see scheduler.py).
    "apscheduler.schedulers.background",
    "apscheduler.triggers.cron",
]
# pywebview picks its backend (GTK / WinForms / Cocoa) at import time
# from what's available; pynput and pystray do the same for their
# input/tray backends.
for package in ("webview", "pynput", "pystray"):
    try:
        hiddenimports += collect_submodules(package)
    except Exception:
        pass

# This project's own modules that are imported lazily, inside functions,
# specifically so an optional feature's absence can't break startup --
# which also means PyInstaller won't see them.
hiddenimports += [
    "memory_asst.linux_input",
    "memory_asst.win32_input",
    "memory_asst.native_bridge",
    "memory_asst.special_actions",
    "memory_asst.screen_recorder",
    "memory_asst.tesseract_installer",
    "memory_asst.ffmpeg_installer",
    "memory_asst.shortcut",
    "memory_asst.uninstall",
]

# -- excludes ----------------------------------------------------------------
# Nothing here is imported by the app, and each one is large. tkinter is
# the notable judgement call: gui_helpers.py does use it, but only for a
# fallback dialog path, and on Linux it drags in a full Tcl/Tk runtime.
# It is kept on Windows (where it ships with Python and costs little)
# and dropped elsewhere.
excludes = [
    "pytest", "setuptools", "pip", "wheel",
    "matplotlib", "scipy", "pandas", "IPython", "notebook",
    "PyQt5", "PyQt6", "PySide2", "PySide6",
]

block_cipher = None

analysis = Analysis(
    [str(PROJECT_ROOT / "packaging" / "frozen_entry.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(analysis.pure, analysis.zipped_data, cipher=block_cipher)

_icon = PACKAGE_DIR / "assets" / ("icon.ico" if IS_WINDOWS else "icon.png")

exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="memory_asst",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX-packed exes are a recurring false positive for
                # antivirus heuristics, which is the last thing an
                # automation tool that captures input needs.
    console=False,  # A GUI app: no console window on launch. The CLI
                    # still works when arguments are passed; its output
                    # goes to an attached console if one exists.
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(_icon) if _icon.is_file() else None,
)

collect = COLLECT(
    exe,
    analysis.binaries,
    analysis.zipfiles,
    analysis.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="memory_asst",
)

if IS_MACOS:
    # Only a real .app bundle belongs in Applications. Note that
    # shortcut.py deliberately implements no macOS shortcut (see its
    # own docstring) -- the bundle IS the launcher there.
    app = BUNDLE(
        collect,
        name="memory_asst.app",
        icon=str(_icon) if _icon.is_file() else None,
        bundle_identifier="dev.memoryasst.app",
        info_plist={
            "NSHighResolutionCapable": True,
            # macOS requires a stated reason before it will grant the
            # Accessibility/Input-Monitoring permissions this app
            # fundamentally needs to record and replay input at all.
            "NSAppleEventsUsageDescription":
                "memory_asst replays the tasks you record.",
        },
    )
