"""
Public Access -- makes the Network API server (see expose_api.py)
reachable from the public internet, not just the local network, via a
Cloudflare Tunnel in "quick tunnel" mode (`cloudflared tunnel --url
...`). No Cloudflare account, no DNS setup, and no router port-
forwarding needed -- cloudflared opens an outbound connection to
Cloudflare's edge and gets back a random, temporary
`https://<random-words>.trycloudflare.com` URL that proxies straight
through to this app's own local server.

Why a tunnel, not "just bind 0.0.0.0 and tell the user their public
IP" (the other option this feature could have been): that only works
if the user's router/firewall already forwards the chosen port to this
machine, which most home networks don't do by default and this app has
no way to configure on their behalf. A tunnel needs nothing on the
router at all -- it works from behind NAT, exactly like a video call
does.

Deliberately account-less/"quick tunnel" mode, not a named/persistent
Cloudflare Tunnel: no login, no extra setup, matching this feature's
"turn it on when you need it, off when you don't" design (see
webui_app.py's enable_public_access -- it also isn't persisted across
app restarts, by design, for the same reason). The tradeoff, clearly
documented by Cloudflare itself and surfaced in this app's own UI copy,
is no uptime guarantee and a URL that changes every time it's
(re)started.

Binary management mirrors ffmpeg_installer.py's own approach as
closely as possible (self-contained download into this app's own data
directory, no admin/system PATH changes, safe to re-run) -- see that
module's docstring for the fuller reasoning, which applies unchanged
here.
"""

from __future__ import annotations

import platform
import re
import shutil
import stat
import subprocess
import tarfile
import threading
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Callable, Optional, Tuple

from .paths import TUNNEL_DIR, ensure_tunnel_dir

# cloudflare/cloudflared publishes stable per-platform asset names
# under its GitHub releases -- "latest/download/<name>" always
# resolves to whichever release is current, the same "no GitHub API
# call needed" convenience BtbN's ffmpeg builds offer (see
# ffmpeg_installer.py). Windows/Linux ship a bare, ready-to-run
# executable; macOS ships a .tgz (Cloudflare's own choice, not this
# app's) that needs one extra unpack step -- see
# download_and_install_cloudflared's own branch for that.
_BASE_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
_DOWNLOAD_ASSETS = {
    ("Windows", "amd64"): "cloudflared-windows-amd64.exe",
    ("Windows", "x86"): "cloudflared-windows-386.exe",
    ("Linux", "amd64"): "cloudflared-linux-amd64",
    ("Linux", "arm64"): "cloudflared-linux-arm64",
    ("Linux", "arm"): "cloudflared-linux-arm",
    ("Darwin", "amd64"): "cloudflared-darwin-amd64.tgz",
    ("Darwin", "arm64"): "cloudflared-darwin-arm64.tgz",
}

_EXE_NAME = "cloudflared.exe" if platform.system() == "Windows" else "cloudflared"

# cloudflared prints its assigned quick-tunnel URL to stderr, framed
# in a decorative box, as part of ordinary human-readable log output
# -- there is no machine-readable flag/file for this in quick-tunnel
# mode (a *named* tunnel, which needs a Cloudflare account, could use
# the API instead, but that's deliberately not what this feature
# uses -- see this module's own docstring). Matching just the URL
# itself, not the surrounding box-drawing characters, is robust to
# Cloudflare changing that decoration's exact formatting later.
# cloudflared's own real quick-tunnel subdomains are always a random,
# multi-word, hyphenated name (e.g. "brave-plans-emerging-turks") --
# never literally "api". The (?!api\.) negative lookahead excludes
# that one specific case: Cloudflare's own API endpoint,
# api.trycloudflare.com, which cloudflared's own error output quotes
# directly on a real registration failure (confirmed directly: "Post
# \"https://api.trycloudflare.com/tunnel\": dial tcp: lookup
# api.trycloudflare.com: no such host" -- a real DNS-resolution
# failure). Without this exclusion, that exact error line matched this
# regex and got treated as a genuine, successful tunnel URL: public_url
# ended up set to that non-functional address, which then (a) silently
# suppressed the real error ever being recorded at all -- see
# _read_output's own "if not self._public_url" guard below, which
# never even ran once public_url looked non-empty -- and (b) still
# never actually displayed anything, since the UI only shows a public
# address once pa.running is ALSO true, which it wasn't (the process
# had already exited). The net effect looked exactly like: a message
# flashes briefly, nothing ever shows, and nothing ever explains why --
# every symptom reported, all from one over-eager regex match.
_QUICK_TUNNEL_URL_RE = re.compile(r"https://(?!api\.)[a-zA-Z0-9-]+\.trycloudflare\.com")


def _current_platform_key() -> Tuple[str, str]:
    system = platform.system()
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64"):
        arch = "amd64"
    elif machine in ("arm64", "aarch64"):
        arch = "arm64"
    elif machine in ("i386", "i686", "x86"):
        arch = "x86"
    elif machine.startswith("arm"):
        arch = "arm"
    else:
        arch = machine
    return system, arch


def is_supported_platform() -> bool:
    return _current_platform_key() in _DOWNLOAD_ASSETS


def find_bundled_cloudflared() -> Optional[Path]:
    """Path to a previously self-downloaded cloudflared binary under
    TUNNEL_DIR, if one exists -- checked by find_cloudflared() below
    *before* falling back to searching PATH, so once someone's used
    the download button here, it keeps being found on every future
    launch without needing PATH touched at all."""
    if not TUNNEL_DIR.is_dir():
        return None
    for candidate in sorted(TUNNEL_DIR.rglob(_EXE_NAME)):
        if candidate.is_file():
            return candidate
    return None


def find_cloudflared() -> Optional[Path]:
    """A self-downloaded copy (see download_and_install_cloudflared)
    is preferred over one already on PATH, purely so a version this
    app downloaded itself -- known to be a plain, single-purpose
    binary, not e.g. a shell wrapper/shim some package managers
    install under the same name -- is used consistently once it
    exists, the same preference order find_bundled_ffmpeg's own
    caller (screen_recorder.py's find_ffmpeg) uses."""
    bundled = find_bundled_cloudflared()
    if bundled is not None:
        return bundled
    on_path = shutil.which(_EXE_NAME)
    return Path(on_path) if on_path else None


def download_and_install_cloudflared(
    progress_callback: Optional[Callable[[int, str], None]] = None,
) -> Tuple[bool, str]:
    """Downloads cloudflared for the current OS/architecture into
    TUNNEL_DIR. Returns (ok, message) -- message is either the
    resulting binary's path (ok=True) or a human-readable error
    (ok=False), already worded to show directly in the UI.

    progress_callback, if given, is called with (percent: 0-100,
    stage: "downloading"/"extracting") -- see
    ffmpeg_installer.download_and_install_ffmpeg's own docstring for
    the exact same convention, mirrored here unchanged.

    Safe to call again later -- any previous download under
    TUNNEL_DIR is removed first.
    """
    key = _current_platform_key()
    asset_name = _DOWNLOAD_ASSETS.get(key)
    if asset_name is None:
        system, arch = key
        return False, (
            f"Automatic download isn't available for {system} ({arch}). "
            f"Install cloudflared yourself from "
            f"https://github.com/cloudflare/cloudflared/releases and make "
            f"sure it's on your PATH.")

    tunnel_dir = ensure_tunnel_dir()
    for child in tunnel_dir.iterdir():
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)

    url = _BASE_URL + asset_name
    download_path = tunnel_dir / asset_name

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
            with download_path.open("wb") as f:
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
        download_path.unlink(missing_ok=True)
        return False, f"Download failed: {e}"

    _report(100, "extracting" if asset_name.endswith(".tgz") else "downloading")

    if asset_name.endswith(".tgz"):
        # Only macOS's asset is packaged this way -- see this
        # module's own _DOWNLOAD_ASSETS. Same PEP 706 filter="data"
        # preference (falling back to plain extractall on an
        # interpreter without it) as ffmpeg_installer.py.
        try:
            with tarfile.open(download_path, "r:gz") as t:
                try:
                    t.extractall(tunnel_dir, filter="data")
                except TypeError:
                    t.extractall(tunnel_dir)
        except (tarfile.TarError, OSError) as e:
            return False, f"Could not extract the downloaded archive: {e}"
        finally:
            download_path.unlink(missing_ok=True)
    else:
        # Windows/Linux assets are already the bare binary -- just
        # needs the right final filename (_EXE_NAME) so
        # find_bundled_cloudflared's own glob finds it.
        final_path = tunnel_dir / _EXE_NAME
        if download_path != final_path:
            download_path.rename(final_path)

    exe_path = find_bundled_cloudflared()
    if exe_path is None:
        return False, (
            "Downloaded successfully, but couldn't find a cloudflared "
            "binary afterward. This usually means the download source "
            "changed its build layout -- please report this.")

    if platform.system() != "Windows":
        mode = exe_path.stat().st_mode
        exe_path.chmod(mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    return True, str(exe_path)


class QuickTunnel:
    """Runs `cloudflared tunnel --url http://127.0.0.1:<port>` as a
    background subprocess and extracts the public
    https://*.trycloudflare.com URL it gets assigned from its own log
    output. One instance manages at most one running tunnel process at
    a time -- start() while already running is a no-op (returns the
    existing state), matching LocalMediaServer/ExposeApiServer's own
    idempotent start() convention elsewhere in this app.

    Deliberately no reconnect-on-crash logic: if the subprocess dies
    (network blip, cloudflared itself crashing), is_running() simply
    starts reporting False and the public URL along with it -- the UI
    surfaces that as "Public access stopped unexpectedly" rather than
    silently retrying forever in the background, since a *new* tunnel
    also means a *new*, different URL, which is exactly the kind of
    thing that shouldn't happen invisibly out from under whoever
    already shared the old one.
    """

    def __init__(self):
        self._process: Optional[subprocess.Popen] = None
        self._public_url: str = ""
        self._reader_thread: Optional[threading.Thread] = None
        self._error: str = ""
        self._lock = threading.Lock()

    def start(self, local_port: int) -> Tuple[bool, str]:
        """Returns (ok, error). ok=True means the subprocess launched
        successfully -- NOT that a public URL has been assigned yet,
        which happens asynchronously a moment later (see
        wait_for_url). Call is_running()/public_url after this to
        follow along, the same "kicked off, check back for the
        result" shape _local_media_server.start() and friends use."""
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return True, ""  # already running

            cloudflared = find_cloudflared()
            if cloudflared is None:
                return False, (
                    "cloudflared wasn't found. Download it first (see the "
                    "Public Access section), or install it yourself and "
                    "make sure it's on your PATH.")

            self._public_url = ""
            self._error = ""
            try:
                self._process = subprocess.Popen(
                    [str(cloudflared), "tunnel", "--url",
                     f"http://127.0.0.1:{local_port}", "--no-autoupdate"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1,
                )
            except OSError as e:
                return False, f"Could not start cloudflared: {e}"

            self._reader_thread = threading.Thread(
                target=self._read_output, daemon=True, name="memory_asst-tunnel-reader")
            self._reader_thread.start()
            return True, ""

    def _read_output(self):
        process = self._process
        if process is None or process.stdout is None:
            return
        # Keeps only the last couple of non-empty output lines, not
        # the whole transcript -- cloudflared's own real failure
        # reason (a DNS lookup failing, a network block, ...) is
        # always right at the end, immediately before it exits, and
        # keeping just this rather than everything avoids needing any
        # unbounded buffer for a process that could in principle run
        # for hours first. Reported real-world case this closes: a
        # generic "exited unexpectedly" message was all that ever
        # showed anywhere, even though cloudflared's own real output
        # ("failed to request quick Tunnel: ... dial tcp: lookup
        # api.trycloudflare.com: no such host" -- a DNS resolution
        # failure, confirmed directly by running the same binary and
        # command by hand) would have pointed straight at the real,
        # external cause instead of leaving it a mystery.
        recent_lines: deque = deque(maxlen=2)
        for line in process.stdout:
            if not self._public_url:
                match = _QUICK_TUNNEL_URL_RE.search(line)
                if match:
                    with self._lock:
                        self._public_url = match.group(0)
            stripped = line.strip()
            if stripped:
                recent_lines.append(stripped)
        # Stream ended -- either stop() closed it, or the process
        # exited on its own (crash, network loss). Either way, a
        # nonzero exit that never produced a URL is worth surfacing
        # as an error rather than just silently reporting "not
        # running" with no explanation.
        process.wait()
        with self._lock:
            if not self._public_url and process.returncode not in (0, None) \
                    and self._process is process:
                detail = f" Last output: {' | '.join(recent_lines)}" if recent_lines else ""
                dns_hint = ""
                # Confirmed real case: cloudflared's own output on a DNS
                # resolution failure includes "lookup <host>: no such
                # host" -- a distinct, recognizable Go/OS-resolver error
                # shape, not something this app is guessing at. Checked
                # against the raw recent-lines text (not just the final
                # message) since this phrase can appear on either of the
                # last two captured lines depending on exactly how
                # cloudflared worded that particular failure. Appending a
                # specific, actionable hint here -- right where the
                # person will actually see it, at the moment it matters
                # -- rather than only as a static paragraph elsewhere in
                # the section they'd have to already know to go read.
                combined_output = " ".join(recent_lines).lower()
                if "no such host" in combined_output or "lookup" in combined_output:
                    dns_hint = (
                        " This looks like a DNS problem on this computer -- "
                        "something (your router, ISP, antivirus, or a work/"
                        "school network) is blocking or failing to resolve "
                        "trycloudflare.com. Try switching this computer's DNS "
                        "server to 1.1.1.1 or 8.8.8.8 and enabling this again.")
                self._error = (
                    f"cloudflared exited unexpectedly (code {process.returncode}) "
                    f"before a public URL was assigned.{detail}{dns_hint}")

    def get_pid(self) -> Optional[int]:
        """The `cloudflared` child process's own PID, if one is
        currently running -- None otherwise. Used by uninstall_app's
        own extra-PIDs safety net (see uninstall.py) so the uninstall
        helper waits for this process too, not just the main app
        itself, before touching any files. A public accessor rather
        than reaching into self._process directly from outside this
        class, the same reasoning any other module boundary here
        gets."""
        with self._lock:
            return self._process.pid if self._process is not None else None

    def stop(self):
        with self._lock:
            process = self._process
            self._process = None
            self._public_url = ""
            self._error = ""
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()

    def is_running(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    @property
    def public_url(self) -> str:
        with self._lock:
            return self._public_url

    @property
    def error(self) -> str:
        with self._lock:
            return self._error
