"""
The installer behind `python setup.py` -- see setup.py's own module
docstring for why the dispatch lives there and the implementation lives
here (in short: setuptools' build backend runs setup.py as a build
step, so setup.py has to stay small and import this only on the
human-invoked branch).

What it does, in order, with each step printed as it happens:

  1. Check the interpreter is new enough, and report which one is
     being installed into -- the single most common install mistake
     this can catch is `python setup.py` run with a different Python
     than the `pip install -r requirements.txt` from the step before.
  2. Check that pip is actually importable in that interpreter.
  3. On Linux, check for WebKit2GTK and GTK -- the SYSTEM packages pip
     genuinely cannot install, and without which pywebview's GTK
     backend has no renderer and the app cannot open a window at all.
     Prints the exact command for the detected distro and offers to run
     it with sudo.
  4. `pip install .` (plus any requested extras) from this folder.
  5. Create the applications-menu / Start Menu shortcut (see
     shortcut.py).
  6. Verify the result: import the installed package in a FRESH
     subprocess and confirm the console-script entry point resolves.

STDLIB ONLY, deliberately: this runs before -- and in order to cause --
the project's own dependencies being present. The one exception is step
6, which imports the project itself, and which is the last step for
exactly that reason.

Nothing here is destructive. It writes to the Python environment it was
run with (via pip) and to one or two shortcut files, and both of those
are precisely what the in-app uninstall button already removes (see
uninstall.py). It never writes outside those, never installs a system
package without an explicit yes, and -- if a step fails -- stops and
says which step, rather than continuing and reporting success.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MIN_PYTHON = (3, 9)

# The known extras, from pyproject.toml's own
# [project.optional-dependencies]. Mirrored here (rather than parsed)
# so this file stays stdlib-only on Python 3.9/3.10, where tomllib
# doesn't exist -- tests/test_install_app.py asserts this list still
# matches pyproject.toml exactly, so it cannot drift silently.
KNOWN_EXTRAS = ("scheduling", "screen_recording", "windows", "dev")

# Extras added automatically when they can only ever apply here.
# `windows` is every Windows-only special action (see
# special_actions.py); installing it elsewhere would just fail to
# build, and NOT installing it on Windows silently loses features.
AUTO_EXTRAS_WIN32 = ("windows",)

USAGE = """\
memory_asst installer

    python setup.py [options]

Options:
  -y, --yes             Don't ask anything; take the safe default for
                        every prompt. System packages are still never
                        installed without a yes, so on Linux this means
                        "skip the sudo step and tell me what to run".
      --extras LIST     Comma-separated optional features to install
                        as well. Known: {extras}.
                        Use --extras all for every portable one.
  -e, --editable        Install in editable mode (pip install -e .), so
                        edits to this folder take effect immediately.
                        For development; the normal install is a copy.
      --no-shortcut     Don't create the applications-menu / Start Menu
                        shortcut.
      --no-desktop-icon Create the menu shortcut but not the desktop
                        icon.
      --skip-system-deps
                        Don't check for WebKit2GTK/GTK on Linux.
  -h, --help            Show this and exit.

Examples:
  python setup.py
  python setup.py --extras scheduling,screen_recording
  python setup.py -y --extras all
  python setup.py -e --extras dev
""".format(extras=", ".join(KNOWN_EXTRAS))


# -- output ------------------------------------------------------------------

def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if sys.platform == "win32":
        # Windows 10 1511+ consoles understand ANSI once VT processing
        # is enabled; enabling it is a single documented call, and if
        # it fails we simply go without color.
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
            return True
        except Exception:  # noqa: BLE001
            return False
    return True


_COLOR = _supports_color()


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


_step_number = 0
_TOTAL_STEPS = 6


def step(text: str) -> None:
    global _step_number
    _step_number += 1
    print(f"\n{_c('1;36', f'[{_step_number}/{_TOTAL_STEPS}]')} {_c('1', text)}")


def ok(text: str) -> None:
    print(f"  {_c('32', 'OK')}  {text}")


def warn(text: str) -> None:
    print(f"  {_c('33', '!!')}  {text}")


def fail(text: str) -> None:
    print(f"  {_c('31', 'XX')}  {text}")


def info(text: str) -> None:
    print(f"      {text}")


def ask_yes_no(question: str, default: bool, assume_yes: bool) -> bool:
    """Prompt, unless --yes was passed or there's no usable stdin (a CI
    job, a pipe), in which case the DEFAULT is taken and announced --
    never silently assumed, and never an interactive hang."""
    if assume_yes or not sys.stdin or not sys.stdin.isatty():
        info(f"{question} -> {'yes' if default else 'no'} (not asking)")
        return default
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"      {question} {suffix} ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return default
    if not answer:
        return default
    return answer in ("y", "yes")


# -- argument parsing --------------------------------------------------------

class UsageError(Exception):
    pass


class Options:
    def __init__(self) -> None:
        self.assume_yes = False
        self.extras: List[str] = []
        self.editable = False
        self.shortcut = True
        self.desktop_icon = True
        self.check_system_deps = True


def parse_args(argv: List[str]) -> Options:
    """Hand-rolled rather than argparse, for one specific reason: this
    is reached through setup.py, where an unrecognized token has to
    produce a message explaining BOTH halves of that file (installer
    flags vs. build commands) rather than argparse's bare 'unrecognized
    arguments', which would leave someone who typed `python setup.py
    instal` with no idea why."""
    opts = Options()
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            print(USAGE)
            raise SystemExit(0)
        elif arg in ("-y", "--yes"):
            opts.assume_yes = True
        elif arg in ("-e", "--editable"):
            opts.editable = True
        elif arg == "--no-shortcut":
            opts.shortcut = False
        elif arg == "--no-desktop-icon":
            opts.desktop_icon = False
        elif arg == "--skip-system-deps":
            opts.check_system_deps = False
        elif arg == "--extras" or arg.startswith("--extras="):
            if arg.startswith("--extras="):
                value = arg.split("=", 1)[1]
            else:
                i += 1
                if i >= len(argv):
                    raise UsageError("--extras needs a value, e.g. --extras scheduling")
                value = argv[i]
            opts.extras = _parse_extras(value)
        elif arg == "install":
            # Friendly alias -- see setup.py's own docstring. Reached
            # only because setup.py routes it here on purpose.
            info("('install' isn't needed -- `python setup.py` on its own "
                 "runs this installer.)")
        else:
            raise UsageError(
                f"Unrecognized option: {arg}\n\n"
                "If you meant to run a packaging command (bdist_wheel, sdist, "
                "egg_info, ...), that name has to be spelled exactly -- this "
                "file is both the installer and the setuptools build shim, and "
                "it told them apart by not recognizing this.\n\n"
                "Run `python setup.py --help` for the installer's own options."
            )
        i += 1
    return opts


def _parse_extras(value: str) -> List[str]:
    if value.strip().lower() == "all":
        # 'windows' excluded deliberately: its packages don't build off
        # Windows, so including it in 'all' would make --extras all fail
        # on Linux/macOS. It's added automatically on Windows anyway.
        return [e for e in KNOWN_EXTRAS if e != "windows"]
    requested = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [e for e in requested if e not in KNOWN_EXTRAS]
    if unknown:
        raise UsageError(
            f"Unknown extra(s): {', '.join(unknown)}. "
            f"Known extras: {', '.join(KNOWN_EXTRAS)}, or 'all'."
        )
    return requested


# -- step 1: the interpreter -------------------------------------------------

def check_python() -> bool:
    step("Checking Python")
    version = ".".join(str(p) for p in sys.version_info[:3])
    if sys.version_info < MIN_PYTHON:
        fail(f"Python {version} is too old -- "
             f"memory_asst needs {'.'.join(str(p) for p in MIN_PYTHON)} or newer.")
        info("Install a newer Python and run this again with that interpreter.")
        return False
    ok(f"Python {version} ({platform.machine()}) on {sys.platform}")
    info(f"Interpreter: {sys.executable}")

    venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    if venv:
        ok(f"Virtual environment: {sys.prefix}")
    else:
        warn("Not in a virtual environment -- installing into this Python itself.")
        info("That works, and the in-app uninstall removes it cleanly either way.")
        info("If you'd rather keep it isolated, stop now and use:")
        info(f"    {sys.executable} -m venv .venv")
        info("    . .venv/bin/activate"
             if sys.platform != "win32" else "    .venv\\Scripts\\activate")
        info("    pip install -r requirements.txt && python setup.py")
    return True


# -- step 2: pip -------------------------------------------------------------

def check_pip() -> bool:
    step("Checking pip")
    try:
        out = subprocess.run([sys.executable, "-m", "pip", "--version"],
                             capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        fail(f"Couldn't run pip: {exc}")
        return False
    if out.returncode != 0:
        fail("pip isn't available in this interpreter.")
        info(f"Try: {sys.executable} -m ensurepip --upgrade")
        return False
    ok((out.stdout or "").strip().splitlines()[0] if out.stdout else "pip present")
    return True


# -- step 3: system dependencies (Linux) -------------------------------------

# Per-distro install command for pywebview's GTK backend. The package
# NAMES differ per distro, which is exactly why this can't be one
# command -- and why pip can't do it at all. Matched against
# /etc/os-release's own ID and ID_LIKE fields.
_SYSTEM_DEP_COMMANDS = {
    "debian": "sudo apt install -y gir1.2-webkit2-4.1 gir1.2-gtk-3.0 "
              "python3-gi python3-gi-cairo",
    "fedora": "sudo dnf install -y python3-gobject gtk3 webkit2gtk4.1",
    "arch": "sudo pacman -S --needed python-gobject gtk3 webkit2gtk-4.1",
    "suse": "sudo zypper install -y python3-gobject gtk3 webkit2gtk3-soup2",
    "alpine": "sudo apk add py3-gobject3 gtk+3.0 webkit2gtk-4.1",
}


def _detect_distro_family() -> Optional[str]:
    """Map /etc/os-release to one of _SYSTEM_DEP_COMMANDS' keys, using
    ID first and then ID_LIKE (which is how a derivative like Linux
    Mint, Pop!_OS, or Manjaro declares its parent distro)."""
    path = Path("/etc/os-release")
    if not path.is_file():
        return None
    fields = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                fields[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        return None

    candidates = [fields.get("ID", "")] + (fields.get("ID_LIKE", "") or "").split()
    aliases = {
        "debian": "debian", "ubuntu": "debian", "linuxmint": "debian",
        "pop": "debian", "raspbian": "debian", "elementary": "debian",
        "fedora": "fedora", "rhel": "fedora", "centos": "fedora",
        "rocky": "fedora", "almalinux": "fedora",
        "arch": "arch", "manjaro": "arch", "endeavouros": "arch",
        "opensuse": "suse", "opensuse-leap": "suse",
        "opensuse-tumbleweed": "suse", "sles": "suse", "suse": "suse",
        "alpine": "alpine",
    }
    for candidate in candidates:
        family = aliases.get(candidate.strip().lower())
        if family:
            return family
    return None


def _gtk_webkit_present() -> Tuple[bool, str]:
    """Probe for the GTK+WebKit2 bindings in a SUBPROCESS, not in this
    process. Two reasons: importing gi here would permanently bind this
    process to a GTK version, and -- more importantly -- a broken or
    half-installed gi can abort the interpreter outright rather than
    raising, which would take the whole installer down with it."""
    probe = (
        "import gi\n"
        "gi.require_version('Gtk', '3.0')\n"
        "for v in ('4.1', '4.0'):\n"
        "    try:\n"
        "        gi.require_version('WebKit2', v)\n"
        "        break\n"
        "    except ValueError:\n"
        "        continue\n"
        "else:\n"
        "    raise SystemExit('no WebKit2 typelib')\n"
        "from gi.repository import Gtk, WebKit2\n"
        "print('ok')\n"
    )
    try:
        out = subprocess.run([sys.executable, "-c", probe],
                             capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if out.returncode == 0 and "ok" in out.stdout:
        return True, ""
    detail = (out.stderr or out.stdout or "").strip().splitlines()
    return False, detail[-1] if detail else f"exit code {out.returncode}"


def _base_interpreter() -> Optional[str]:
    """The interpreter this virtual environment was created from, or
    None when not running in one.

    Needed because of how PyGObject is distributed on Linux: `gi` is a
    C extension installed by the DISTRO (python3-gi) into the system
    Python's own dist-packages, built against one exact Python minor
    version. pip cannot install it, and a virtual environment created
    without --system-site-packages cannot see it -- so `import gi`
    fails inside the venv even though the apt packages are correctly
    installed and the system Python imports it fine.

    That combination produces a genuinely confusing failure: the
    installer says WebKit2GTK is missing, apt says every package is
    already the newest version, and the app still cannot open a
    window. Probing the base interpreter is what tells those two cases
    apart -- see check_system_deps.
    """
    if sys.prefix == getattr(sys, "base_prefix", sys.prefix):
        return None
    base = Path(sys.base_prefix)
    subdir = "Scripts" if sys.platform == "win32" else "bin"
    # The EXACT minor version first, e.g. python3.12, before the
    # generic python3. This is not a cosmetic preference: gi is a
    # compiled extension built for one specific Python minor version
    # (the .so is named like _gi.cpython-312-x86_64-linux-gnu.so), and
    # on a machine with several Pythons installed, a bare `python3`
    # may well point at a different one that genuinely cannot import
    # it. Probing that interpreter would answer the wrong question and
    # report the wrong diagnosis.
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    if sys.platform == "win32":
        names = ("python.exe",)
    else:
        names = (f"python{version}", "python3", "python")
    for name in names:
        for candidate in (base / subdir / name, base / name):
            if candidate.is_file():
                return str(candidate)
    return None


def _interpreter_has_gi(interpreter: str) -> bool:
    """Whether that specific interpreter can import gi. Kept separate
    from _gtk_webkit_present's fuller probe: all this needs to answer
    is "do the distro packages exist at all", not "is every typelib
    this app wants present"."""
    try:
        out = subprocess.run([interpreter, "-c", "import gi"],
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0


def _explain_venv_isolation(base_interpreter: str) -> None:
    """The specific, actionable message for the case above -- printed
    instead of the apt command, because telling someone to install
    packages they already have is how this wastes an afternoon."""
    warn("The GTK packages ARE installed on this system -- this virtual "
         "environment just can't see them.")
    info(f"{base_interpreter} imports gi fine; this venv does not.")
    info("")
    info("python3-gi is a system package, not a pip one, so it lives in the")
    info("system Python's own directory. A virtual environment hides that by")
    info("default. Recreate this one with --system-site-packages:")
    print()
    print(f"      {_c('1;37', 'deactivate')}")
    print(f"      {_c('1;37', 'rm -rf .venv')}")
    print(f"      {_c('1;37', 'python3 -m venv --system-site-packages .venv')}")
    print(f"      {_c('1;37', 'source .venv/bin/activate')}"
          f"   {_c('2', '# activate.fish for fish')}")
    print(f"      {_c('1;37', 'pip install -r requirements.txt && python setup.py')}")
    print()
    info("Everything else installs into the venv exactly as before; this only")
    info("lets it also see the system's GTK bindings.")


def check_system_deps(opts: Options) -> bool:
    """Returns True to continue. A missing system dependency is a
    WARNING, not a hard stop: the Python install itself still succeeds
    and is still useful (the CLI and the test suite both work without a
    renderer), and someone installing over SSH to a machine they'll use
    graphically later is a real case. The warning is loud and the exact
    command is printed, so it can't be missed."""
    step("Checking system packages")
    if not sys.platform.startswith("linux"):
        ok(f"Nothing extra needed on {sys.platform} -- "
           "pip installs everything pywebview needs there.")
        return True
    if not opts.check_system_deps:
        info("Skipped (--skip-system-deps).")
        return True

    present, detail = _gtk_webkit_present()
    if present:
        ok("GTK 3 and WebKit2 bindings found -- the app window will render.")
        return True

    # Before blaming the packages, rule out the much more confusing
    # case: they are installed, and this venv simply cannot see them.
    # See _base_interpreter's own docstring for why that happens.
    base = _base_interpreter()
    if base and _interpreter_has_gi(base):
        _explain_venv_isolation(base)
        return True

    family = _detect_distro_family()
    command = _SYSTEM_DEP_COMMANDS.get(family or "")
    warn("WebKit2GTK / GTK 3 bindings are missing.")
    info(f"Probe said: {detail}")
    info("pywebview's Linux backend needs these, and pip cannot install them")
    info("(they're system packages, not Python ones). Without them the app")
    info("installs fine but can't open its window.")

    if not command:
        warn(f"Unrecognized distribution{f' ({family})' if family else ''} -- "
             "install these with your package manager:")
        info("  the GTK 3 GObject-introspection bindings (python3-gi / "
             "python3-gobject)")
        info("  and the WebKit2GTK 4.1 typelib (gir1.2-webkit2-4.1 / "
             "webkit2gtk4.1)")
        return True

    print()
    info("For your system, that command is:")
    print(f"      {_c('1;37', command)}")
    print()

    if not shutil.which("sudo"):
        warn("sudo isn't available here -- run the command above as root yourself.")
        return True

    # Default NO: this is the one step that needs root and touches the
    # machine outside this project, so it is never the silent default.
    # assume_yes passes --yes straight through, and ask_yes_no then
    # takes the DEFAULT, which here is No. That is deliberate and is
    # what USAGE promises: -y means "don't ask me anything", and the
    # one step needing root must not become silent because of it.
    if not ask_yes_no("Run it now?", default=False, assume_yes=opts.assume_yes):
        info("Not running it. Install those packages before launching the app.")
        return True

    info("Running -- sudo may ask for your password.")
    try:
        result = subprocess.run(command, shell=True)
    except (OSError, subprocess.SubprocessError) as exc:
        fail(f"Couldn't run it: {exc}")
        return True
    if result.returncode != 0:
        warn(f"That command exited with code {result.returncode}. "
             "Install the packages manually and re-check.")
        return True

    present, detail = _gtk_webkit_present()
    if present:
        ok("Installed -- GTK 3 and WebKit2 bindings now present.")
        return True

    # "apt says everything is already installed, but the probe still
    # fails" is the signature of the venv-isolation case, so check for
    # it again here rather than falling through to the old advice about
    # package names, which was actively misleading: the names were
    # right and the packages were already there.
    base = _base_interpreter()
    if base and _interpreter_has_gi(base):
        _explain_venv_isolation(base)
        return True

    warn(f"Still not detected ({detail}).")
    if base:
        info("The packages installed, but neither this environment nor the")
        info(f"interpreter it was built from ({base}) can import gi.")
    info("The package names may differ on your release; check your distro's "
         "own docs.")
    return True


# -- step 4: install ---------------------------------------------------------

def _install_target(opts: Options) -> str:
    extras = list(opts.extras)
    if sys.platform == "win32":
        for extra in AUTO_EXTRAS_WIN32:
            if extra not in extras:
                extras.append(extra)
                info(f"Adding the '{extra}' extra automatically on Windows.")
    if extras:
        return f".[{','.join(extras)}]"
    return "."


def pip_install(opts: Options) -> bool:
    step("Installing memory_asst")
    target = _install_target(opts)
    cmd = [sys.executable, "-m", "pip", "install"]
    if opts.editable:
        cmd.append("-e")
    cmd.append(target)

    info(f"Running: {' '.join(cmd)}")
    info(f"Working directory: {PROJECT_ROOT}")
    print()
    try:
        # Output is NOT captured: a pip install can take minutes and
        # compile things, and watching it is the only feedback there is.
        result = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    except (OSError, subprocess.SubprocessError) as exc:
        fail(f"Couldn't run pip: {exc}")
        return False
    print()
    if result.returncode != 0:
        fail(f"pip install failed (exit code {result.returncode}).")
        info("Nothing else has been changed. The pip output above says why;")
        info("the most common causes are a missing compiler for a package with")
        info("no prebuilt wheel for this Python version, and no network access.")
        return False
    ok(f"Installed from {target}")
    return True


# -- step 5: shortcut --------------------------------------------------------

def make_shortcut(opts: Options) -> bool:
    """Create the shortcut by running shortcut.py out of the INSTALLED
    package, in an isolated subprocess -- deliberately not by importing
    it from this source folder.

    The difference matters and was caught by testing rather than
    reasoning: shortcut.py derives both the icon path and the launch
    command from its OWN location (see its icon_path and
    launch_target). Imported from the clone, it writes a shortcut
    pointing at the clone -- which then breaks the moment the clone is
    moved or deleted, even though the app itself is installed in
    site-packages and perfectly fine. Run from the installed copy, the
    shortcut points at the installed copy, and the clone becomes
    genuinely disposable after installing.

    An editable install (-e) is the one case where those are the same
    folder by design, so this is correct there too with no special
    casing.

    Never fatal: a failure here leaves a working installation that just
    has to be launched from a terminal, and that's what gets printed.
    """
    step("Creating the shortcut")
    if not opts.shortcut:
        info("Skipped (--no-shortcut).")
        return True

    include_desktop = "True" if opts.desktop_icon else "False"
    probe = (
        "import sys\n"
        "from memory_asst import shortcut\n"
        "if not shortcut.is_available():\n"
        "    print('UNAVAILABLE:' + sys.platform)\n"
        "    raise SystemExit(0)\n"
        f"result = shortcut.create(include_desktop={include_desktop})\n"
        "for p in result['created']:\n"
        "    print('CREATED:' + str(p))\n"
        "for p, reason in result['failed']:\n"
        "    print('FAILED:' + str(p) + '::' + reason)\n"
    )

    env = dict(os.environ)
    env["PYTHONPATH"] = ""
    try:
        out = subprocess.run([sys.executable, "-I", "-c", probe],
                             capture_output=True, text=True, timeout=180,
                             cwd=str(Path(sys.executable).parent), env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        warn(f"Couldn't create the shortcut: {exc}")
        return True

    if out.returncode != 0:
        warn("Couldn't create the shortcut.")
        for line in (out.stderr or "").strip().splitlines()[-6:]:
            info(line)
        info("The app is installed -- launch it from a terminal instead.")
        return True

    created = False
    for line in out.stdout.strip().splitlines():
        if line.startswith("CREATED:"):
            ok(f"Created {line[len('CREATED:'):]}")
            created = True
        elif line.startswith("FAILED:"):
            target, _, reason = line[len("FAILED:"):].partition("::")
            warn(f"Couldn't create {target}: {reason}")
        elif line.startswith("UNAVAILABLE:"):
            info(f"No shortcut type is implemented for "
                 f"{line[len('UNAVAILABLE:'):]} -- launch from a terminal.")
    if not created:
        info("The app is still installed -- the launch command is below.")
    return True


# -- step 6: verify ----------------------------------------------------------

def verify() -> Optional[str]:
    """Confirm the install genuinely works, from a FRESH subprocess
    with the project folder deliberately NOT on sys.path -- otherwise
    this would happily "verify" the source tree sitting right here and
    pass even if pip had installed nothing at all.

    Checks the package imports, reports its version, and confirms the
    console-script entry point exists.

    Returns the launch command that is genuinely usable right now --
    the bare `memory_asst` console script when it's really on PATH, or
    the explicit `-m memory_asst.cli` form otherwise -- so the closing
    summary tells people something that will actually work rather than
    the prettier command. Returns None if verification failed.
    """
    step("Verifying the install")

    env = dict(os.environ)
    env["PYTHONPATH"] = ""
    probe = (
        "import importlib.metadata as md, memory_asst, pathlib, sys\n"
        "print('version=' + md.version('memory_asst'))\n"
        "print('location=' + str(pathlib.Path(memory_asst.__file__).parent))\n"
        "import memory_asst.webui_app\n"
        "print('webui_app=ok')\n"
    )
    try:
        out = subprocess.run([sys.executable, "-I", "-c", probe],
                             capture_output=True, text=True, timeout=300,
                             cwd=str(Path(sys.executable).parent), env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        fail(f"Couldn't run the verification: {exc}")
        return None

    if out.returncode != 0:
        fail("The installed package doesn't import cleanly.")
        for line in (out.stderr or "").strip().splitlines()[-12:]:
            info(line)
        return None

    for line in out.stdout.strip().splitlines():
        if line.startswith("version="):
            ok(f"memory_asst {line.split('=', 1)[1]} imports correctly")
        elif line.startswith("location="):
            info(f"Installed at: {line.split('=', 1)[1]}")
        elif line == "webui_app=ok":
            ok("Application module loads")

    script = shutil.which("memory_asst")
    if script:
        ok(f"Command available: {script}")
        return "memory_asst --launch"

    warn("The `memory_asst` command isn't on your PATH.")
    info("It was installed, just into a directory PATH doesn't include --")
    info("which is normal for a virtual environment you haven't activated.")
    return f"{sys.executable} -m memory_asst.cli --launch"


# -- entry point -------------------------------------------------------------

def _print_banner() -> None:
    print()
    print(_c("1;36", "  memory_asst installer"))
    print(_c("2", "  Record PC tasks and replay them on a schedule"))
    print(_c("2", f"  {PROJECT_ROOT}"))


def _print_done(opts: Options, launch_command: str) -> None:
    print()
    print(_c("1;32", "  Done -- memory_asst is installed."))
    print()
    if not opts.editable:
        # The trap this exists for, hit while developing against this
        # very repo: a plain install COPIES the package into
        # site-packages, so pulling changes or applying a patch to the
        # checkout afterwards has no effect on what actually runs, with
        # nothing anywhere to suggest why. Said at the end, where it is
        # read, rather than buried in the README.
        print("  Note: this copied the code into your environment. If you")
        print("  change or update this folder later, run this installer again")
        print("  to pick the changes up -- or reinstall once with")
        print(f"  {_c('1;37', 'pip install -e .')} so the folder itself is what runs.")
        print()
    print("  Launch it:")
    if opts.shortcut:
        print("    from your applications menu (search for 'memory_asst'),")
        print("    or in a terminal:")
    print(f"    {_c('1;37', launch_command)}")
    print()
    print("  First run asks you to create a username and password; that same")
    print("  password gates every sensitive action afterwards, including the")
    print("  Uninstall button in the Account section, which removes the app,")
    print("  its data, and its autostart entry from this machine completely.")
    print()
    print(f"  Docs: {PROJECT_ROOT / 'README.md'}  and the in-app Docs section.")
    print()


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        opts = parse_args(argv)
    except UsageError as exc:
        print(f"\n{_c('31', 'Error')}: {exc}\n", file=sys.stderr)
        return 2

    # A clone that's missing its own pyproject.toml isn't something to
    # troubleshoot three steps later via a confusing pip error.
    if not (PROJECT_ROOT / "pyproject.toml").is_file():
        print(f"{_c('31', 'Error')}: no pyproject.toml in {PROJECT_ROOT} -- "
              "run this from inside the cloned repository.", file=sys.stderr)
        return 2

    _print_banner()

    try:
        if not check_python():
            return 1
        if not check_pip():
            return 1
        check_system_deps(opts)
        if not pip_install(opts):
            return 1
        make_shortcut(opts)
        launch_command = verify()
        if launch_command is None:
            return 1
    except KeyboardInterrupt:
        print(f"\n\n{_c('33', 'Cancelled.')} Nothing further was changed.\n")
        return 130

    _print_done(opts, launch_command)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
