"""
Automatic ffmpeg download/installation -- so a regular user hitting
"ffmpeg wasn't found" doesn't have to go find, download, extract, and
manually add ffmpeg to PATH themselves. Downloads a real, actively-
maintained static build (BtbN/FFmpeg-Builds on GitHub -- widely used,
no login/API key needed, includes both Windows and Linux static
binaries with no further system dependencies) directly into this
app's own data directory (see paths.py's FFMPEG_DIR) and extracts it
there. Nothing is installed system-wide: no admin/sudo privileges are
needed, no system PATH is modified, and nothing outside FFMPEG_DIR is
touched. Uninstalling is just deleting that one folder.

macOS is deliberately not covered here -- BtbN doesn't publish macOS
builds (Apple's own code-signing/notarization requirements make a
generic unsigned static binary a much rockier experience there than on
Windows/Linux), so a macOS user is pointed at Homebrew instead (see
download_and_install_ffmpeg's own "unsupported platform" branch).
"""

from __future__ import annotations

import platform
import shutil
import stat
import tarfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional, Tuple

from .paths import FFMPEG_DIR, ensure_ffmpeg_dir

# BtbN/FFmpeg-Builds publishes rolling "latest" static builds under
# these exact, stable filenames (not versioned in the URL itself) --
# specifically so a stable link like this always resolves to whatever
# the current latest build is, without needing the GitHub API (which
# is both an extra request and subject to a much lower rate limit for
# unauthenticated callers than a plain file download is). "gpl" (not
# "lgpl") is the full-featured build variant; "shared" builds are
# skipped in favor of the self-contained "static-linked" ones so the
# extracted ffmpeg binary doesn't need any accompanying .dll/.so files
# alongside it to run.
_DOWNLOAD_URLS = {
    "Windows": "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
               "ffmpeg-master-latest-win64-gpl.zip",
    "Linux": "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
             "ffmpeg-master-latest-linux64-gpl.tar.xz",
}

_EXE_NAME = "ffmpeg.exe" if platform.system() == "Windows" else "ffmpeg"


def is_supported_platform() -> bool:
    return platform.system() in _DOWNLOAD_URLS


def find_bundled_ffmpeg() -> Optional[Path]:
    """Path to a previously self-downloaded ffmpeg binary under
    FFMPEG_DIR, if one exists -- checked by screen_recorder.py's own
    find_ffmpeg() *before* falling back to searching PATH, so once
    someone's used the download button here, it keeps being found on
    every future launch without needing PATH touched at all.

    Archives extract into their own versioned subfolder (e.g.
    "ffmpeg-master-latest-win64-gpl/bin/ffmpeg.exe"), and that
    subfolder's exact name isn't something worth hard-coding/parsing
    out of the download URL -- rglob just finds the binary wherever it
    actually ended up, however many directories deep."""
    if not FFMPEG_DIR.is_dir():
        return None
    for candidate in sorted(FFMPEG_DIR.rglob(_EXE_NAME)):
        if candidate.is_file():
            return candidate
    return None


def download_and_install_ffmpeg(
    progress_callback: Optional[Callable[[int, str], None]] = None,
) -> Tuple[bool, str]:
    """Downloads and extracts a static ffmpeg build for the current OS
    into FFMPEG_DIR. Returns (ok, message) -- message is either the
    resulting binary's path (ok=True) or a human-readable error
    (ok=False), already worded to show directly in the UI.

    progress_callback, if given, is called repeatedly during the
    download with (percent: 0-100, stage: "downloading"/"extracting")
    -- stage stays "downloading" for the whole network transfer (the
    only part with a meaningful percentage) and switches to
    "extracting" (percent frozen at 100) for the archive-unpacking
    step afterward, which doesn't have a comparable per-byte progress
    signal worth tracking.

    Safe to call again later (e.g. "reinstall"/"update") -- any
    previous download under FFMPEG_DIR is removed first, rather than
    layering a second extracted copy alongside it.
    """
    system = platform.system()
    url = _DOWNLOAD_URLS.get(system)
    if url is None:
        return False, (
            f"Automatic download isn't available for {system}. "
            + ("Install ffmpeg with Homebrew (`brew install ffmpeg`) and make "
               "sure it's on your PATH." if system == "Darwin" else
               "Install ffmpeg yourself and make sure it's on your PATH.")
        )

    ffmpeg_dir = ensure_ffmpeg_dir()
    # A previous attempt's leftovers (a prior version, or a partial/
    # failed download) shouldn't linger alongside the new one -- this
    # is meant to be the one and only self-managed ffmpeg copy, not an
    # ever-growing pile of them.
    for child in ffmpeg_dir.iterdir():
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)

    archive_path = ffmpeg_dir / Path(url).name

    def _report(percent: int, stage: str):
        if progress_callback is not None:
            try:
                progress_callback(percent, stage)
            except Exception:
                pass  # a broken progress UI must never abort the download itself

    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            total = int(response.headers.get("Content-Length", 0) or 0)
            downloaded = 0
            last_percent = -1
            with archive_path.open("wb") as f:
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
        archive_path.unlink(missing_ok=True)
        return False, f"Download failed: {e}"

    _report(100, "extracting")
    try:
        if archive_path.suffix == ".zip":
            with zipfile.ZipFile(archive_path) as z:
                z.extractall(ffmpeg_dir)
        else:
            # .tar.xz -- "r:xz" is explicit rather than relying on
            # tarfile's own "r:*" auto-detection, since auto-detection
            # only inspects the file's contents *after* already
            # committing to treating it as a tar stream, and a
            # non-.zip/.tar file reaching this branch at all would
            # already indicate something unexpected upstream worth a
            # clear error for rather than a confusing extraction
            # failure.
            with tarfile.open(archive_path, "r:xz") as t:
                try:
                    # filter="data" (PEP 706) is the safer default
                    # Python itself is moving toward from 3.14 onward
                    # -- passed explicitly here (rather than waiting
                    # for that default to change) since it's already
                    # exactly the right behavior for this: strips
                    # absolute paths/path traversal and special files
                    # out of an archive from the internet before
                    # they'd ever touch disk. Not guaranteed present
                    # on every patch release of this project's stated
                    # Python 3.9+ minimum (PEP 706 was backported, but
                    # only to specific 3.9.17+-style point releases),
                    # so an older interpreter without it just falls
                    # back to the plain, always-available extractall()
                    # instead of hard-failing the whole install.
                    t.extractall(ffmpeg_dir, filter="data")
                except TypeError:
                    t.extractall(ffmpeg_dir)
    except (zipfile.BadZipFile, tarfile.TarError, OSError) as e:
        return False, f"Could not extract the downloaded archive: {e}"
    finally:
        archive_path.unlink(missing_ok=True)

    exe_path = find_bundled_ffmpeg()
    if exe_path is None:
        return False, (
            "Downloaded and extracted successfully, but couldn't find an "
            "ffmpeg binary inside the archive. This usually means the "
            "download source changed its build layout -- please report this.")

    if system != "Windows":
        # tarfile.extractall generally does preserve the executable
        # bit from the archive's own recorded permissions, but that's
        # not guaranteed across every tar implementation/extraction
        # path -- explicitly setting it here costs nothing and removes
        # the doubt.
        mode = exe_path.stat().st_mode
        exe_path.chmod(mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    return True, str(exe_path)
