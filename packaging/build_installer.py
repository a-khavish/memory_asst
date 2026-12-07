#!/usr/bin/env python3
"""
Builds install method 2: the packaged installer that does everything
for the person -- no Python, no pip, no git clone, no terminal.

    python packaging/build_installer.py

This is a BUILD tool, run by whoever publishes a release, not by
whoever installs the app. It produces, in dist/:

  Linux    memory_asst-<version>-linux-<arch>.run
           A self-extracting installer. Run it (or double-click it once
           marked executable) and it unpacks the application into
           ~/.local/share/memory_asst, writes the marker file the
           in-app uninstall looks for, and registers the applications-
           menu entry. Per-user, so it never needs sudo -- which also
           means the in-app uninstall can remove all of it without
           needing root either.

  Windows  memory_asst-<version>-windows-setup.exe
           A normal Windows installer, built with Inno Setup (free, and
           the de-facto standard for this). Installs per-user into
           %LOCALAPPDATA%\\Programs\\memory_asst with Start Menu and
           optional desktop shortcuts, and registers properly in
           Apps & features so Windows' own uninstaller works too --
           alongside, not instead of, the in-app Uninstall button.
           If Inno Setup's compiler (ISCC.exe) isn't on PATH this still
           writes the .iss script and tells you the one command to run.

  Both     memory_asst-<version>-<platform>-<arch>.{tar.gz,zip}
           The plain bundle, for anyone who would rather extract it
           themselves. Deliberately carries NO marker file, so the
           in-app uninstall will decline to delete a folder it can't
           confirm is an installation -- see
           uninstall.detect_frozen_install_dir.

# Cross-building is not attempted, on purpose

A PyInstaller bundle contains real native binaries for the platform it
was built on. There is no supported way to build a Windows exe from
Linux (Wine is not a supported configuration and silently produces
broken bundles), so this builds for the platform it runs on and says so
plainly rather than appearing to offer something it can't deliver. The
repository's CI workflow is what produces all platforms' artifacts for
a release, by running this same script on each runner.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PACKAGING_DIR = PROJECT_ROOT / "packaging"
SPEC_FILE = PACKAGING_DIR / "memory_asst.spec"
DIST_DIR = PROJECT_ROOT / "dist"
BUILD_DIR = PROJECT_ROOT / "build"
BUNDLE_NAME = "memory_asst"

# Must match uninstall.FROZEN_INSTALL_MARKER. Not imported from there,
# because this script runs as a build tool in an environment that need
# not have memory_asst importable -- tests/test_build_installer.py
# asserts the two are equal, so this can't drift silently.
FROZEN_INSTALL_MARKER = ".memory_asst_install"


def read_version() -> str:
    """The version from pyproject.toml, without requiring tomllib (so
    this build script still runs on Python 3.9/3.10)."""
    text = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    in_project = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_project = stripped == "[project]"
            continue
        if in_project and stripped.startswith("version"):
            return stripped.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("Couldn't find version in pyproject.toml")


def platform_tag() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def arch_tag() -> str:
    machine = platform.machine().lower()
    return {"amd64": "x86_64", "x86_64": "x86_64",
            "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine or "unknown")


def say(text: str) -> None:
    print(f"\n==> {text}", flush=True)


# -- step 1: PyInstaller bundle ----------------------------------------------

def check_pyinstaller() -> bool:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller isn't installed. Install it with:\n"
              f"    {sys.executable} -m pip install pyinstaller\n", file=sys.stderr)
        return False
    return True


def run_pyinstaller(clean: bool) -> Path:
    say("Building the application bundle with PyInstaller")
    cmd = [sys.executable, "-m", "PyInstaller", str(SPEC_FILE),
           "--distpath", str(DIST_DIR), "--workpath", str(BUILD_DIR),
           "--noconfirm"]
    if clean:
        cmd.append("--clean")
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        raise SystemExit(f"PyInstaller failed (exit code {result.returncode}).")

    bundle = DIST_DIR / BUNDLE_NAME
    if not bundle.is_dir():
        raise SystemExit(f"Expected a bundle directory at {bundle}, but it isn't there.")

    exe_name = f"{BUNDLE_NAME}.exe" if sys.platform == "win32" else BUNDLE_NAME
    if not (bundle / exe_name).is_file():
        raise SystemExit(f"The bundle has no {exe_name} in it -- the build didn't "
                         "produce a runnable application.")
    say(f"Bundle built: {bundle}")
    return bundle


def smoke_test(bundle: Path) -> bool:
    """Run the bundled executable's own --help and require it to work.

    This is the single most valuable check in this script. A PyInstaller
    build almost never fails loudly; it fails by producing an exe that
    dies on launch with a missing hidden import, which without this
    would be discovered by whoever downloads the installer. --help is
    used because it exercises the real bundled interpreter, the real
    package imports, and cli.py's own argument handling, while needing
    no display and starting no automation.
    """
    say("Smoke-testing the bundled executable")
    exe = bundle / (f"{BUNDLE_NAME}.exe" if sys.platform == "win32" else BUNDLE_NAME)
    try:
        out = subprocess.run([str(exe), "--help"], capture_output=True,
                             text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"    FAILED to run it at all: {exc}", file=sys.stderr)
        return False
    combined = (out.stdout or "") + (out.stderr or "")
    if out.returncode != 0 or "memory_asst" not in combined:
        print(f"    FAILED (exit {out.returncode}). Output:", file=sys.stderr)
        for line in combined.strip().splitlines()[-25:]:
            print(f"      {line}", file=sys.stderr)
        return False
    print("    OK -- the bundled app runs and its CLI responds.")

    # --help proves the bundle starts and imports the package. It does
    # NOT prove the app can open a window, because nothing in that path
    # touches the GUI backend -- which is how a Linux bundle with no
    # PyGObject in it passed this check and shipped, only to die on
    # launch with "You must have either QT or GTK with Python
    # extensions installed".
    #
    # On Linux that backend is PyGObject, which is a compiled system
    # package pip cannot provide. PyInstaller can only bundle it if the
    # interpreter running the build can import it, and an isolated
    # virtual environment (or a CI setup-python install) cannot see the
    # distro's copy. So the presence of gi in the output is the one
    # cheap, reliable signal that this bundle will actually render.
    if sys.platform.startswith("linux") and not _bundle_has_pygobject(bundle):
        print("\n    FAILED: no PyGObject (gi) in the bundle.\n"
              "    This bundle would install cleanly and then fail to open a\n"
              "    window. PyInstaller could not bundle gi because the Python\n"
              "    running this build cannot import it.\n\n"
              "    Build with an interpreter that can, e.g.:\n"
              "        sudo apt install python3-gi python3-gi-cairo "
              "gir1.2-gtk-3.0 gir1.2-webkit2-4.1\n"
              "        python3 -m venv --system-site-packages .venv-build\n"
              "        ./.venv-build/bin/pip install -r requirements.txt pyinstaller\n"
              "        xvfb-run -a ./.venv-build/bin/python "
              "packaging/build_installer.py\n", file=sys.stderr)
        return False
    return True


def _bundle_has_pygobject(bundle: Path) -> bool:
    """Whether PyGObject's compiled extension made it into the bundle.

    Checked by looking for the real _gi*.so rather than for a `gi`
    directory or an importable name: gi is only useful here with its
    compiled half, and a pure-Python stub or a stray directory would
    satisfy a looser check while still failing at runtime.
    """
    try:
        return any(bundle.rglob("_gi*.so"))
    except OSError:
        return False


# -- step 2: plain archive ---------------------------------------------------

def make_archive(bundle: Path, version: str) -> Path:
    say("Packing the plain archive")
    base = f"{BUNDLE_NAME}-{version}-{platform_tag()}-{arch_tag()}"
    if sys.platform == "win32":
        target = DIST_DIR / f"{base}.zip"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    zf.write(path, Path(BUNDLE_NAME) / path.relative_to(bundle))
    else:
        target = DIST_DIR / f"{base}.tar.gz"
        with tarfile.open(target, "w:gz") as tf:
            tf.add(bundle, arcname=BUNDLE_NAME)
    print(f"    {target.name}  ({target.stat().st_size / 1_048_576:.1f} MiB)")
    return target


# -- step 3a: Linux self-extracting installer --------------------------------

_LINUX_INSTALLER_HEADER = r'''#!/bin/sh
# memory_asst {version} -- self-extracting installer for Linux.
#
# Everything below __PAYLOAD_BELOW__ is a gzipped tar of the
# application. This header unpacks it and registers the app for the
# CURRENT USER ONLY -- deliberately: a per-user install needs no sudo,
# touches nothing outside $HOME, and can therefore be removed in full
# by the app's own in-app Uninstall button without needing root. A
# system-wide install could not make that promise.
#
# Usage:
#   sh {installer_name}                 install (or reinstall) for this user
#   sh {installer_name} --prefix DIR    install somewhere else
#   sh {installer_name} --extract DIR   just unpack, register nothing
#   sh {installer_name} --help
#
# POSIX sh, not bash: this has to run on distros where /bin/sh is dash
# and on minimal systems with no bash at all.

set -eu

APP_NAME="memory_asst"
VERSION="{version}"
MARKER="{marker}"
PREFIX="${{XDG_DATA_HOME:-$HOME/.local/share}}"
EXTRACT_ONLY=""
WITH_DESKTOP_ICON="yes"

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix) PREFIX="${{2:?--prefix needs a directory}}"; shift 2 ;;
        --prefix=*) PREFIX="${{1#*=}}"; shift ;;
        --extract) EXTRACT_ONLY="${{2:?--extract needs a directory}}"; shift 2 ;;
        --extract=*) EXTRACT_ONLY="${{1#*=}}"; shift ;;
        --no-desktop-icon) WITH_DESKTOP_ICON=""; shift ;;
        -h|--help)
            sed -n '2,28p' "$0" | sed 's/^# \{{0,1\}}//'
            exit 0 ;;
        *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
    esac
done

printf '\n  memory_asst %s installer\n\n' "$VERSION"

if [ -n "$EXTRACT_ONLY" ]; then
    TARGET="$EXTRACT_ONLY"
else
    TARGET="$PREFIX/$APP_NAME"
fi

# Unpack to a temporary sibling and swap it in, so a failure partway
# through can never leave a half-replaced installation behind.
PARENT=$(dirname "$TARGET")
mkdir -p "$PARENT"
STAGING=$(mktemp -d "$PARENT/.{app_name}-install-XXXXXX")
cleanup() {{ rm -rf "$STAGING"; }}
trap cleanup EXIT INT TERM

printf '  Unpacking...\n'
ARCHIVE_LINE=$(awk '/^__PAYLOAD_BELOW__$/ {{ print NR + 1; exit 0; }}' "$0")
tail -n "+$ARCHIVE_LINE" "$0" | gzip -cd | (cd "$STAGING" && tar xf -)

if [ ! -x "$STAGING/$APP_NAME/$APP_NAME" ]; then
    echo "  ERROR: the payload didn't unpack correctly; nothing was installed." >&2
    exit 1
fi

if [ -d "$TARGET" ]; then
    printf '  Replacing the existing install at %s\n' "$TARGET"
    OLD=$(mktemp -d "$PARENT/.{app_name}-old-XXXXXX")
    mv "$TARGET" "$OLD/previous"
    mv "$STAGING/$APP_NAME" "$TARGET" || {{ mv "$OLD/previous" "$TARGET"; exit 1; }}
    rm -rf "$OLD"
else
    mv "$STAGING/$APP_NAME" "$TARGET"
fi
printf '  Installed to %s\n' "$TARGET"

if [ -n "$EXTRACT_ONLY" ]; then
    printf '\n  Extracted only, as asked -- nothing registered, and no\n'
    printf '  uninstall marker written, so the app will leave this folder\n'
    printf '  alone if you use its Uninstall button. Run it with:\n'
    printf '      %s/%s\n\n' "$TARGET" "$APP_NAME"
    exit 0
fi

# The marker that authorizes the in-app uninstall to delete this whole
# directory. Written ONLY on a real install, never on --extract --
# see uninstall.detect_frozen_install_dir for why that distinction
# exists and why it's a planted file rather than something inferred.
cat > "$TARGET/$MARKER" <<MARKEREOF
memory_asst $VERSION
Installed by the packaged installer on $(date -u '+%Y-%m-%dT%H:%M:%SZ').
This file marks this directory as a memory_asst installation, which is
what allows the app's own Uninstall button to remove it completely.
Deleting this file does not break the app; it only means the in-app
uninstall will leave this folder for you to delete yourself.
MARKEREOF

APPS_DIR="${{XDG_DATA_HOME:-$HOME/.local/share}}/applications"
mkdir -p "$APPS_DIR"
ICON="$TARGET/_internal/memory_asst/assets/icon.png"
[ -f "$ICON" ] || ICON="$TARGET/memory_asst/assets/icon.png"

write_entry() {{
    cat > "$1" <<DESKTOPEOF
[Desktop Entry]
Type=Application
Version=1.0
Name=memory_asst
Comment=Record PC tasks and replay them on a schedule
Exec="$TARGET/$APP_NAME"
Icon=$ICON
Terminal=false
Categories=Utility;Development;
Keywords=automation;macro;record;replay;scheduler;
StartupNotify=true
StartupWMClass=memory_asst
DESKTOPEOF
    chmod 755 "$1"
}}

write_entry "$APPS_DIR/$APP_NAME.desktop"
printf '  Added to your applications menu\n'

if [ -n "$WITH_DESKTOP_ICON" ]; then
    DESKTOP_DIR=$(xdg-user-dir DESKTOP 2>/dev/null || true)
    if [ -n "${{DESKTOP_DIR:-}}" ] && [ -d "$DESKTOP_DIR" ] && [ "$DESKTOP_DIR" != "$HOME" ]; then
        write_entry "$DESKTOP_DIR/$APP_NAME.desktop"
        printf '  Added a desktop icon\n'
    fi
fi

command -v update-desktop-database >/dev/null 2>&1 && \
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true

# pywebview's GTK backend needs WebKit2GTK, which is a system package
# and cannot be bundled into a portable archive: its own loadable
# modules and typelibs are tied to the system's GTK/GLib. So this is
# checked and reported, not shipped.
printf '\n'
if command -v pkg-config >/dev/null 2>&1 && \
   ! pkg-config --exists webkit2gtk-4.1 webkit2gtk-4.0 2>/dev/null; then
    printf '  NOTE: WebKit2GTK was not detected. The app needs it to draw its\n'
    printf '        window. Install it with your package manager, e.g.\n'
    printf '          Debian/Ubuntu: sudo apt install gir1.2-webkit2-4.1\n'
    printf '          Fedora:        sudo dnf install webkit2gtk4.1\n'
    printf '          Arch:          sudo pacman -S webkit2gtk-4.1\n\n'
fi

printf '  Done. Launch memory_asst from your applications menu, or run:\n'
printf '      %s/%s\n\n' "$TARGET" "$APP_NAME"
printf '  To remove it later: open the app, go to Account, and use the\n'
printf '  Uninstall button -- it removes this folder, your data, the\n'
printf '  shortcut and the startup entry. Or just delete %s.\n\n' "$TARGET"

exit 0
__PAYLOAD_BELOW__
'''


def make_linux_installer(bundle: Path, version: str) -> Path:
    say("Building the Linux self-extracting installer")
    name = f"{BUNDLE_NAME}-{version}-linux-{arch_tag()}.run"
    target = DIST_DIR / name

    payload = DIST_DIR / "_payload.tar.gz"
    with tarfile.open(payload, "w:gz") as tf:
        tf.add(bundle, arcname=BUNDLE_NAME)

    header = _LINUX_INSTALLER_HEADER.format(
        version=version, marker=FROZEN_INSTALL_MARKER,
        installer_name=name, app_name=BUNDLE_NAME,
    )
    try:
        with open(target, "wb") as out:
            out.write(header.encode("utf-8"))
            with open(payload, "rb") as src:
                shutil.copyfileobj(src, out)
    finally:
        payload.unlink(missing_ok=True)

    target.chmod(0o755)
    print(f"    {target.name}  ({target.stat().st_size / 1_048_576:.1f} MiB)")
    return target


# -- step 3b: Windows Inno Setup installer -----------------------------------

_ISS_TEMPLATE = r'''; memory_asst {version} -- Inno Setup script.
; Generated by packaging/build_installer.py; edits here are overwritten
; on the next build. Compile with:  ISCC "{iss_name}"
;
; PrivilegesRequired=lowest, i.e. a per-user install into
; %LOCALAPPDATA%\Programs: no UAC prompt, nothing written outside the
; person's own profile, and -- the reason that matters here -- the app's
; own in-app Uninstall button can then remove the whole installation
; without needing administrator rights it has no other reason to ask
; for.

#define AppName "memory_asst"
#define AppVersion "{version}"
#define AppExeName "memory_asst.exe"

[Setup]
AppId={{{{8C4F2A91-6D3B-4E7A-9F15-2B8E6C0A4D73}}}}
AppName={{#AppName}}
AppVersion={{#AppVersion}}
AppPublisher=memory_asst
DefaultDirName={{autopf}}\{{#AppName}}
DefaultGroupName={{#AppName}}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={output_dir}
OutputBaseFilename={output_basename}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={{app}}\{{#AppExeName}}
LicenseFile={license_file}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{{cm:CreateDesktopIcon}}"; \
    GroupDescription: "{{cm:AdditionalIcons}}"; Flags: unchecked

[Files]
Source: "{bundle_dir}\*"; DestDir: "{{app}}"; \
    Flags: ignoreversion recursesubdirs createallsubdirs
; The marker that authorizes the in-app uninstall to remove this whole
; directory -- see uninstall.detect_frozen_install_dir. Written here, by
; the installer, because its whole purpose is to be an assertion that
; THIS directory was created to hold only this application.
Source: "{marker_file}"; DestDir: "{{app}}"; DestName: "{marker_name}"; \
    Flags: ignoreversion

[Icons]
Name: "{{group}}\{{#AppName}}"; Filename: "{{app}}\{{#AppExeName}}"
Name: "{{userdesktop}}\{{#AppName}}"; Filename: "{{app}}\{{#AppExeName}}"; \
    Tasks: desktopicon

[Run]
Filename: "{{app}}\{{#AppExeName}}"; \
    Description: "{{cm:LaunchProgram,{{#AppName}}}}"; \
    Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Windows' own uninstaller removes what it installed. These are created
; by the app at runtime, so they have to be named explicitly, and this
; is the path someone takes when they uninstall from Apps & features
; rather than from inside the app. The app's own data directory is NOT
; listed: recorded tasks are the person's own work, and silently
; deleting them from an OS-level uninstall would be wrong. The in-app
; Uninstall button is the one that removes data, because there it is an
; explicit, password-confirmed choice.
Type: filesandordirs; Name: "{{app}}\_internal\__pycache__"
Type: files; Name: "{{app}}\{marker_name}"
Type: dirifempty; Name: "{{app}}"
'''


def make_windows_installer(bundle: Path, version: str) -> Optional[Path]:
    say("Building the Windows installer (Inno Setup)")
    basename = f"{BUNDLE_NAME}-{version}-windows-setup"
    iss_name = f"{BUNDLE_NAME}.iss"
    iss_path = PACKAGING_DIR / iss_name

    marker_file = PACKAGING_DIR / "_install_marker.txt"
    marker_file.write_text(
        f"memory_asst {version}\n"
        "Installed by the packaged Windows installer.\n"
        "This file marks this directory as a memory_asst installation, which\n"
        "is what allows the app's own Uninstall button to remove it\n"
        "completely. Deleting this file does not break the app; it only means\n"
        "the in-app uninstall will leave this folder for you to delete.\n",
        encoding="utf-8",
    )

    license_file = PROJECT_ROOT / "LICENSE"
    iss_path.write_text(_ISS_TEMPLATE.format(
        version=version, iss_name=iss_name,
        output_dir=str(DIST_DIR), output_basename=basename,
        bundle_dir=str(bundle), marker_file=str(marker_file),
        marker_name=FROZEN_INSTALL_MARKER,
        license_file=str(license_file) if license_file.is_file() else "",
    ), encoding="utf-8")
    print(f"    Wrote {iss_path}")

    compiler = shutil.which("ISCC") or shutil.which("iscc")
    if not compiler:
        print("    Inno Setup's compiler (ISCC.exe) isn't on PATH, so the .exe\n"
              "    wasn't built. Install Inno Setup (https://jrsoftware.org/isdl.php)\n"
              f"    and run:   ISCC \"{iss_path}\"")
        return None

    result = subprocess.run([compiler, str(iss_path)], cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        print(f"    ISCC failed (exit code {result.returncode}).", file=sys.stderr)
        return None
    produced = DIST_DIR / f"{basename}.exe"
    if produced.is_file():
        print(f"    {produced.name}  ({produced.stat().st_size / 1_048_576:.1f} MiB)")
        return produced
    return None


# -- entry point -------------------------------------------------------------

def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the packaged memory_asst installer for this platform.")
    parser.add_argument("--clean", action="store_true",
                        help="Discard PyInstaller's cached analysis first. Slower, "
                             "but the right thing after changing dependencies.")
    parser.add_argument("--skip-smoke-test", action="store_true",
                        help="Don't run the bundled exe's --help afterwards. Only "
                             "useful on a build machine that can't execute it.")
    parser.add_argument("--archive-only", action="store_true",
                        help="Build the bundle and the plain archive, but no "
                             "platform installer.")
    args = parser.parse_args(argv)

    if not SPEC_FILE.is_file():
        print(f"Missing spec file: {SPEC_FILE}", file=sys.stderr)
        return 2
    if not check_pyinstaller():
        return 2

    version = read_version()
    print(f"\n  memory_asst {version} -- packaged installer build")
    print(f"  Platform: {platform_tag()} / {arch_tag()}")
    if sys.platform == "darwin":
        print("  Note: this produces memory_asst.app; shortcut registration on\n"
              "        macOS is the bundle itself (see shortcut.py).")

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    bundle = run_pyinstaller(clean=args.clean)

    if not args.skip_smoke_test and not smoke_test(bundle):
        print("\n  Stopping: the bundle doesn't run, so there's no point packaging\n"
              "  it. The output above says what's missing -- almost always a\n"
              "  hidden import to add to packaging/memory_asst.spec.\n",
              file=sys.stderr)
        return 1

    artifacts = [make_archive(bundle, version)]

    if not args.archive_only:
        if sys.platform.startswith("linux"):
            artifacts.append(make_linux_installer(bundle, version))
        elif sys.platform == "win32":
            produced = make_windows_installer(bundle, version)
            if produced:
                artifacts.append(produced)
        else:
            print(f"\n  No packaged installer is implemented for {sys.platform}; "
                  "the archive above is the deliverable there.")

    print("\n  Build complete. In dist/:")
    for path in artifacts:
        if path:
            print(f"    {path.name}")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
