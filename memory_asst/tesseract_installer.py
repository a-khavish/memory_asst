"""
Automatic tesseract download/installation -- same "one-click, no admin
privileges, no PATH edited, self-contained under this app's own data
directory" idea ffmpeg_installer.py already provides for ffmpeg, now
offered for tesseract too (see ocr.py's find_tesseract).

# Why this is NOT just a copy of ffmpeg_installer.py's approach

ocr.py's own find_tesseract docstring already documents a real,
previously-hit failure mode worth restating here: ffmpeg's own install
is a simple, no-privilege, portable static archive (download, extract,
done) -- tesseract's is not. There is no widely-available, officially
published portable/static tesseract build the way BtbN publishes one
for ffmpeg:

- Windows: the only actively-maintained build most people point to is
  UB-Mannheim's own installer -- a real Windows installer executable
  (Inno Setup), not a portable zip. This module runs that installer
  SILENTLY into this app's own TESSERACT_DIR (Inno Setup's own
  documented /VERYSILENT /SUPPRESSMSGBOXES /DIR=... flags), which
  avoids the two things that would make this "just like a real
  install" (a visible installer UI to click through, and needing admin
  to write into Program Files) -- but it is still fundamentally running
  a third-party installer binary, not extracting a plain archive.
- Linux/macOS: there is no portable build at all -- installing
  tesseract there for real means an actual system package-manager
  operation (`apt`/`dnf`/`brew`), which needs its own real privileges
  this app has no business acquiring on someone's behalf. Automatic
  download/install is NOT offered for either -- see
  is_supported_platform below -- the person is pointed at the right
  package-manager command instead, exactly like ffmpeg_installer.py's
  own macOS branch already does for ffmpeg.

Also worth restating plainly: the specific UB-Mannheim download URL
this relies on has, in the past, intermittently returned HTTP 403 to
automated (non-browser) requests -- a previous attempt at this exact
feature was reverted over exactly that. This module doesn't paper over
that risk; download_and_install_tesseract fails the same clean,
already-worded-for-the-UI way ffmpeg_installer.py's own download
failure does (see its docstring) rather than hanging or crashing, and
the "Download Tesseract" button this wires into (see webui_app.py)
surfaces that error text directly, same as ffmpeg's button already
does. If the URL is unreachable when someone actually clicks it, this
degrades to "here's a clear error, install tesseract yourself" --
never a silent, invisible background attempt (this is only ever
triggered by that explicit button click, exactly like ffmpeg's own,
never automatically).
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional, Tuple

from .paths import TESSERACT_DIR, ensure_tesseract_dir

# UB-Mannheim's own stable "latest" redirect for their 64-bit Windows
# installer -- see this module's own docstring for the real, known
# risk that this can return HTTP 403 to a non-browser request; handled
# as a clean download failure below, not assumed to always work.
_WINDOWS_INSTALLER_URL = (
    "https://github.com/UB-Mannheim/tesseract/releases/latest/download/"
    "tesseract-ocr-w64-setup.exe"
)

_EXE_NAME = "tesseract.exe" if platform.system() == "Windows" else "tesseract"


def is_supported_platform() -> bool:
    """Windows only -- see this module's own docstring for why Linux/
    macOS have no equivalent portable install here at all (a real
    package-manager operation is the only genuine install path on
    either, same as ocr.py's own find_tesseract docstring already
    explains)."""
    return platform.system() == "Windows"


def find_bundled_tesseract() -> Optional[Path]:
    """Path to a previously self-installed tesseract binary under
    TESSERACT_DIR, if one exists -- checked by ocr.py's own
    find_tesseract() before falling back to PATH/the standard Program
    Files locations, same "self-managed download wins once it exists"
    precedence find_bundled_ffmpeg already established for ffmpeg."""
    if not TESSERACT_DIR.is_dir():
        return None
    for candidate in sorted(TESSERACT_DIR.rglob(_EXE_NAME)):
        if candidate.is_file():
            return candidate
    return None


def download_and_install_tesseract(
    progress_callback: Optional[Callable[[int, str], None]] = None,
) -> Tuple[bool, str]:
    """Downloads UB-Mannheim's Windows installer and runs it silently
    into TESSERACT_DIR (no admin needed -- a non-Program-Files install
    directory doesn't trigger Windows' own UAC elevation prompt the
    way installing into Program Files would). Returns (ok, message)
    exactly like ffmpeg_installer.py's own download_and_install_ffmpeg
    -- message is the resulting binary's path on success, or a plain,
    already-UI-worded error otherwise.

    progress_callback, if given, is called with (percent: 0-100,
    stage: "downloading"/"installing") -- "installing" covers the
    silent-installer subprocess itself, which (like ffmpeg's own
    "extracting" stage) has no meaningful per-byte progress of its
    own, so percent stays frozen at 100 for that whole stage.

    Safe to call again later -- any previous install under
    TESSERACT_DIR is removed first, same "one self-managed copy, not
    an ever-growing pile of them" contract as ffmpeg's own."""
    system = platform.system()
    if system != "Windows":
        return False, (
            "Automatic download isn't available for "
            f"{system}. Install tesseract with your system package "
            "manager instead -- e.g. `sudo apt install tesseract-ocr` on "
            "Debian/Ubuntu, or `brew install tesseract` on macOS -- and "
            "make sure it's on your PATH."
        )

    install_dir = ensure_tesseract_dir()
    for child in install_dir.iterdir():
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)

    installer_path = install_dir / "tesseract-ocr-w64-setup.exe"

    def _report(percent: int, stage: str):
        if progress_callback is not None:
            try:
                progress_callback(percent, stage)
            except Exception:
                pass  # a broken progress UI must never abort the install itself

    try:
        with urllib.request.urlopen(_WINDOWS_INSTALLER_URL, timeout=30) as response:
            total = int(response.headers.get("Content-Length", 0) or 0)
            downloaded = 0
            last_percent = -1
            with installer_path.open("wb") as f:
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total > 0:
                        percent = min(99, int(downloaded * 100 / total))
                        if percent != last_percent:
                            _report(percent, "downloading")
                            last_percent = percent
    except (urllib.error.URLError, OSError) as e:
        installer_path.unlink(missing_ok=True)
        return False, (
            f"Download failed: {e}. UB-Mannheim's tesseract installer has been known to "
            "intermittently reject automated downloads -- if this keeps happening, download "
            "and run the installer yourself from https://github.com/UB-Mannheim/tesseract/wiki.")

    _report(100, "installing")
    try:
        # Inno Setup's own documented silent-install flags -- /DIR
        # points the install at TESSERACT_DIR instead of the
        # installer's own Program Files default (the actual reason
        # this never needs admin: UAC elevation is triggered by the
        # TARGET directory, not the installer itself), /VERYSILENT +
        # /SUPPRESSMSGBOXES skips every UI prompt/dialog the installer
        # would otherwise show, and /NORESTART prevents it from ever
        # trying to reboot the machine on this app's behalf.
        subprocess.run(
            [str(installer_path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
             f"/DIR={install_dir}"],
            check=True, timeout=300,
        )
    except (subprocess.SubprocessError, OSError) as e:
        return False, f"Installer failed to run: {e}"
    finally:
        installer_path.unlink(missing_ok=True)

    exe_path = find_bundled_tesseract()
    if exe_path is None:
        return False, (
            "Installed, but couldn't find a tesseract binary afterward. This usually "
            "means the installer changed its own internal layout -- please report this.")
    return True, str(exe_path)
