"""Tests for tunnel.py. Like test_ffmpeg_installer.py, the real
network download is only exercised by one explicitly-marked test
(download_and_install_cloudflared against a small local file://
substitute otherwise) -- QuickTunnel's subprocess management is
exercised against a small fake "cloudflared" script instead of the
real ~40MB binary.
"""

import platform
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from memory_asst import tunnel


@pytest.fixture(autouse=True)
def isolated_tunnel_dir(tmp_path, monkeypatch):
    fake_dir = tmp_path / "tunnel"
    monkeypatch.setattr(tunnel, "TUNNEL_DIR", fake_dir)
    monkeypatch.setattr(tunnel, "ensure_tunnel_dir",
                         lambda: fake_dir.mkdir(parents=True, exist_ok=True) or fake_dir)
    yield fake_dir


# -- find_bundled_cloudflared / find_cloudflared -----------------------------

def test_find_bundled_cloudflared_none_when_dir_missing(isolated_tunnel_dir):
    assert tunnel.find_bundled_cloudflared() is None


def test_find_bundled_cloudflared_finds_binary_nested_arbitrarily_deep(isolated_tunnel_dir):
    exe_name = tunnel._EXE_NAME
    nested = isolated_tunnel_dir / "some-subdir"
    nested.mkdir(parents=True)
    exe_path = nested / exe_name
    exe_path.write_text("fake")

    assert tunnel.find_bundled_cloudflared() == exe_path


def test_find_cloudflared_prefers_bundled_over_path(isolated_tunnel_dir, monkeypatch):
    isolated_tunnel_dir.mkdir(parents=True, exist_ok=True)
    exe_path = isolated_tunnel_dir / tunnel._EXE_NAME
    exe_path.write_text("fake")
    monkeypatch.setattr(tunnel.shutil, "which", lambda name: "/usr/bin/cloudflared")

    assert tunnel.find_cloudflared() == exe_path


def test_find_cloudflared_falls_back_to_path(isolated_tunnel_dir, monkeypatch):
    monkeypatch.setattr(tunnel.shutil, "which", lambda name: "/usr/bin/cloudflared")
    assert tunnel.find_cloudflared() == Path("/usr/bin/cloudflared")


def test_find_cloudflared_none_when_neither_exists(isolated_tunnel_dir, monkeypatch):
    monkeypatch.setattr(tunnel.shutil, "which", lambda name: None)
    assert tunnel.find_cloudflared() is None


# -- is_supported_platform ---------------------------------------------------

def test_is_supported_platform_matches_current_machine():
    assert tunnel.is_supported_platform() == (
        tunnel._current_platform_key() in tunnel._DOWNLOAD_ASSETS)


def test_is_supported_platform_false_for_made_up_arch(monkeypatch):
    monkeypatch.setattr(tunnel.platform, "machine", lambda: "made-up-arch")
    monkeypatch.setattr(tunnel.platform, "system", lambda: "SomeOS")
    assert tunnel.is_supported_platform() is False


# -- download_and_install_cloudflared (against a local synthetic file) ------

def test_download_unsupported_platform_returns_clear_error(isolated_tunnel_dir, monkeypatch):
    monkeypatch.setattr(tunnel.platform, "system", lambda: "SomeOS")
    monkeypatch.setattr(tunnel.platform, "machine", lambda: "made-up-arch")
    ok, message = tunnel.download_and_install_cloudflared()
    assert ok is False
    assert "SomeOS" in message


def test_download_and_install_bare_binary_asset(isolated_tunnel_dir, monkeypatch, tmp_path):
    """Windows/Linux assets are a bare executable, not an archive --
    this exercises that path against a small local file:// stand-in."""
    fake_binary = tmp_path / "cloudflared-linux-amd64"
    fake_binary.write_text("#!/bin/sh\necho fake cloudflared\n")

    monkeypatch.setattr(tunnel, "_current_platform_key", lambda: ("Linux", "amd64"))
    monkeypatch.setattr(tunnel, "_BASE_URL", f"file://{tmp_path}/")

    progress = []
    ok, result = tunnel.download_and_install_cloudflared(
        progress_callback=lambda p, s: progress.append((p, s)))

    assert ok is True, result
    exe_path = Path(result)
    assert exe_path.is_file()
    assert exe_path.name == tunnel._EXE_NAME
    if platform.system() != "Windows":
        assert exe_path.stat().st_mode & stat.S_IEXEC


def test_download_and_install_macos_tgz_asset(isolated_tunnel_dir, monkeypatch, tmp_path):
    """macOS's asset is a .tgz needing one extra unpack step."""
    exe_name = "cloudflared"
    staging = tmp_path / "_staging"
    staging.mkdir()
    inner_exe = staging / exe_name
    inner_exe.write_text("#!/bin/sh\necho fake cloudflared\n")
    inner_exe.chmod(inner_exe.stat().st_mode | stat.S_IEXEC)

    archive_path = tmp_path / "cloudflared-darwin-amd64.tgz"
    with tarfile.open(archive_path, "w:gz") as t:
        t.add(inner_exe, arcname=exe_name)

    monkeypatch.setattr(tunnel, "_current_platform_key", lambda: ("Darwin", "amd64"))
    monkeypatch.setattr(tunnel.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(tunnel, "_BASE_URL", f"file://{tmp_path}/")

    ok, result = tunnel.download_and_install_cloudflared()
    assert ok is True, result
    assert Path(result).is_file()


def test_download_removes_previous_attempt_first(isolated_tunnel_dir, monkeypatch, tmp_path):
    stale = isolated_tunnel_dir
    stale.mkdir(parents=True, exist_ok=True)
    stale_file = stale / "leftover.txt"
    stale_file.write_text("old junk from a previous attempt")

    fake_binary = tmp_path / "cloudflared-linux-amd64"
    fake_binary.write_text("fake")
    monkeypatch.setattr(tunnel, "_current_platform_key", lambda: ("Linux", "amd64"))
    monkeypatch.setattr(tunnel, "_BASE_URL", f"file://{tmp_path}/")

    tunnel.download_and_install_cloudflared()
    assert not stale_file.exists()


@pytest.mark.network
def test_download_url_is_actually_reachable():
    """One real-network check (not run against a local substitute)
    that the GitHub releases URL this module assumes still resolves
    the way it expects, for whatever this test machine's own
    platform/arch is."""
    import urllib.request
    key = tunnel._current_platform_key()
    asset_name = tunnel._DOWNLOAD_ASSETS.get(key)
    if asset_name is None:
        pytest.skip(f"No download asset mapped for this platform: {key}")
    url = tunnel._BASE_URL + asset_name
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=15) as resp:
        assert resp.status == 200


# -- QuickTunnel (against a fake cloudflared script, not the real binary) ---

def _make_fake_cloudflared(tmp_path, behavior: str) -> Path:
    """behavior:
      "success"        -- prints a realistic quick-tunnel URL block,
                           then idles (simulating a long-running,
                           healthy tunnel).
      "fail"           -- prints nothing useful and exits nonzero
                           quickly (simulating a registration failure).
      "fail_with_detail" -- exits nonzero after printing realistic
                           real-world cloudflared failure output (the
                           same shape confirmed directly from a real
                           cloudflared binary hitting a DNS resolution
                           failure: "dial tcp: lookup
                           api.trycloudflare.com: no such host") --
                           used to confirm that real, specific detail
                           actually reaches QuickTunnel.error, not just
                           a generic "exited unexpectedly" message.
    """
    script = tmp_path / "fake_cloudflared.py"
    if behavior == "success":
        script.write_text(
            "import sys, time\n"
            "print('2024-01-01T00:00:00Z INF some log line', flush=True)\n"
            "print('2024-01-01T00:00:00Z INF |  https://fake-words-1234.trycloudflare.com  |', flush=True)\n"
            "time.sleep(30)\n"
        )
    elif behavior == "fail_with_detail":
        script.write_text(
            "import sys\n"
            "print('2026-01-01T00:00:00Z INF Requesting new quick Tunnel on trycloudflare.com...', flush=True)\n"
            "print('failed to request quick Tunnel: Post \"https://api.trycloudflare.com/tunnel\": "
            "dial tcp: lookup api.trycloudflare.com: no such host', flush=True)\n"
            "sys.exit(1)\n"
        )
    else:
        script.write_text(
            "import sys\n"
            "print('some error happened', file=sys.stderr, flush=True)\n"
            "sys.exit(1)\n"
        )
    # Wraps the python script so QuickTunnel.start's subprocess.Popen
    # (which invokes find_cloudflared()'s result directly as an
    # executable, not via `python <script>`) can still run it.
    wrapper = tmp_path / "cloudflared"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return wrapper


def test_quick_tunnel_extracts_public_url_on_success(tmp_path, monkeypatch):
    fake = _make_fake_cloudflared(tmp_path, "success")
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: fake)

    qt = tunnel.QuickTunnel()
    ok, err = qt.start(12345)
    assert ok is True, err

    for _ in range(50):
        if qt.public_url:
            break
        time.sleep(0.1)

    assert qt.public_url == "https://fake-words-1234.trycloudflare.com"
    assert qt.is_running() is True
    qt.stop()
    assert qt.is_running() is False


def test_quick_tunnel_surfaces_error_when_process_exits_without_a_url(tmp_path, monkeypatch):
    fake = _make_fake_cloudflared(tmp_path, "fail")
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: fake)

    qt = tunnel.QuickTunnel()
    ok, err = qt.start(12345)
    assert ok is True, err

    for _ in range(50):
        if not qt.is_running():
            break
        time.sleep(0.1)

    assert qt.public_url == ""
    assert "exited unexpectedly" in qt.error


def test_quick_tunnel_error_includes_cloudflared_own_real_output(tmp_path, monkeypatch):
    """Reported real-world gap this closes: the generic "exited
    unexpectedly" message alone gave no way to tell WHY without
    running cloudflared by hand separately -- confirmed directly that
    doing so (a real cloudflared binary, same command this app runs)
    revealed a DNS resolution failure ("no such host") that the app
    itself was silently discarding. QuickTunnel.error must now include
    cloudflared's own actual last output, not just a generic
    templated sentence, so this is diagnosable from inside the app."""
    fake = _make_fake_cloudflared(tmp_path, "fail_with_detail")
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: fake)

    qt = tunnel.QuickTunnel()
    ok, err = qt.start(12345)
    assert ok is True, err

    for _ in range(50):
        if not qt.is_running():
            break
        time.sleep(0.1)

    assert qt.public_url == ""
    assert "exited unexpectedly" in qt.error
    assert "Last output:" in qt.error
    assert "no such host" in qt.error
    assert "api.trycloudflare.com" in qt.error


def test_quick_tunnel_error_adds_dns_hint_for_a_real_dns_failure(tmp_path, monkeypatch):
    """Reported real case, confirmed and fixed end to end: a DNS
    resolution failure on the person's own machine (their router,
    ISP, antivirus, or a work/school network silently blocking or
    failing to resolve trycloudflare.com) is a distinct, recognizable
    failure shape ("lookup <host>: no such host") -- worth a specific,
    actionable hint appended right where the person will actually see
    it (the real-time error), not just left as a static paragraph
    elsewhere in the section they'd have to already know to go read."""
    fake = _make_fake_cloudflared(tmp_path, "fail_with_detail")
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: fake)

    qt = tunnel.QuickTunnel()
    ok, err = qt.start(12345)
    assert ok is True, err

    for _ in range(50):
        if not qt.is_running():
            break
        time.sleep(0.1)

    assert "DNS problem" in qt.error
    assert "1.1.1.1" in qt.error
    assert "8.8.8.8" in qt.error


def test_quick_tunnel_error_no_dns_hint_for_an_unrelated_failure(tmp_path, monkeypatch):
    """The hint must only appear for a genuine DNS-shaped failure --
    an unrelated crash/error must not get a misleading DNS suggestion
    tacked onto it."""
    fake = _make_fake_cloudflared(tmp_path, "fail")
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: fake)

    qt = tunnel.QuickTunnel()
    ok, err = qt.start(12345)
    assert ok is True, err

    for _ in range(50):
        if not qt.is_running():
            break
        time.sleep(0.1)

    assert "DNS problem" not in qt.error


def test_quick_tunnel_error_detail_only_keeps_the_last_couple_lines(tmp_path, monkeypatch):
    """The real failure reason is always right at the end of
    cloudflared's own output, immediately before it exits -- keeping
    only the last couple of lines (not the whole transcript) is a
    deliberate bound, not an accident. Confirms a long run of earlier,
    irrelevant lines doesn't end up in the final error message."""
    script = tmp_path / "fake_cloudflared.py"
    script.write_text(
        "import sys\n"
        "for i in range(20):\n"
        "    print(f'irrelevant startup line {i}', flush=True)\n"
        "print('the real final error line', flush=True)\n"
        "sys.exit(1)\n"
    )
    wrapper = tmp_path / "cloudflared"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: wrapper)

    qt = tunnel.QuickTunnel()
    ok, err = qt.start(12345)
    assert ok is True, err

    for _ in range(50):
        if not qt.is_running():
            break
        time.sleep(0.1)

    assert "the real final error line" in qt.error
    assert "irrelevant startup line 0" not in qt.error


def test_quick_tunnel_missing_binary_returns_clear_error(monkeypatch):
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: None)
    qt = tunnel.QuickTunnel()
    ok, err = qt.start(12345)
    assert ok is False
    assert "cloudflared wasn't found" in err


def test_quick_tunnel_start_is_idempotent_while_running(tmp_path, monkeypatch):
    fake = _make_fake_cloudflared(tmp_path, "success")
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: fake)

    qt = tunnel.QuickTunnel()
    ok1, _ = qt.start(12345)
    ok2, _ = qt.start(12345)
    assert ok1 is True and ok2 is True
    qt.stop()


def test_quick_tunnel_stop_when_never_started_is_a_no_op():
    qt = tunnel.QuickTunnel()
    qt.stop()  # must not raise
    assert qt.is_running() is False
