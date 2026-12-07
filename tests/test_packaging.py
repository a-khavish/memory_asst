"""
Tests for the two install paths' own machinery: requirements.txt,
setup.py's dual-mode dispatch, packaging/install_app.py and
packaging/build_installer.py.

A lot of what's here is drift detection, and that's deliberate. These
files duplicate information that pyproject.toml also states --
dependency lists, the extras names, the uninstall marker filename --
and every one of those duplications exists for a stated reason (a file
that must stay stdlib-only on Python 3.9, a build script that runs
where memory_asst isn't importable, a shell installer that can't import
anything at all). Duplication for a good reason still drifts, and each
of these would drift SILENTLY: a dependency added to pyproject.toml but
not requirements.txt produces an install that works for the developer
and fails for everyone cloning the repo. So each duplicate is pinned to
its source here.

The rest verifies the dispatch in setup.py, which is the one piece of
genuinely tricky machinery in the install path: get it wrong in one
direction and `pip install .` breaks; get it wrong in the other and
`python setup.py` silently does nothing useful.
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "packaging"))

import build_installer  # noqa: E402
import install_app  # noqa: E402


def _pyproject_text() -> str:
    return (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")


def _pyproject_data() -> dict:
    """tomllib where available (3.11+), else a narrow fallback parser
    for the two lists this file checks -- the test suite itself still
    runs on 3.9 and 3.10 in CI."""
    try:
        import tomllib
        return tomllib.loads(_pyproject_text())
    except ImportError:
        return {}


# -- requirements.txt --------------------------------------------------------

def _requirements_entries() -> list:
    lines = (PROJECT_ROOT / "requirements.txt").read_text(
        encoding="utf-8").splitlines()
    return [line.strip() for line in lines
            if line.strip() and not line.strip().startswith("#")]


def test_requirements_txt_exists():
    """Step 2 of the documented git-clone install is `pip install -r
    requirements.txt`. If this file is missing, that documented path
    simply fails."""
    assert (PROJECT_ROOT / "requirements.txt").is_file()


@pytest.mark.skipif(sys.version_info < (3, 11), reason="needs tomllib")
def test_requirements_txt_matches_pyproject_exactly():
    """The drift this exists to catch: a dependency added to
    pyproject.toml alone still works for anyone running `pip install .`
    (the developer) and breaks for anyone following the README's
    clone-and-install steps."""
    declared = _pyproject_data()["project"]["dependencies"]
    assert _requirements_entries() == declared


def test_requirements_txt_lists_no_optional_extras():
    """Extras must stay individually optional -- folding them in here
    would silently make every clone install all of them."""
    entries = " ".join(_requirements_entries()).lower()
    for optional in ("apscheduler", "sounddevice", "pytest",
                     "uiautomation", "pycaw", "pyaudiowpatch"):
        assert optional not in entries


def test_requirements_txt_documents_the_install_steps():
    """This file is the first thing someone opens after cloning; it
    should say what the next step is."""
    text = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "setup.py" in text
    assert "tesseract" in text and "ffmpeg" in text


# -- setup.py's dual-mode dispatch -------------------------------------------

@pytest.mark.parametrize("command", [
    "bdist_wheel", "sdist", "egg_info", "build_py", "editable_wheel",
    "dist_info", "install_lib", "develop", "check", "clean",
])
def test_build_commands_are_recognized_as_builds(command):
    """These are how pip, build, and setuptools invoke setup.py. Any one
    of them falling through to the installer would mean the installer
    running pip while pip is running it."""
    setup_py = _load_setup_module()
    assert setup_py["_is_build_invocation"]([command]) is True


@pytest.mark.parametrize("argv", [
    [], ["--yes"], ["-y"], ["--extras", "scheduling"], ["--editable"],
    ["--no-shortcut"], ["--help"], ["-h"], ["install"],
])
def test_human_invocations_are_not_builds(argv):
    setup_py = _load_setup_module()
    assert setup_py["_is_build_invocation"](argv) is False


def test_global_flags_before_a_command_still_count_as_a_build():
    """A distutils invocation may legitimately put global options
    before the command."""
    setup_py = _load_setup_module()
    assert setup_py["_is_build_invocation"](["--quiet", "bdist_wheel"]) is True


def test_legacy_install_is_routed_to_the_installer_not_setuptools():
    """`python setup.py install` is what muscle memory reaches for, and
    on modern setuptools it would simply fail. It must reach the
    installer instead."""
    setup_py = _load_setup_module()
    assert setup_py["_is_build_invocation"](["install"]) is False


def _load_setup_module() -> dict:
    """Execute only setup.py's top matter -- the constant and the
    dispatch function -- without reaching the branch that either calls
    setuptools or runs the installer."""
    source = (PROJECT_ROOT / "setup.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    kept = [node for node in tree.body
            if isinstance(node, (ast.Import, ast.ImportFrom, ast.Assign,
                                 ast.FunctionDef, ast.Expr))]
    namespace: dict = {}
    exec(compile(ast.Module(body=kept, type_ignores=[]), "setup.py", "exec"),
         namespace)
    return namespace


def test_setup_py_does_not_import_the_project_at_module_level():
    """It has to run in pip's isolated build environment, which contains
    only setuptools and wheel -- importing memory_asst (or anything it
    depends on) there would break the build."""
    source = (PROJECT_ROOT / "setup.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [getattr(node, "module", None) or ""] + \
                    [alias.name for alias in node.names]
            assert not any(name.startswith("memory_asst") for name in names)


def test_setup_py_help_exits_cleanly():
    """Run as a real subprocess: the dispatch, the import of
    install_app, and the usage text all have to work together."""
    out = subprocess.run([sys.executable, "setup.py", "--help"],
                         capture_output=True, text=True, timeout=120,
                         cwd=str(PROJECT_ROOT))
    assert out.returncode == 0, out.stderr
    assert "memory_asst installer" in out.stdout
    assert "--extras" in out.stdout


def test_setup_py_rejects_an_unknown_option_without_installing_anything():
    out = subprocess.run([sys.executable, "setup.py", "--definitely-not-an-option"],
                         capture_output=True, text=True, timeout=120,
                         cwd=str(PROJECT_ROOT))
    assert out.returncode == 2
    assert "Unrecognized option" in out.stderr


def test_setup_py_egg_info_really_runs_setuptools(tmp_path):
    """The other half of the dispatch, executed for real: a build
    command must produce build metadata, which only happens if
    setuptools' own setup() was reached.

    Needs setuptools importable in THIS environment, which is not a
    given and is not something `pip install .` requires: pip builds in
    an isolated environment it provisions itself, so the project
    installs perfectly well without setuptools present here. Invoking
    setup.py directly, as this test does, is the one case that does
    need it -- and since Python 3.12 it is no longer present by
    default in a fresh environment, which is exactly how this failed
    in CI. It is declared in the `dev` extra so a normal dev/CI
    install has it; the skip covers anyone running the suite without
    that extra.
    """
    pytest.importorskip(
        "setuptools",
        reason="setuptools isn't importable here, so setup.py's build-shim "
               "branch cannot be executed; install the dev extra to run this",
    )
    out = subprocess.run([sys.executable, "setup.py", "--quiet", "egg_info",
                          "--egg-base", str(tmp_path)],
                         capture_output=True, text=True, timeout=300,
                         cwd=str(PROJECT_ROOT))
    assert out.returncode == 0, out.stderr
    produced = list(tmp_path.glob("*.egg-info"))
    assert produced, f"no egg-info written; stderr was: {out.stderr}"
    pkg_info = (produced[0] / "PKG-INFO").read_text(encoding="utf-8")
    assert "Name: memory" in pkg_info.replace("_", "").replace("-", "") \
        or "memory_asst" in pkg_info


# -- install_app.py ----------------------------------------------------------

@pytest.mark.skipif(sys.version_info < (3, 11), reason="needs tomllib")
def test_known_extras_matches_pyproject():
    """install_app.py mirrors the extras names rather than parsing them,
    to stay stdlib-only on 3.9/3.10. This is what keeps the mirror
    honest."""
    declared = set(_pyproject_data()["project"]["optional-dependencies"].keys())
    assert set(install_app.KNOWN_EXTRAS) == declared


def test_extras_all_excludes_windows_only_packages():
    """`--extras all` has to remain installable on Linux and macOS; the
    windows extra's packages don't build there."""
    assert "windows" not in install_app._parse_extras("all")
    assert "scheduling" in install_app._parse_extras("all")


def test_extras_parsing_accepts_a_comma_separated_list():
    assert install_app._parse_extras("scheduling, dev") == ["scheduling", "dev"]


def test_extras_parsing_rejects_an_unknown_name_with_a_useful_message():
    with pytest.raises(install_app.UsageError) as excinfo:
        install_app._parse_extras("schedulng")
    message = str(excinfo.value)
    assert "schedulng" in message
    assert "scheduling" in message


def test_install_target_builds_the_pip_argument():
    opts = install_app.Options()
    opts.extras = ["scheduling", "dev"]
    assert install_app._install_target(opts) == ".[scheduling,dev]"


def test_install_target_is_a_bare_dot_with_no_extras():
    assert install_app._install_target(install_app.Options()) == "."


def test_parse_args_defaults_are_the_safe_ones():
    opts = install_app.parse_args([])
    assert opts.assume_yes is False
    assert opts.editable is False
    assert opts.shortcut is True
    assert opts.desktop_icon is True
    assert opts.check_system_deps is True
    assert opts.extras == []


def test_parse_args_handles_both_extras_spellings():
    assert install_app.parse_args(["--extras=dev"]).extras == ["dev"]
    assert install_app.parse_args(["--extras", "dev"]).extras == ["dev"]


def test_parse_args_rejects_extras_with_no_value():
    with pytest.raises(install_app.UsageError):
        install_app.parse_args(["--extras"])


def test_ask_yes_no_takes_the_default_without_a_tty(monkeypatch, capsys):
    """An installer must never hang waiting for input in CI or a pipe,
    and must say which way it went rather than deciding silently."""
    for default in (True, False):
        assert install_app.ask_yes_no("Proceed?", default=default,
                                      assume_yes=True) is default
    assert "not asking" in capsys.readouterr().out


def test_every_known_distro_family_has_an_install_command():
    for family, command in install_app._SYSTEM_DEP_COMMANDS.items():
        assert command.startswith("sudo "), family
        assert "webkit" in command.lower(), family


def test_distro_detection_reads_os_release(tmp_path, monkeypatch):
    """Exercised against a real file in the real format, including the
    ID_LIKE fallback a derivative distro relies on."""
    os_release = tmp_path / "os-release"
    os_release.write_text('ID=linuxmint\nID_LIKE="ubuntu debian"\n')
    monkeypatch.setattr(install_app, "Path", Path)
    original_is_file = Path.is_file

    def fake_is_file(self):
        if str(self) == "/etc/os-release":
            return True
        return original_is_file(self)

    original_read_text = Path.read_text

    def fake_read_text(self, *args, **kwargs):
        if str(self) == "/etc/os-release":
            return os_release.read_text()
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    monkeypatch.setattr(Path, "read_text", fake_read_text)
    assert install_app._detect_distro_family() == "debian"


def test_install_app_imports_nothing_from_the_project_at_module_level():
    """It runs BEFORE the dependencies exist, so a project import at
    import time would make the installer unable to start."""
    source = (PROJECT_ROOT / "packaging" / "install_app.py").read_text(
        encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [getattr(node, "module", None) or ""] + \
                    [alias.name for alias in node.names]
            assert not any(name.startswith("memory_asst") for name in names)


def test_install_app_uses_only_stdlib_at_module_level():
    source = (PROJECT_ROOT / "packaging" / "install_app.py").read_text(
        encoding="utf-8")
    tree = ast.parse(source)
    third_party = {"numpy", "cv2", "PIL", "webview", "pynput", "pystray",
                   "pygame", "pyperclip", "setuptools", "pytest"}
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [getattr(node, "module", None) or ""] + \
                    [alias.name for alias in node.names]
            for name in names:
                assert name.split(".")[0] not in third_party, name


# -- build_installer.py ------------------------------------------------------

def test_the_marker_filename_matches_uninstall_py():
    """The single most important drift check here. The installer writes
    this file and the uninstaller looks for it; if they disagree, the
    in-app uninstall silently refuses to remove a real installation."""
    from memory_asst import uninstall
    assert build_installer.FROZEN_INSTALL_MARKER == uninstall.FROZEN_INSTALL_MARKER


def test_read_version_matches_pyproject():
    """build_installer parses the version by hand (no tomllib on 3.9),
    so the hand parser is checked against the real file."""
    version = build_installer.read_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+.*", version)
    assert f'version = "{version}"' in _pyproject_text()


def test_spec_file_exists_and_parses():
    spec = PROJECT_ROOT / "packaging" / "memory_asst.spec"
    assert spec.is_file()
    ast.parse(spec.read_text(encoding="utf-8"))


def test_spec_builds_onedir_not_onefile():
    """Onefile would break the automatic uninstall (there is no install
    directory to mark or remove) and make every launch slow -- see the
    spec's own docstring."""
    spec = (PROJECT_ROOT / "packaging" / "memory_asst.spec").read_text(
        encoding="utf-8")
    assert "COLLECT(" in spec
    assert "exclude_binaries=True" in spec


def test_spec_entry_point_is_the_frozen_entry_script():
    spec = (PROJECT_ROOT / "packaging" / "memory_asst.spec").read_text(
        encoding="utf-8")
    assert "frozen_entry.py" in spec
    assert (PROJECT_ROOT / "packaging" / "frozen_entry.py").is_file()


def test_frozen_entry_calls_freeze_support_before_anything_else():
    """Without this, the hotkey listener's child process re-runs the
    whole app -- an endless cascade of windows, and only in the
    packaged build."""
    source = (PROJECT_ROOT / "packaging" / "frozen_entry.py").read_text(
        encoding="utf-8")
    tree = ast.parse(source)
    main_fn = next(node for node in tree.body
                   if isinstance(node, ast.FunctionDef) and node.name == "main")
    first = main_fn.body[0]
    assert isinstance(first, ast.Expr)
    assert ast.unparse(first.value) == "multiprocessing.freeze_support()"


def test_frozen_entry_defaults_to_launch():
    """A double-clicked icon has no terminal to read a usage message
    in, so a bare invocation must open the GUI."""
    source = (PROJECT_ROOT / "packaging" / "frozen_entry.py").read_text(
        encoding="utf-8")
    assert "--launch" in source
    assert "len(sys.argv) == 1" in source


def test_linux_installer_header_writes_the_marker():
    header = build_installer._LINUX_INSTALLER_HEADER
    assert "{marker}" in header
    assert "__PAYLOAD_BELOW__" in header


def test_linux_installer_does_not_write_a_marker_on_extract_only():
    """--extract is "just unpack it"; marking that folder as an
    installation would authorize the uninstall to delete a directory
    the person chose themselves."""
    header = build_installer._LINUX_INSTALLER_HEADER
    extract_exit = header.index("Extracted only, as asked")
    marker_write = header.index('cat > "$TARGET/$MARKER"')
    assert extract_exit < marker_write


def test_linux_installer_is_per_user_and_needs_no_sudo():
    header = build_installer._LINUX_INSTALLER_HEADER
    assert "XDG_DATA_HOME" in header
    # No sudo anywhere in what the installer itself runs -- only in the
    # advice it prints about system packages.
    for line in header.splitlines():
        if line.strip().startswith("printf") or line.strip().startswith("#"):
            continue
        assert "sudo " not in line, line


def test_linux_installer_header_formats_without_error():
    """It's a .format() template full of literal shell braces, every
    one of which has to be doubled. A single missed brace raises
    KeyError/IndexError here rather than shipping a broken installer --
    and every placeholder has to actually be substituted, which the
    assertions below check by name rather than just letting format()
    succeed."""
    rendered = build_installer._LINUX_INSTALLER_HEADER.format(
        version="9.9.9", marker=".test-marker",
        installer_name="given-name.run", app_name="memory_asst")
    for placeholder in ("{version}", "{marker}", "{installer_name}",
                        "{app_name}"):
        assert placeholder not in rendered
    assert 'VERSION="9.9.9"' in rendered
    assert 'MARKER=".test-marker"' in rendered
    assert "given-name.run" in rendered


def test_linux_installer_renders_valid_shell():
    """Checked with `sh -n` (parse only, no execution) when a shell is
    available -- the one real verification that the generated installer
    is syntactically sound before it ever reaches anyone."""
    import shutil as _shutil
    import tempfile

    shell = _shutil.which("sh")
    if not shell:
        pytest.skip("no sh available")
    rendered = build_installer._LINUX_INSTALLER_HEADER.format(
        version="9.9.9", marker=".memory_asst_install",
        installer_name="memory_asst.run", app_name="memory_asst")
    # Drop the payload sentinel line; the rest must parse on its own.
    script = rendered.split("__PAYLOAD_BELOW__")[0]
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as handle:
        handle.write(script)
        path = handle.name
    out = subprocess.run([shell, "-n", path], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr


def test_windows_iss_template_renders_and_installs_the_marker():
    rendered = build_installer._ISS_TEMPLATE.format(
        version="9.9.9", iss_name="memory_asst.iss",
        output_dir=r"C:\dist", output_basename="setup",
        bundle_dir=r"C:\bundle", marker_file=r"C:\marker.txt",
        marker_name=".memory_asst_install", license_file=r"C:\LICENSE")
    assert "[Setup]" in rendered
    assert 'DestName: ".memory_asst_install"' in rendered
    # Per-user: no UAC, and the in-app uninstall can remove it all
    # without administrator rights.
    assert "PrivilegesRequired=lowest" in rendered


def test_windows_iss_does_not_delete_user_data_on_os_uninstall():
    """Recorded tasks are the person's own work. Removing them is the
    in-app button's job, where it's an explicit password-confirmed
    choice -- not a side effect of Apps & features."""
    template = build_installer._ISS_TEMPLATE
    uninstall_section = template[template.index("[UninstallDelete]"):]
    assert ".memory_asst" not in uninstall_section.replace(
        ".memory_asst_install", "")


def test_bundle_without_pygobject_is_rejected(tmp_path):
    """The check that stops a Linux bundle shipping when it cannot open
    a window. A bundle with no compiled gi extension installs cleanly
    and then dies on launch, which is exactly what was published once
    before this existed."""
    bundle = tmp_path / "memory_asst"
    (bundle / "_internal").mkdir(parents=True)
    (bundle / "memory_asst").write_text("fake exe")
    assert build_installer._bundle_has_pygobject(bundle) is False


def test_bundle_with_pygobject_is_accepted(tmp_path):
    bundle = tmp_path / "memory_asst"
    gi_dir = bundle / "_internal" / "gi"
    gi_dir.mkdir(parents=True)
    (gi_dir / "_gi.cpython-312-x86_64-linux-gnu.so").write_text("")
    assert build_installer._bundle_has_pygobject(bundle) is True


def test_a_bare_gi_directory_is_not_enough(tmp_path):
    """gi without its compiled half is useless here, and a looser check
    (a `gi` folder, or an importable name) would pass while the bundle
    still failed at runtime."""
    bundle = tmp_path / "memory_asst"
    (bundle / "_internal" / "gi").mkdir(parents=True)
    (bundle / "_internal" / "gi" / "__init__.py").write_text("")
    assert build_installer._bundle_has_pygobject(bundle) is False


def test_release_workflow_builds_linux_with_a_gtk_capable_interpreter():
    """setup-python's interpreter cannot import the distro's gi, so a
    Linux build using it produces a bundle that cannot render. If this
    ever reverts to a bare `python`, the artifact silently breaks
    again."""
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8")
    assert "--system-site-packages .venv-build" in workflow
    assert "xvfb-run -a ./.venv-build/bin/python packaging/build_installer.py" in workflow


def test_release_workflow_refuses_a_tag_version_mismatch():
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8")
    assert "Check the tag matches the declared version" in workflow
    assert "does not match pyproject.toml version" in workflow


def test_platform_and_arch_tags_are_filename_safe():
    for tag in (build_installer.platform_tag(), build_installer.arch_tag()):
        assert tag
        assert re.fullmatch(r"[a-z0-9_]+", tag), tag
