"""Tests for ffmpeg_installer.py. Deliberately doesn't exercise the
real network download in every test (the actual archives are
100-170MB) -- download_and_install_ffmpeg's own network/extraction
logic is tested against a small, locally-built substitute archive by
monkeypatching _DOWNLOAD_URLS to point at a "file://" URL instead, with
one separate, explicitly-marked test that does hit the real URL to
confirm it's still genuinely reachable and shaped the way this module
assumes.
"""

import platform
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from memory_asst import ffmpeg_installer


@pytest.fixture(autouse=True)
def isolated_ffmpeg_dir(tmp_path, monkeypatch):
    fake_dir = tmp_path / "ffmpeg"
    monkeypatch.setattr(ffmpeg_installer, "FFMPEG_DIR", fake_dir)
    monkeypatch.setattr(ffmpeg_installer, "ensure_ffmpeg_dir",
                         lambda: fake_dir.mkdir(parents=True, exist_ok=True) or fake_dir)
    yield fake_dir


def _make_zip_archive(path: Path, exe_name: str):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"ffmpeg-fake-build/bin/{exe_name}", "#!/bin/sh\necho fake ffmpeg\n")
        z.writestr("ffmpeg-fake-build/README.txt", "not a real build")


def _make_tar_xz_archive(path: Path, exe_name: str):
    inner = path.parent / "_staging"
    inner.mkdir()
    bin_dir = inner / "ffmpeg-fake-build" / "bin"
    bin_dir.mkdir(parents=True)
    exe = bin_dir / exe_name
    exe.write_text("#!/bin/sh\necho fake ffmpeg\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    with tarfile.open(path, "w:xz") as t:
        t.add(inner / "ffmpeg-fake-build", arcname="ffmpeg-fake-build")


# -- find_bundled_ffmpeg -----------------------------------------------------

def test_find_bundled_ffmpeg_none_when_dir_missing(isolated_ffmpeg_dir):
    assert ffmpeg_installer.find_bundled_ffmpeg() is None


def test_find_bundled_ffmpeg_finds_binary_nested_arbitrarily_deep(isolated_ffmpeg_dir):
    exe_name = ffmpeg_installer._EXE_NAME
    nested = isolated_ffmpeg_dir / "some-build-name" / "bin"
    nested.mkdir(parents=True)
    exe_path = nested / exe_name
    exe_path.write_text("fake")

    found = ffmpeg_installer.find_bundled_ffmpeg()
    assert found == exe_path


def test_find_bundled_ffmpeg_ignores_directories_named_like_the_binary(isolated_ffmpeg_dir):
    exe_name = ffmpeg_installer._EXE_NAME
    (isolated_ffmpeg_dir / exe_name).mkdir(parents=True)  # a dir, not a file
    assert ffmpeg_installer.find_bundled_ffmpeg() is None


# -- is_supported_platform ---------------------------------------------------

def test_is_supported_platform_matches_download_urls_dict():
    # Whatever this test machine's real platform is, the two should
    # always agree with each other.
    assert ffmpeg_installer.is_supported_platform() == (
        platform.system() in ffmpeg_installer._DOWNLOAD_URLS)


def test_is_supported_platform_false_for_made_up_os(monkeypatch):
    monkeypatch.setattr(ffmpeg_installer.platform, "system", lambda: "AmigaOS")
    assert ffmpeg_installer.is_supported_platform() is False


# -- download_and_install_ffmpeg (against a local synthetic archive) --------

def test_download_and_install_unsupported_platform_returns_clear_error(
        isolated_ffmpeg_dir, monkeypatch):
    monkeypatch.setattr(ffmpeg_installer.platform, "system", lambda: "AmigaOS")
    ok, message = ffmpeg_installer.download_and_install_ffmpeg()
    assert ok is False
    assert "AmigaOS" in message


def test_download_and_install_macos_points_at_homebrew(isolated_ffmpeg_dir, monkeypatch):
    monkeypatch.setattr(ffmpeg_installer.platform, "system", lambda: "Darwin")
    ok, message = ffmpeg_installer.download_and_install_ffmpeg()
    assert ok is False
    assert "brew install ffmpeg" in message


def test_download_and_install_extracts_zip_and_finds_binary(
        isolated_ffmpeg_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(ffmpeg_installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(ffmpeg_installer, "_EXE_NAME", "ffmpeg.exe")

    archive = tmp_path / "fake.zip"
    _make_zip_archive(archive, "ffmpeg.exe")
    fake_url = archive.resolve().as_uri()
    monkeypatch.setitem(ffmpeg_installer._DOWNLOAD_URLS, "Windows", fake_url)

    progress_events = []
    ok, result = ffmpeg_installer.download_and_install_ffmpeg(
        progress_callback=lambda pct, stage: progress_events.append((pct, stage)))

    assert ok is True, result
    assert Path(result).name == "ffmpeg.exe"
    assert Path(result).is_file()
    # Progress should have reached 100% and reported an extraction stage.
    assert any(stage == "extracting" for _, stage in progress_events)


def test_download_and_install_extracts_tar_xz_and_sets_executable_bit(
        isolated_ffmpeg_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(ffmpeg_installer.platform, "system", lambda: "Linux")
    monkeypatch.setattr(ffmpeg_installer, "_EXE_NAME", "ffmpeg")

    archive = tmp_path / "fake.tar.xz"
    _make_tar_xz_archive(archive, "ffmpeg")
    fake_url = archive.resolve().as_uri()
    monkeypatch.setitem(ffmpeg_installer._DOWNLOAD_URLS, "Linux", fake_url)

    ok, result = ffmpeg_installer.download_and_install_ffmpeg()

    assert ok is True, result
    exe_path = Path(result)
    assert exe_path.is_file()
    assert exe_path.stat().st_mode & stat.S_IEXEC


def test_download_and_install_removes_previous_download_first(
        isolated_ffmpeg_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(ffmpeg_installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(ffmpeg_installer, "_EXE_NAME", "ffmpeg.exe")

    # A leftover directory from a hypothetical previous install.
    stale = isolated_ffmpeg_dir / "old-build" / "bin"
    stale.mkdir(parents=True)
    (stale / "ffmpeg.exe").write_text("stale binary")

    archive = tmp_path / "fake.zip"
    _make_zip_archive(archive, "ffmpeg.exe")
    fake_url = archive.resolve().as_uri()
    monkeypatch.setitem(ffmpeg_installer._DOWNLOAD_URLS, "Windows", fake_url)

    ok, result = ffmpeg_installer.download_and_install_ffmpeg()

    assert ok is True, result
    assert not (isolated_ffmpeg_dir / "old-build").exists()
    # Only the fresh copy should be found now.
    found = ffmpeg_installer.find_bundled_ffmpeg()
    assert "ffmpeg-fake-build" in str(found)


def test_download_and_install_bad_archive_returns_error_not_exception(
        isolated_ffmpeg_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(ffmpeg_installer.platform, "system", lambda: "Windows")
    bad_archive = tmp_path / "not_a_zip.zip"
    bad_archive.write_text("this is not a real zip file")
    fake_url = bad_archive.resolve().as_uri()
    monkeypatch.setitem(ffmpeg_installer._DOWNLOAD_URLS, "Windows", fake_url)

    ok, message = ffmpeg_installer.download_and_install_ffmpeg()

    assert ok is False
    assert "extract" in message.lower()


def test_download_and_install_binary_missing_from_archive_returns_error(
        isolated_ffmpeg_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(ffmpeg_installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(ffmpeg_installer, "_EXE_NAME", "ffmpeg.exe")

    archive = tmp_path / "fake.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("some-build/README.txt", "no binary in here")
    fake_url = archive.resolve().as_uri()
    monkeypatch.setitem(ffmpeg_installer._DOWNLOAD_URLS, "Windows", fake_url)

    ok, message = ffmpeg_installer.download_and_install_ffmpeg()

    assert ok is False
    assert "couldn't find" in message.lower()


# -- Real network reachability (one real, small request) ---------------------

@pytest.mark.network
def test_real_download_urls_are_reachable_and_look_like_the_right_file_type():
    """Not a full download (the real archives are 100-170MB) -- just
    enough of a range request to confirm the URLs this module actually
    ships with are still live and still point at the file type this
    module assumes (a zip for Windows, an xz-compressed tar for
    Linux), so a silent upstream change wouldn't go unnoticed forever."""
    import urllib.request

    for system, url in ffmpeg_installer._DOWNLOAD_URLS.items():
        req = urllib.request.Request(url, headers={"Range": "bytes=0-15"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status in (200, 206)
            magic = resp.read()
        if url.endswith(".zip"):
            assert magic[:2] == b"PK", f"{system}: not a zip file"
        elif url.endswith(".tar.xz"):
            assert magic[:6] == b"\xfd7zXZ\x00", f"{system}: not an xz file"
