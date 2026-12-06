"""Tests for tesseract_installer.py.

Unlike ffmpeg_installer.py's own tests, this can't just point the
download URL at a local zip/tar.xz and let extraction run for real --
tesseract's own install is a real Windows installer executable run as
a subprocess (see this module's own docstring for the full "why").
So subprocess.run itself is monkeypatched to a fake that just creates
the expected on-disk binary, the same "test the plumbing, not a real
third-party installer" approach.
"""

import platform
from pathlib import Path

import pytest

from memory_asst import tesseract_installer


@pytest.fixture(autouse=True)
def isolated_tesseract_dir(tmp_path, monkeypatch):
    fake_dir = tmp_path / "tesseract"
    monkeypatch.setattr(tesseract_installer, "TESSERACT_DIR", fake_dir)
    monkeypatch.setattr(tesseract_installer, "ensure_tesseract_dir",
                         lambda: fake_dir.mkdir(parents=True, exist_ok=True) or fake_dir)
    yield fake_dir


# -- find_bundled_tesseract ---------------------------------------------------

def test_find_bundled_tesseract_none_when_dir_missing(isolated_tesseract_dir):
    assert tesseract_installer.find_bundled_tesseract() is None


def test_find_bundled_tesseract_finds_binary_nested_arbitrarily_deep(isolated_tesseract_dir):
    exe_name = tesseract_installer._EXE_NAME
    nested = isolated_tesseract_dir / "Tesseract-OCR"
    nested.mkdir(parents=True)
    exe_path = nested / exe_name
    exe_path.write_text("fake")

    found = tesseract_installer.find_bundled_tesseract()
    assert found == exe_path


def test_find_bundled_tesseract_ignores_directories_named_like_the_binary(isolated_tesseract_dir):
    exe_name = tesseract_installer._EXE_NAME
    (isolated_tesseract_dir / exe_name).mkdir(parents=True)
    assert tesseract_installer.find_bundled_tesseract() is None


# -- is_supported_platform ---------------------------------------------------

def test_is_supported_platform_windows_only():
    assert tesseract_installer.is_supported_platform() == (platform.system() == "Windows")


def test_is_supported_platform_false_for_linux(monkeypatch):
    monkeypatch.setattr(tesseract_installer.platform, "system", lambda: "Linux")
    assert tesseract_installer.is_supported_platform() is False


def test_is_supported_platform_true_for_windows(monkeypatch):
    monkeypatch.setattr(tesseract_installer.platform, "system", lambda: "Windows")
    assert tesseract_installer.is_supported_platform() is True


# -- download_and_install_tesseract ------------------------------------------

def test_download_and_install_unsupported_platform_returns_clear_error(
        isolated_tesseract_dir, monkeypatch):
    monkeypatch.setattr(tesseract_installer.platform, "system", lambda: "Linux")
    ok, message = tesseract_installer.download_and_install_tesseract()
    assert ok is False
    assert "apt install tesseract-ocr" in message


def test_download_and_install_macos_points_at_homebrew(isolated_tesseract_dir, monkeypatch):
    monkeypatch.setattr(tesseract_installer.platform, "system", lambda: "Darwin")
    ok, message = tesseract_installer.download_and_install_tesseract()
    assert ok is False
    assert "brew install tesseract" in message


def _make_fake_installer_response(tmp_path):
    """A tiny local file:// URL standing in for the real installer
    download -- only its bytes need to exist for urlopen to succeed;
    the "installer" itself is never actually run as a real Windows
    installer in this test (subprocess.run is monkeypatched below)."""
    fake_installer = tmp_path / "fake_installer.exe"
    fake_installer.write_bytes(b"not a real installer, just bytes to download")
    return fake_installer.resolve().as_uri()


def test_download_and_install_runs_silent_installer_and_finds_binary(
        isolated_tesseract_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(tesseract_installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tesseract_installer, "_EXE_NAME", "tesseract.exe")
    monkeypatch.setattr(tesseract_installer, "_WINDOWS_INSTALLER_URL",
                         _make_fake_installer_response(tmp_path))

    captured_cmd = {}

    def fake_run(cmd, check, timeout):
        captured_cmd["cmd"] = cmd
        # Simulate what a real silent Inno Setup install would leave
        # behind: the binary appears under the /DIR= target.
        install_dir = Path(cmd[-1].split("=", 1)[1])
        install_dir.mkdir(parents=True, exist_ok=True)
        (install_dir / "tesseract.exe").write_text("fake tesseract binary")

    monkeypatch.setattr(tesseract_installer.subprocess, "run", fake_run)

    progress_events = []
    ok, result = tesseract_installer.download_and_install_tesseract(
        progress_callback=lambda pct, stage: progress_events.append((pct, stage)))

    assert ok is True, result
    assert Path(result).name == "tesseract.exe"
    assert Path(result).is_file()
    assert any(stage == "installing" for _, stage in progress_events)
    assert "/VERYSILENT" in captured_cmd["cmd"]
    assert any(arg.startswith(f"/DIR={isolated_tesseract_dir}") for arg in captured_cmd["cmd"])
    # The installer .exe itself should be cleaned up afterward, not
    # left lying around inside the app's own data directory forever.
    assert not any(p.name == "tesseract-ocr-w64-setup.exe" for p in isolated_tesseract_dir.iterdir())


def test_download_and_install_download_failure_returns_clear_error(
        isolated_tesseract_dir, monkeypatch):
    monkeypatch.setattr(tesseract_installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tesseract_installer, "_WINDOWS_INSTALLER_URL",
                         "http://127.0.0.1:1/definitely-not-listening")

    ok, message = tesseract_installer.download_and_install_tesseract()
    assert ok is False
    assert "Download failed" in message


def test_download_and_install_installer_subprocess_failure_returns_error(
        isolated_tesseract_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(tesseract_installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tesseract_installer, "_WINDOWS_INSTALLER_URL",
                         _make_fake_installer_response(tmp_path))

    import subprocess as real_subprocess

    def fake_run(cmd, check, timeout):
        raise real_subprocess.SubprocessError("simulated installer crash")

    monkeypatch.setattr(tesseract_installer.subprocess, "run", fake_run)

    ok, message = tesseract_installer.download_and_install_tesseract()
    assert ok is False
    assert "Installer failed" in message


def test_download_and_install_removes_previous_install_first(
        isolated_tesseract_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(tesseract_installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tesseract_installer, "_EXE_NAME", "tesseract.exe")
    monkeypatch.setattr(tesseract_installer, "_WINDOWS_INSTALLER_URL",
                         _make_fake_installer_response(tmp_path))

    stale = isolated_tesseract_dir / "old-install"
    stale.mkdir(parents=True)
    (stale / "tesseract.exe").write_text("stale binary")

    def fake_run(cmd, check, timeout):
        install_dir = Path(cmd[-1].split("=", 1)[1])
        install_dir.mkdir(parents=True, exist_ok=True)
        (install_dir / "tesseract.exe").write_text("fresh binary")

    monkeypatch.setattr(tesseract_installer.subprocess, "run", fake_run)

    ok, result = tesseract_installer.download_and_install_tesseract()

    assert ok is True, result
    assert not (isolated_tesseract_dir / "old-install").exists()
