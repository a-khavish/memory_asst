"""
Detects whether the OS's own interactive desktop is currently LOCKED --
the one piece of environment awareness this whole app previously had
zero of anywhere (player.py's own input simulation, screen_recorder.py/
ocr.py's own full-desktop screenshots -- none of it ever checked this).

# Why this matters at all

On Windows specifically, input-simulation calls made while the
workstation is locked do not error -- they simply have no effect (the
secure Winlogon desktop that's actually receiving input isn't the one
memory_asst is clicking/typing into), and any screenshot taken lands on
the LOCK SCREEN itself, not the real desktop a task was recorded
against. A scheduled run that happens to execute entirely against a
locked session doesn't fail loudly -- every click lands nowhere, every
image/OCR match fails to find its target (and, per events.py's own
default on_not_found of "continue" rather than "stop_fail", playback
just keeps going regardless) -- and still gets reported "completed
successfully" at the end. webui_app.py's own scheduler is the one
actual caller of this module (see that file's own _schedule_worker and
_run_scheduled_item) -- this module itself only answers the one
question "is the session locked right now", nothing about what to do
about it.

# Windows detection

The well-established technique: OpenInputDesktop() succeeds and
returns a real desktop handle only when the calling process can open
the desktop currently receiving user input. A locked workstation
switches the input desktop to Winlogon's own secure desktop, which an
ordinary process can't open -- so OpenInputDesktop() itself fails
(GetLastError() ERROR_ACCESS_DENIED, in practice) the moment the
session is locked, and succeeds again the instant it's unlocked. This
needs no new dependency: implemented directly via ctypes against
user32.dll, the same "stdlib/ctypes over a new dependency" preference
autostart.py's own winreg usage and ffmpeg_installer.py's own subprocess
calls already follow. (An alternative some tools use -- comparing
GetUserObjectInformationW's own name for the desktop returned by
OpenInputDesktop against "Default" -- is NOT needed: OpenInputDesktop
already fails outright while locked, before there'd even be a name to
compare.)

# Linux/X11 detection

There's no single universal API the way Windows has one. This checks,
in order, the first of these that actually answers:

1. `loginctl show-session <session> -p LockedHint` (systemd-logind's own
   session property -- present on most modern distros regardless of
   desktop environment, since logind itself is what actually owns
   "is this session locked" independent of which DE set it).
2. The `org.freedesktop.ScreenSaver` D-Bus interface's own GetActive
   method (what GNOME/KDE/XFCE's own lock-screen implementations
   commonly register) -- via `busctl` or `dbus-send` as a subprocess,
   since this codebase has no D-Bus client library as a dependency and
   adding one for this one check isn't worth it.

Both are subprocess calls to tools that may not exist in every
environment (a minimal server install, a sandbox with no systemd/dbus
at all -- exactly this project's own dev sandbox) -- each attempt fails
soft (a missing binary, non-zero exit, unparseable output) and falls
through to the next, and if NONE of them can answer, is_session_locked()
returns None rather than guessing.

# The fail-open decision

When detection itself is unavailable (an unsupported platform, or every
Linux technique above came up empty), is_session_locked() returns None
-- and every real caller in webui_app.py treats None the same as False
("assume not locked"). This is deliberate: this feature's whole point
is to stop a scheduled run from silently wasting time against a lock
screen it can't detect -- it must never become a SECOND way for the
scheduler to silently do nothing, this time because lock-detection
itself doesn't work in someone's particular environment. A false
negative here (fails to notice a real lock) reproduces exactly today's
pre-existing gap; a false positive (refuses to ever run because
detection is broken) would be a strictly worse regression -- an
automation tool that mysteriously stopped scheduling anything at all is
a harder problem for someone to diagnose than the one this feature
exists to fix.

# What this module does NOT do

No polling loop, no caching, no background thread of its own -- just a
cheap, synchronous, side-effect-free check, safe to call as often as a
caller likes (webui_app.py calls it roughly once a second from its own
scheduler-side polling; see that file for why). Nothing here ever
raises -- every platform branch below catches its own specific failure
modes and falls through to returning None, the same "never let a
diagnostics-style check itself take down real work" contract
notifications.py's own module docstring already follows.

# Verification honesty

This sandbox has no real OS session/lock state to test against --
Linux here has no logind session and no D-Bus session bus, and there is
of course no real Windows desktop at all. The Linux subprocess calls
are verified for correctness of parsing/fallback logic via mocking
subprocess.run; the Windows ctypes call is verified the same way every
other Windows-only code path in this project already is (see
autostart.py's own docstring): checked for API-correctness against
Microsoft's own documented OpenInputDesktop/CloseDesktop usage, via
mocking ctypes.windll itself, never against a real Windows machine.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Optional


def is_available() -> bool:
    """Whether this platform has ANY detection technique implemented
    at all -- distinct from whether a real answer is actually obtained
    on a given call (see is_session_locked's own None case for that).
    macOS is deliberately out of scope, per this project's own earlier
    platform-parity notes already scoping it out elsewhere (see
    autostart.py)."""
    return sys.platform == "win32" or sys.platform.startswith("linux")


def is_session_locked() -> Optional[bool]:
    """True if the interactive desktop is currently locked, False if
    it's not, None if this couldn't be determined at all (unsupported
    platform, or every technique available on this one failed to
    answer) -- see this module's own docstring for the fail-open
    reasoning callers should apply to that None case. Never raises."""
    if sys.platform == "win32":
        return _is_locked_windows()
    if sys.platform.startswith("linux"):
        return _is_locked_linux()
    return None


# -- Windows: OpenInputDesktop() ---------------------------------------------

def _is_locked_windows() -> Optional[bool]:
    """See this module's own docstring for the full OpenInputDesktop
    reasoning. Returns None (rather than guessing) if user32 itself
    can't be loaded, or an unexpected win32 error happens -- something
    genuinely wrong with the environment, not evidence either way about
    whether the session is locked."""
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        DESKTOP_SWITCHDESKTOP = 0x0100
        desktop = user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not desktop:
            # ERROR_ACCESS_DENIED in practice -- the input desktop right
            # now is Winlogon's own secure desktop, not this process's,
            # meaning the session is locked (or a UAC prompt/similar
            # secure-desktop moment is showing -- treated the same way:
            # not the normal interactive desktop this app automates
            # against, so a run should treat it exactly like "locked").
            return True
        user32.CloseDesktop(desktop)
        return False
    except (OSError, AttributeError, ValueError):
        return None


# -- Linux: logind LockedHint, falling back to ScreenSaver D-Bus ------------

def _is_locked_linux() -> Optional[bool]:
    result = _is_locked_linux_logind()
    if result is not None:
        return result
    return _is_locked_linux_screensaver_dbus()


def _is_locked_linux_logind() -> Optional[bool]:
    """`loginctl show-session <session> -p LockedHint` -- see this
    module's own docstring for why this is tried first. Uses
    `loginctl show-session` with no session ID (many loginctl builds
    default to the caller's own current session when none is given);
    falls through to None on anything unexpected -- missing binary, no
    active session, unparseable output -- rather than guessing."""
    try:
        proc = subprocess.run(
            ["loginctl", "show-session", "-p", "LockedHint"],
            capture_output=True, text=True, timeout=3,
        )
        if proc.returncode != 0:
            return None
        for line in proc.stdout.splitlines():
            if line.startswith("LockedHint="):
                return line.split("=", 1)[1].strip().lower() == "yes"
        return None
    except (OSError, subprocess.SubprocessError):
        return None


def _is_locked_linux_screensaver_dbus() -> Optional[bool]:
    """org.freedesktop.ScreenSaver's own GetActive method, called via
    `busctl` (systemd's own D-Bus CLI, more consistently available
    alongside loginctl than the older `dbus-send` on most modern
    distros) -- see this module's own docstring for why this specific
    interface. Falls through to None on anything the ScreenSaver
    interface isn't actually registered for (most headless/minimal
    installs, this project's own dev sandbox included) rather than
    guessing."""
    try:
        proc = subprocess.run(
            ["busctl", "--user", "call",
             "org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver",
             "org.freedesktop.ScreenSaver", "GetActive"],
            capture_output=True, text=True, timeout=3,
        )
        if proc.returncode != 0:
            return None
        # Expected busctl reply shape: "b true" or "b false".
        parts = proc.stdout.split()
        if len(parts) >= 2 and parts[0] == "b":
            return parts[1].strip().lower() == "true"
        return None
    except (OSError, subprocess.SubprocessError):
        return None
