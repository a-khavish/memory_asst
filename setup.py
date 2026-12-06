#!/usr/bin/env python3
"""
memory_asst -- step 3 of the git-clone install path:

    git clone <repo> && cd memory_asst
    pip install -r requirements.txt
    python setup.py          <-- this file

...after which `memory_asst` is installed and launchable from a
desktop/Start Menu shortcut as well as from a terminal.


# Why this file is two things at once, and how it tells them apart

This project's packaging metadata lives entirely in pyproject.toml
(PEP 621) -- name, version, dependencies, extras, entry point, package
data. A setup.py is NOT needed to build or install it; `pip install .`
works with no setup.py present at all.

But setuptools' own PEP 517 build backend (setuptools.build_meta, the
build-backend pyproject.toml names) will RUN a setup.py if it finds
one, as a legacy-compatibility path -- so a setup.py in this folder
can't just be an arbitrary script. If it were, `pip install .` would
execute it as a build step, which here would mean the installer
recursively invoking pip to install the very thing pip is already in
the middle of building.

So this file dispatches on how it was invoked:

  * With a distutils/setuptools COMMAND in argv -- `bdist_wheel`,
    `egg_info`, `sdist`, `build_py`, and so on, which is the only way
    pip/build/setuptools ever invoke it -- it behaves as the ordinary
    one-line setuptools shim (`setup()` with no arguments, every field
    read from pyproject.toml). Nothing custom happens, and the built
    wheel is byte-for-byte what it would be with no setup.py here.

  * Run BARE, as a human would (`python setup.py`, optionally with
    this file's own `--`-prefixed flags below), it becomes the friendly
    installer: check the interpreter, check the system packages pip
    can't install, install this project with pip, create the shortcut,
    then verify the result actually imports and runs.

The dispatch reads argv only -- deliberately not `__name__`, which
setuptools.build_meta sets to "__main__" when it execs this file, and
not the presence of an active pip process, which isn't reliably
detectable. KNOWN_BUILD_COMMANDS below is the allowlist, and anything
unrecognized that isn't one of this file's own flags is an error rather
than a guess, so a typo can never silently run the wrong half.

`python setup.py install`, the long-deprecated (and, on setuptools 80+,
removed) legacy command, is special-cased: it's what people's muscle
memory reaches for, so it's accepted as a friendly alias for running
the installer rather than being passed through to setuptools, where it
would now just fail.


# What the installer half deliberately does NOT do

It does not vendor, download, or build any dependency itself -- every
Python package comes from pip, from the exact same pinned-minimum list
pyproject.toml declares. It does not install system packages without
asking: on Linux, WebKit2GTK and friends need root, so the installer
prints the precise command for the detected distro and offers to run it
via sudo, declining gracefully (and still finishing the rest of the
install) if the person says no or sudo isn't available.

It also never touches anything outside this folder, the Python
environment it was run with, and the one shortcut file it creates --
all three of which the in-app uninstall button already knows how to
remove (see uninstall.py, and shortcut.py's own remove()).
"""

from __future__ import annotations

import sys

# Every command setuptools/distutils itself understands that pip, build,
# or a human running a real build step could pass. If argv[1] is one of
# these, this file is a build shim and nothing else -- see the module
# docstring. (Kept as a frozenset of plain strings rather than
# introspected from setuptools: this check has to work BEFORE importing
# setuptools, and must not change behavior across setuptools versions.)
KNOWN_BUILD_COMMANDS = frozenset({
    "alias", "bdist", "bdist_dumb", "bdist_egg", "bdist_rpm", "bdist_wheel",
    "build", "build_clib", "build_ext", "build_py", "build_scripts",
    "check", "clean", "develop", "dist_info", "editable_wheel", "egg_info",
    "install_egg_info", "install_lib", "install_scripts", "rotate",
    "saveopts", "sdist", "setopt", "test", "upload", "upload_docs",
})


def _is_build_invocation(argv: list) -> bool:
    """True when this file was run by pip/build/setuptools as a build
    backend rather than by a person wanting the installer.

    Only a real command token counts. A leading `--global-option`-style
    flag (`--quiet`, `--dry-run`, ...) can legitimately precede the
    command in a distutils invocation, so flags are skipped over rather
    than treated as the answer -- except for this file's own installer
    flags, which are checked by the installer's own parser and can't
    collide, since none of them is a distutils global option.
    """
    for arg in argv:
        if arg.startswith("-"):
            continue
        return arg in KNOWN_BUILD_COMMANDS
    return False


if _is_build_invocation(sys.argv[1:]):
    # The ordinary setuptools shim: every field comes from
    # pyproject.toml. Nothing this file adds is in effect here.
    from setuptools import setup

    setup()
else:
    # The installer. Imported lazily and only on this branch so that a
    # build never even loads it -- and so the installer's own imports
    # can't affect, or be affected by, the build environment pip
    # constructs (which deliberately contains only setuptools+wheel).
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent / "packaging"))

    from install_app import main as _install_main  # noqa: E402

    raise SystemExit(_install_main(sys.argv[1:]))
