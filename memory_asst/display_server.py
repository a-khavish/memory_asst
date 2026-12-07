"""
Which display server this Linux session is running, and what that means
for a tool whose entire job is capturing and replaying global input.

# Why this module exists

Wayland does not let an application observe input delivered to other
applications. That is a deliberate, central security property of the
protocol, not a missing feature, a permission this app could request,
or a bug to work around: under X11 any client could silently watch
every keystroke in every window, and closing that hole is much of why
Wayland exists.

The consequence here is total rather than partial. Recording captures
nothing. Global hotkeys never fire. Playback cannot inject into native
Wayland windows. The app itself still launches and renders perfectly
well, because drawing a window is exactly what Wayland does support --
which is precisely what makes this confusing to run into. Everything
looks fine until you press record and get an empty task back.

Before this module existed that produced a genuinely misleading
message: "No events were captured (did you interact with anything while
recording?)", which blames the person for a thing that could not have
worked however hard they mashed the keyboard. Reported from a clean
install on Ubuntu 26.04, which ships no X11 session at all.

# Why detection is by environment variable rather than by trying

The obvious alternative -- attempt a capture, see whether anything
arrives -- cannot distinguish "Wayland is blocking this" from "the
person genuinely did not press anything", because both look like
silence. The environment tells us directly and immediately, before any
countdown is wasted.

WAYLAND_DISPLAY is the primary signal and XDG_SESSION_TYPE the
confirming one. DISPLAY is deliberately NOT treated as evidence of X11:
XWayland sets it on a Wayland session, which is exactly how an X11
client ends up connecting successfully, receiving no global events, and
reporting nothing wrong.

# What this module does not claim

It reports the session type. It does not attempt to make capture work
on Wayland. That would mean reading /dev/input/event* through evdev,
bypassing the display server entirely -- real, but a substantial
feature needing group membership the person may not have, and pynput's
own non-X11 backend covers keyboard only, not mouse, so clicks would
still be missed. Promising a workaround this module cannot deliver
would be worse than saying plainly that it does not work here.
"""

from __future__ import annotations

import os
import sys
from typing import Optional

WAYLAND = "wayland"
X11 = "x11"
UNKNOWN = "unknown"
NOT_APPLICABLE = "n/a"


def session_type(env: Optional[dict] = None) -> str:
    """One of WAYLAND / X11 / UNKNOWN, or NOT_APPLICABLE off Linux.

    `env` exists for testing -- the real call reads os.environ.
    """
    if not sys.platform.startswith("linux"):
        return NOT_APPLICABLE

    environ = os.environ if env is None else env

    declared = (environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if declared == "wayland":
        return WAYLAND
    if declared == "x11":
        # Trusted over WAYLAND_DISPLAY: a leftover WAYLAND_DISPLAY in an
        # inherited environment is possible, whereas a session
        # explicitly declaring itself x11 is the session manager's own
        # statement about what it started.
        return X11

    # No declaration (a bare login, a terminal multiplexer, a service):
    # fall back to the sockets themselves. WAYLAND_DISPLAY first,
    # because DISPLAY is also set under XWayland and so cannot rule
    # Wayland out -- see this module's own docstring.
    if environ.get("WAYLAND_DISPLAY"):
        return WAYLAND
    if environ.get("DISPLAY"):
        return X11
    return UNKNOWN


def is_wayland(env: Optional[dict] = None) -> bool:
    return session_type(env) == WAYLAND


def input_capture_supported(env: Optional[dict] = None) -> bool:
    """Whether global input capture can work in this session at all.

    UNKNOWN counts as supported: a headless CI run, a container, or an
    unusual session manager all land there, and refusing to work on a
    guess would be worse than attempting it and failing honestly.
    """
    return session_type(env) != WAYLAND


# The one-paragraph explanation, kept here rather than written out at
# each call site so the wording stays identical everywhere it appears
# (the CLI, the Record screen's own error, and the startup warning).
_WAYLAND_SHORT = (
    "This is a Wayland session, and Wayland does not allow any application "
    "to see input sent to other windows. That is a deliberate security "
    "feature of Wayland, not a setting that can be changed or a permission "
    "that can be granted."
)

_WAYLAND_CONSEQUENCE = (
    "Recording captures nothing, global hotkeys never fire, and playback "
    "cannot type into other applications. The app's own window works "
    "normally, which is what makes this easy to mistake for a bug."
)

_WAYLAND_FIX = (
    "To use memory_asst, log in to an X11 session instead. GNOME removed "
    "its X11 session in Ubuntu 26.04, but the X server itself is still "
    "available: installing a desktop that still offers one (XFCE, MATE, "
    "Cinnamon, or KDE Plasma's X11 session) and picking it at the login "
    "screen is the usual route."
)


def wayland_message(context: str = "general") -> str:
    """The explanation to show the person.

    context "record" leads with the specific thing that just failed,
    since that is what they were doing; "general" leads with the
    session fact, for a startup warning where nothing has failed yet.
    """
    if context == "record":
        return (
            "Nothing could be recorded. " + _WAYLAND_SHORT + " " +
            _WAYLAND_CONSEQUENCE + " " + _WAYLAND_FIX
        )
    return _WAYLAND_SHORT + " " + _WAYLAND_CONSEQUENCE + " " + _WAYLAND_FIX


def startup_warning() -> Optional[str]:
    """A warning for launch time, or None when there is nothing to say.

    Deliberately a warning and not a refusal to start: editing existing
    tasks, reading the docs, managing queues and changing settings all
    work perfectly well in this session, and the person may be setting
    things up here to run elsewhere.
    """
    if not is_wayland():
        return None
    return wayland_message("general")
