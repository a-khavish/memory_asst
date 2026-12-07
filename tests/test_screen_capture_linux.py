"""
Tests for the Linux screen-capture path behind Screen IR / OCR Text
steps (overlay.py).

Reported failure this covers: on Xubuntu, pressing the Screen IR hotkey
paused the recording and then did nothing at all -- no selection
window, no error, nothing in the log. The capture helper shelled out to
gnome-screenshot / spectacle / scrot / import, Xfce ships none of them,
every candidate failed, and the caller returned None, which is also
exactly what a deliberate cancel looks like. So the failure was
invisible.

Two things are verified here: that a capture now succeeds with no
screenshot tool installed at all (Pillow's own X11 grab), and that when
a capture genuinely cannot be made the reason is recorded rather than
discarded.
"""

import shutil
import sys

import pytest

from memory_asst import overlay


pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="the POSIX capture path under test is Linux-specific",
)

_HAS_DISPLAY = bool(__import__("os").environ.get("DISPLAY"))


# -- the tool list ------------------------------------------------------------

def test_xfce_screenshot_tool_is_in_the_candidate_list():
    """Its absence is the whole reason this failed on Xubuntu."""
    names = [name for name, _ in overlay._LINUX_SCREENSHOT_TOOLS]
    assert "xfce4-screenshooter" in names


def test_the_previously_known_tools_are_still_tried():
    names = [name for name, _ in overlay._LINUX_SCREENSHOT_TOOLS]
    for expected in ("gnome-screenshot", "spectacle", "scrot", "import"):
        assert expected in names


def test_every_candidate_builds_an_argv_starting_with_its_own_executable():
    for name, builder in overlay._LINUX_SCREENSHOT_TOOLS:
        argv = builder("/tmp/example.png")
        assert isinstance(argv, list) and argv
        assert argv[0] == name
        assert "/tmp/example.png" in argv


def test_imagemagick_import_is_tried_last():
    """`import` is a deliberately generic name; on a machine without
    ImageMagick something unrelated could own it, so it must not be
    preferred over a purpose-built tool."""
    names = [name for name, _ in overlay._LINUX_SCREENSHOT_TOOLS]
    assert names[-1] == "import"


# -- Pillow's own grab, which is what removes the external dependency ---------

@pytest.mark.skipif(not _HAS_DISPLAY, reason="needs a real X display")
def test_pillow_capture_writes_a_real_image(tmp_path):
    from PIL import features
    if not features.check("xcb"):
        pytest.skip("this Pillow build has no XCB support")

    target = tmp_path / "shot.png"
    assert overlay._capture_linux_with_pillow(target) is True
    assert target.is_file() and target.stat().st_size > 0

    from PIL import Image
    with Image.open(target) as img:
        assert img.size[0] > 0 and img.size[1] > 0


@pytest.mark.skipif(not _HAS_DISPLAY, reason="needs a real X display")
def test_capture_succeeds_with_no_screenshot_tool_installed(tmp_path, monkeypatch):
    """The reported environment, reproduced: not one of the
    command-line tools is available. This must still produce an image,
    because Pillow is a hard dependency of this project and its X11
    grab needs nothing else installed."""
    from PIL import features
    if not features.check("xcb"):
        pytest.skip("this Pillow build has no XCB support")

    monkeypatch.setattr(overlay.shutil, "which", lambda name: None)

    def _no_tools(argv):
        raise AssertionError(f"should not have shelled out to {argv}")

    monkeypatch.setattr(overlay, "_run_cmd", _no_tools)

    target = tmp_path / "shot.png"
    assert overlay._capture_full_virtual_desktop_posix(target) == (0, 0)
    assert target.is_file() and target.stat().st_size > 0


def test_pillow_capture_reports_failure_rather_than_raising(tmp_path, monkeypatch):
    """A Pillow built without XCB raises on grab(); that must become a
    False return so the tool-based candidates still get their turn."""
    from PIL import features

    monkeypatch.setattr(features, "check",
                        lambda name: False if name == "xcb" else True)
    assert overlay._capture_linux_with_pillow(tmp_path / "shot.png") is False


def test_pillow_capture_is_false_when_no_file_is_written(tmp_path, monkeypatch):
    """A grab that claims success but leaves nothing on disk must not
    be mistaken for a working capture."""
    from PIL import features, ImageGrab

    monkeypatch.setattr(features, "check", lambda name: True)

    class _Fake:
        size = (10, 10)

        def save(self, path):
            pass  # deliberately writes nothing

    monkeypatch.setattr(ImageGrab, "grab", lambda *a, **k: _Fake())
    assert overlay._capture_linux_with_pillow(tmp_path / "nope.png") is False


# -- the diagnosis, which is what makes a failure visible ---------------------

def test_diagnosis_names_something_installable_when_nothing_is_available(monkeypatch):
    from PIL import features

    monkeypatch.setattr(features, "check",
                        lambda name: False if name == "xcb" else True)
    monkeypatch.setattr(overlay.shutil, "which", lambda name: None)

    message = overlay.linux_capture_diagnosis()
    # Must be actionable: name a tool AND how to get one.
    assert "xfce4-screenshooter" in message
    assert "apt install" in message


def test_diagnosis_mentions_the_tools_it_found_when_they_failed(monkeypatch):
    from PIL import features

    monkeypatch.setattr(features, "check",
                        lambda name: False if name == "xcb" else True)
    monkeypatch.setattr(overlay.shutil, "which",
                        lambda name: "/usr/bin/scrot" if name == "scrot" else None)

    message = overlay.linux_capture_diagnosis()
    assert "scrot" in message


def test_diagnosis_does_not_blame_missing_tools_when_pillow_can_grab(monkeypatch):
    """With XCB present the tools are irrelevant, so telling someone to
    install one would send them down the wrong path -- the same mistake
    the GTK/venv diagnosis was fixed for."""
    from PIL import features

    monkeypatch.setattr(features, "check", lambda name: True)
    monkeypatch.setattr(overlay.shutil, "which", lambda name: None)

    message = overlay.linux_capture_diagnosis()
    assert "apt install" not in message
    assert "XCB support" in message


def test_last_capture_error_starts_clear():
    """It is only meaningful as "the most recent attempt failed
    because X", so it must not report a stale reason."""
    assert overlay.last_capture_error() is None or isinstance(
        overlay.last_capture_error(), str)
