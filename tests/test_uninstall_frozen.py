"""
Tests for the frozen-build (packaged installer) half of uninstall.py:
detect_frozen_install_dir, shortcut_paths_to_remove, and the two new
behaviors in the generated helper script -- removing the launcher
shortcut, and deleting a packaged install directory instead of running
pip uninstall.

These tests take the same approach test_uninstall.py already does, for
the same reason: code whose entire job is irreversibly deleting things
has to be verified against real temporary directories, not trusted by
inspection. So detect_frozen_install_dir is exercised against genuine
directories with and without a genuine marker file, and the generated
helper is GENUINELY EXECUTED -- against a throwaway HOME, a throwaway
install directory, and an already-dead PID standing in for the main
app -- so that what's verified is the deletion actually happening, not
a mock recording that it was asked to.

The one thing deliberately NOT executed for real is the pip-uninstall
branch, which would uninstall the copy of memory_asst this very test
run is importing. That branch is instead checked by asserting the
generated source takes it -- the same honest limitation
test_uninstall.py's own docstring already states.
"""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from memory_asst import uninstall


# -- detect_frozen_install_dir -----------------------------------------------

def test_returns_none_when_not_frozen(tmp_path):
    """The overwhelmingly common case: an ordinary pip install, where
    step 4's pip uninstall is the correct action and this must not
    authorize deleting anything."""
    exe = tmp_path / "memory_asst"
    exe.write_text("")
    (tmp_path / uninstall.FROZEN_INSTALL_MARKER).write_text("memory_asst")
    assert uninstall.detect_frozen_install_dir(str(exe), frozen=False) is None


def test_returns_none_when_frozen_but_unmarked(tmp_path):
    """The whole safety property. A frozen exe sitting in a folder
    nobody marked as an installation -- someone's Downloads, Desktop,
    ~/bin -- must never authorize deleting that folder."""
    exe = tmp_path / "memory_asst"
    exe.write_text("")
    (tmp_path / "unrelated_tax_return.pdf").write_text("important")
    assert uninstall.detect_frozen_install_dir(str(exe), frozen=True) is None


def test_returns_the_directory_when_frozen_and_marked(tmp_path):
    install_dir = tmp_path / "memory_asst"
    install_dir.mkdir()
    exe = install_dir / "memory_asst"
    exe.write_text("")
    (install_dir / uninstall.FROZEN_INSTALL_MARKER).write_text("memory_asst 0.1.0")
    assert uninstall.detect_frozen_install_dir(str(exe), frozen=True) \
        == str(install_dir.resolve())


def test_marker_must_be_a_file_not_a_directory(tmp_path):
    exe = tmp_path / "memory_asst"
    exe.write_text("")
    (tmp_path / uninstall.FROZEN_INSTALL_MARKER).mkdir()
    assert uninstall.detect_frozen_install_dir(str(exe), frozen=True) is None


def test_refuses_inside_site_packages(tmp_path):
    """A marker found under site-packages means a pip install after
    all, where pip uninstall is the right action -- and where deleting
    a directory wholesale risks unrelated packages."""
    install_dir = tmp_path / "lib" / "python3.11" / "site-packages" / "memory_asst"
    install_dir.mkdir(parents=True)
    exe = install_dir / "memory_asst"
    exe.write_text("")
    (install_dir / uninstall.FROZEN_INSTALL_MARKER).write_text("memory_asst")
    assert uninstall.detect_frozen_install_dir(str(exe), frozen=True) is None


def test_refuses_dist_packages_too(tmp_path):
    install_dir = tmp_path / "dist-packages" / "memory_asst"
    install_dir.mkdir(parents=True)
    exe = install_dir / "memory_asst"
    exe.write_text("")
    (install_dir / uninstall.FROZEN_INSTALL_MARKER).write_text("memory_asst")
    assert uninstall.detect_frozen_install_dir(str(exe), frozen=True) is None


def test_refuses_the_home_directory(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    (home / uninstall.FROZEN_INSTALL_MARKER).write_text("memory_asst")
    exe = home / "memory_asst"
    exe.write_text("")
    assert uninstall.detect_frozen_install_dir(str(exe), frozen=True) is None


def test_refuses_a_filesystem_root():
    root = Path(Path.cwd().anchor)
    assert uninstall.detect_frozen_install_dir(
        str(root / "memory_asst"), frozen=True) is None


def test_reads_the_live_interpreter_by_default(monkeypatch, tmp_path):
    """The real call passes no arguments. This confirms it genuinely
    consults sys.frozen/sys.executable rather than only working when
    handed values by a test."""
    install_dir = tmp_path / "app"
    install_dir.mkdir()
    exe = install_dir / "memory_asst"
    exe.write_text("")
    (install_dir / uninstall.FROZEN_INSTALL_MARKER).write_text("memory_asst")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert uninstall.detect_frozen_install_dir() == str(install_dir.resolve())


def test_a_real_non_frozen_interpreter_detects_nothing():
    """Called with no arguments in this very test run, which is NOT a
    frozen build -- so the answer must be None, and the pip branch is
    what a real uninstall from here would take."""
    assert uninstall.detect_frozen_install_dir() is None


# -- shortcut_paths_to_remove ------------------------------------------------

def test_shortcut_paths_come_from_the_shortcut_module(monkeypatch):
    """These two must not maintain separate ideas of what the shortcut
    consists of -- one authorizes deleting what the other created."""
    from memory_asst import shortcut

    monkeypatch.setattr(shortcut, "paths",
                        lambda include_desktop=True: [Path("/x/a.desktop"),
                                                      Path("/x/b.desktop")])
    assert uninstall.shortcut_paths_to_remove() == ["/x/a.desktop", "/x/b.desktop"]


def test_shortcut_paths_are_strings_for_baking_in():
    """They get embedded into the generated helper as literals, so they
    have to be plain strings, not Path objects."""
    for item in uninstall.shortcut_paths_to_remove():
        assert isinstance(item, str)


def test_shortcut_paths_tolerates_the_module_failing(monkeypatch):
    from memory_asst import shortcut

    def _boom(include_desktop=True):
        raise RuntimeError("nope")

    monkeypatch.setattr(shortcut, "paths", _boom)
    assert uninstall.shortcut_paths_to_remove() == []


# -- the generated helper: source-level checks -------------------------------

def test_helper_bakes_in_both_new_values():
    src = uninstall.build_helper_script(
        1234, None, None, [], None, ["/tmp/a.desktop"], "/opt/memory_asst")
    assert "SHORTCUT_FILES = ['/tmp/a.desktop']" in src
    assert "FROZEN_INSTALL_DIR = '/opt/memory_asst'" in src
    assert f"FROZEN_INSTALL_MARKER = {uninstall.FROZEN_INSTALL_MARKER!r}" in src


def test_helper_is_always_valid_python():
    """It's generated by string templating, so a syntax error is a real
    possibility and would only surface at uninstall time, detached,
    where nobody would see the traceback."""
    import ast
    for frozen in (None, "/opt/memory_asst"):
        for shortcuts in ([], ["/a.desktop", "/b.desktop"]):
            ast.parse(uninstall.build_helper_script(
                1, 2, "/tmp/p", [3], None, shortcuts, frozen))


def test_helper_skips_pip_uninstall_entirely_when_frozen():
    """The branch that can't be executed here without uninstalling the
    package this test run is using -- so it's verified structurally:
    the frozen path must be guarded by FROZEN_INSTALL_DIR, and the pip
    call must sit in the else."""
    src = uninstall.build_helper_script(1, None, None, [], None, [], "/opt/app")
    assert "if FROZEN_INSTALL_DIR:" in src
    pip_call = 'uninstall", "-y", "memory_asst"'
    assert pip_call in src
    # The pip call must come after the frozen branch's own else.
    assert src.index("if FROZEN_INSTALL_DIR:") < src.index(pip_call)


def test_helper_rechecks_the_marker_before_deleting():
    """Defense in depth, matching what the source-folder step already
    does: the authorization is re-verified at deletion time, not only
    when the script was written."""
    src = uninstall.build_helper_script(1, None, None, [], None, [], "/opt/app")
    frozen_block = src[src.index("if FROZEN_INSTALL_DIR:"):src.index("_notify_progress(5")]
    assert "FROZEN_INSTALL_MARKER).is_file()" in frozen_block


# -- the generated helper: executed for real ---------------------------------

def _run_helper(work: Path, *, shortcuts, frozen_dir, project_root=None):
    """Genuinely run the generated helper against a throwaway HOME,
    with an already-exited PID standing in for the main app so its wait
    step completes at once. Returns (exit code, stdout)."""
    home = work / "home"
    home.mkdir(exist_ok=True)

    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    time.sleep(0.3)

    src = uninstall.build_helper_script(
        dead.pid, None, project_root, [], None,
        [str(p) for p in shortcuts], str(frozen_dir) if frozen_dir else None)
    script = work / "helper.py"
    script.write_text(src)

    env = dict(os.environ)
    env["HOME"] = str(home)
    env.pop("XDG_DATA_HOME", None)
    out = subprocess.run([sys.executable, "-I", str(script)],
                         capture_output=True, text=True, timeout=300,
                         env=env, cwd=str(work))
    return out.returncode, out.stdout + out.stderr


@pytest.mark.skipif(sys.platform == "win32",
                    reason="helper execution harness is POSIX-only here")
def test_helper_really_deletes_a_marked_install_directory(tmp_path):
    install_dir = tmp_path / "opt" / "memory_asst"
    install_dir.mkdir(parents=True)
    (install_dir / uninstall.FROZEN_INSTALL_MARKER).write_text("memory_asst 0.1.0")
    (install_dir / "memory_asst").write_text("exe")
    internal = install_dir / "_internal"
    internal.mkdir()
    (internal / "libpython.so").write_text("x")

    code, output = _run_helper(tmp_path, shortcuts=[], frozen_dir=install_dir)
    assert code == 0, output
    assert not install_dir.exists(), output
    assert "memory_asst program: removed." in output


@pytest.mark.skipif(sys.platform == "win32",
                    reason="helper execution harness is POSIX-only here")
def test_helper_refuses_an_unmarked_directory_and_keeps_other_files(tmp_path):
    """The safety property, executed rather than argued: an install
    directory whose marker has gone must be left completely alone,
    including anything else inside it."""
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "memory_asst").write_text("exe")
    precious = shared / "someone_elses_file.txt"
    precious.write_text("do not delete me")

    code, output = _run_helper(tmp_path, shortcuts=[], frozen_dir=shared)
    assert code == 0, output
    assert shared.exists()
    assert precious.read_text() == "do not delete me"
    assert "NOT removed" in output


@pytest.mark.skipif(sys.platform == "win32",
                    reason="helper execution harness is POSIX-only here")
def test_helper_really_deletes_the_shortcut_files(tmp_path):
    menu = tmp_path / "home" / ".local" / "share" / "applications"
    menu.mkdir(parents=True)
    desktop = tmp_path / "home" / "Desktop"
    desktop.mkdir(parents=True)
    entries = [menu / "memory_asst.desktop", desktop / "memory_asst.desktop"]
    for entry in entries:
        entry.write_text("[Desktop Entry]\n")

    code, output = _run_helper(tmp_path, shortcuts=entries, frozen_dir=None)
    assert code == 0, output
    assert not any(e.exists() for e in entries), output
    assert "Shortcut: removed (2 files)" in output


@pytest.mark.skipif(sys.platform == "win32",
                    reason="helper execution harness is POSIX-only here")
def test_helper_reports_already_gone_shortcuts_without_failing(tmp_path):
    missing = tmp_path / "home" / "nope" / "memory_asst.desktop"
    code, output = _run_helper(tmp_path, shortcuts=[missing], frozen_dir=None)
    assert code == 0, output
    assert "Shortcut: already gone." in output


@pytest.mark.skipif(sys.platform == "win32",
                    reason="helper execution harness is POSIX-only here")
def test_helper_reports_no_shortcuts_when_there_were_none(tmp_path):
    code, output = _run_helper(tmp_path, shortcuts=[], frozen_dir=None)
    assert code == 0, output
    assert "Shortcut: none to remove." in output


@pytest.mark.skipif(sys.platform == "win32",
                    reason="helper execution harness is POSIX-only here")
def test_helper_does_not_claim_a_source_folder_on_a_packaged_install(tmp_path):
    """A packaged build has no source checkout, so the summary must not
    say "installed via pip" -- it took the frozen branch precisely
    because pip wasn't involved."""
    install_dir = tmp_path / "app"
    install_dir.mkdir()
    (install_dir / uninstall.FROZEN_INSTALL_MARKER).write_text("memory_asst")
    (install_dir / "memory_asst").write_text("exe")

    code, output = _run_helper(tmp_path, shortcuts=[], frozen_dir=install_dir)
    assert code == 0, output
    assert "installed via pip" not in output
    assert "packaged install" in output
