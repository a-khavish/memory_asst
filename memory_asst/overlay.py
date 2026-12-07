"""
Secondary, always-on-top overlay windows -- the transparent countdown
shown during every countdown in the app, the freeze-then-select region
picker used when configuring a "Screenshot" special action for a
specific region instead of the full screen, and the freeze/select/zoom
Screen IR (image recognition) capture flow.

# Why this is a genuinely different kind of risk than the rest of this app

Everything else in memory_asst either drives the single main pywebview
window or talks to the OS directly (special_actions.py, screen_recorder.py).
This module creates *additional* live OS windows at runtime, on top of
whatever the user is doing -- there's no way to fully verify this
behaves correctly on Windows from this environment (no real Windows
display to test against), so every entry point here is written to fail
safe: if window creation, positioning, or the JS bridge doesn't work
for any reason, the caller gets a clean (None / False) result and the
rest of the app keeps working exactly as it did before this feature
existed -- an overlay that doesn't appear is a missed nicety; an
overlay that hangs the app, or that throws and takes a whole
recording/playback session down with it, is a real regression. Nothing
in here is allowed to raise past its own boundary.

# Two things confirmed directly from pywebview's own source before building this

- `webview.create_window()` called from a *non-main* thread after
  `webview.start()` has already been called creates the window
  immediately and synchronously (see `webview/__init__.py`'s own
  `create_window`, the `threading.current_thread().name != 'MainThread'`
  branch) -- this is pywebview's own documented multi-window support,
  not an undocumented hack. Every overlay here is always opened from a
  background thread (the countdown worker thread; the Edit Task API
  call thread; the Recording/hotkey thread for Screen IR), never the
  GUI thread, so this path is what's used.
- `on_top` is explicitly documented by pywebview itself as
  "required OS: Windows" -- on macOS/Linux the overlay windows created
  here simply won't stay above other windows. Given this app's primary
  target is Windows, that's an acceptable, honestly-documented
  degradation rather than a silent one.
- `url=` needs an actual `file://` URI (via `Path.as_uri()`), not a
  bare filesystem path string -- confirmed as a real, not just
  theoretical, bug directly while testing this module against a live
  display: pywebview only rewrites a bare local path into something a
  backend can actually load if its own embedded local-file HTTP server
  happens to be active, which it isn't in this app's own multi-window-
  from-a-background-thread usage. Without the explicit URI, the window
  opens successfully but silently stays on about:blank forever -- no
  error, no visible symptom beyond "nothing happens". Every url= below
  uses .as_uri() for exactly this reason.

# DPI scaling

The countdown overlay is sized/positioned in *logical* pixels via the
same physical-to-logical conversion webui_app.py's main window uses
(see _win_logical_pixel_scale there) -- skipping this would reproduce
the exact oversized/mispositioned-window bug that conversion was
originally built to fix, just for a second window this time.

The region selector and the Screen IR flow both deliberately do NOT
use explicit x/y/width/height geometry -- both use fullscreen=True
instead. This was not the original design (an earlier version DID
compute explicit geometry from pywebview's own webview.screens), but
that approach was traced -- by reading pywebview's actual Windows
backend source, not just guessing -- to a real, confirmed bug:

# Screen coverage: why fullscreen=True, not explicit geometry

This app calls ensure_dpi_awareness() (see platform_setup.py) very
early, deliberately setting PROCESS_PER_MONITOR_DPI_AWARE mode so
pynput's own coordinate reporting is consistent regardless of display
scaling. That single decision has a side effect nobody designing this
overlay module originally accounted for: pywebview's own internal
SetProcessDPIAware() call (a DIFFERENT, older, single-scale-factor
awareness mode it tries to set for itself) silently no-ops, since
Windows only allows a process's DPI awareness to be set once. From
that point on, pywebview's own webview.screens enumeration -- built on
WinForms.Screen.AllScreens.Bounds -- returns each screen's TRUE
PHYSICAL pixel dimensions, not the "logical" pixels its own code
assumes and labels them as (confirmed by reading
platforms/winforms.py's get_screens() and platforms/win32.py's
get_screen_scale(): under this exact DPI-awareness combination, that
scale calculation degenerates to a ratio of two numbers that are
already equal, i.e. it always computes 1.0, silently wrong). Passing
those already-physical values straight into create_window()'s own
width=/height=/x=/y= parameters is doubly wrong: create_window
internally multiplies them by ITS OWN separately -- and CORRECTLY --
computed per-window scale (via GetDpiForWindow, a modern, accurate
API, confirmed in the same source file's own Window._scale property)
before creating the window. The practical result, confirmed against
the exact numbers involved: the resulting window's real physical size
came out scaled by the true DPI factor on top of already being
physical-sized, i.e. too large by that same factor on any display
that isn't running at exactly 100% scaling -- which is most Windows
laptops. That's what a real user's screenshot showed: a strip of the
live, unfrozen desktop (including its own working taskbar) exposed
below the overlay, on a single-monitor machine.

fullscreen=True sidesteps all of this. Confirmed by reading
winforms.py's own toggle_fullscreen(): its final bounds come from a
DIRECT, unscaled `self.Bounds = Screen.FromControl(self).Bounds`
assignment -- no logical/physical conversion happens in that code path
at all, so it's correct regardless of DPI scaling, regardless of which
DPI-awareness mode ended up active, and regardless of any of the
above. The tradeoff: WinForms.Screen.FromControl only ever returns
ONE monitor (whichever the window is currently positioned on), so this
covers exactly one monitor -- not a virtual-desktop span across
several. On a single-monitor machine (confirmed to be this app's most
common case) that's not a limitation at all. True multi-monitor
spanning would need a different design (one fullscreen window per
monitor, each independently freezing and reporting into shared state)
that hasn't been built yet -- accepted as a known, honestly-documented
gap rather than attempted with unverified geometry math a second time.

The region selector (still a fullscreen freeze -- see
select_screen_region above) derives every reported coordinate from
the frozen image's own actual pixel dimensions versus its actual
rendered size on screen (see overlay_screenshot_region_select.html's
own fitRect/clientToImage), rather than relying on
window.devicePixelRatio at all -- confirmed live to be correct
regardless of DPI scaling. Screen IR's own window (see
open_screen_ir_window/webui/screen_ir_window.html) uses the same
underlying idea (screen coordinates always derived from an image's own
real pixel size, never devicePixelRatio) through an analogous
computeTransform() -- not identical, since that window also has to
account for zoom/pan and a switch between the full screenshot and a
cropped region, neither of which the region selector needs.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from . import hotkeys as _hotkeys
from . import ocr as _ocr
from . import ui_settings as _ui_settings
from .events import ImageRecognitionAction, ScrollDirectionConfig

_ASSETS_DIR = Path(__file__).parent / "webui"

# A dedicated sentinel for _call_with_timeout's own "this call didn't
# complete" default, used specifically at call sites that need to
# distinguish "the JS call genuinely failed/timed out" from "the JS
# call succeeded and its return value happened to be None" -- plain
# `None` can't do that (JS's implicit `undefined` return, e.g. from a
# function with no explicit `return` statement, converts to Python
# None too), which was confirmed as a real bug directly while testing
# this module against a live display: run_screen_ir_capture and
# select_screen_region's own init calls were treating their target
# page's legitimate successful-but-undefined-returning init function
# as a failure, bailing out immediately every time even though the
# window had opened and loaded correctly. Both of those init functions
# were fixed to explicitly `return true;` (see their own .html files)
# as the primary fix, but call sites that specifically need this
# distinction also pass this sentinel as `default` rather than `None`,
# so the ambiguity can't quietly reappear even if some future init
# function forgets to return a value.
_CALL_DID_NOT_COMPLETE = object()

# Which section a countdown belongs to, purely for how the mini window
# labels/colors itself (see CountdownOverlay.update below) -- matching
# the exact colors webui/style.css's sidebar already uses for each
# section's active state, so "this countdown is for Record" reads the
# same blue whether you're looking at the sidebar or the mini window.
_SECTION_STYLES = {
    "record": ("Record section", "#2fb8ff", "#6fd6ff"),
    "play":   ("Play section", "#34e39a", "#6dffc4"),
    "queue":  ("Queue section", "#ffb454", "#ffd18f"),
    # Matches screen_ir_window.html's own --success color, the same
    # green its own "Screen IR · Step N of 9" phase label already
    # renders in -- ties this countdown visually back to the window
    # it belongs to, the same way "record"/"play"/"queue" above each
    # match their own section's sidebar color. Two entries, same
    # colors, different label -- "test now"'s own countdown/result
    # windows pick between them based on the ACTUAL mode of the step
    # being tested (see TestResultOverlay.show's own mode parameter
    # and _test_match_now_worker's own use of it), so an image-mode
    # step's popup says "IR Test" and a text-mode step's says
    # "OCR Test", rather than always showing the same label regardless
    # of which one a person is actually looking at.
    "screen_ir": ("IR Test", "#34e39a", "#6dffc4"),
    "ocr_test": ("OCR Test", "#34e39a", "#6dffc4"),
}
_DEFAULT_SECTION_STYLE = ("memory_asst", "#2fb8ff", "#6fd6ff")


def _win_logical_pixel_scale() -> float:
    """Duplicated (deliberately, not imported) from webui_app.py's
    identical helper -- importing from webui_app here would create a
    circular import (webui_app imports this module to trigger the
    countdown overlay), and this is a small, self-contained,
    Windows-only calculation, not worth restructuring either module
    over."""
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes
        return ctypes.windll.user32.GetDpiForSystem() / 96.0
    except Exception:
        return 1.0


def _physical_screen_size() -> Optional[tuple]:
    """(width, height) of the primary display in physical pixels, or
    None if it couldn't be determined -- same tkinter-based approach as
    webui_app.py's _get_screen_size (see that function's docstring for
    why tkinter over webview.screens), duplicated for the same
    no-circular-import reason as _win_logical_pixel_scale above."""
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        w = root.winfo_screenwidth()
        h = root.winfo_screenheight()
        root.destroy()
        return w, h
    except Exception:
        return None


def _call_with_timeout(fn, timeout: float, default=None):
    """Runs fn() in a background daemon thread and waits up to `timeout`
    seconds for it to finish, returning its result (or `default` if it
    didn't finish in time -- the thread itself is left running in the
    background, not killed; Python has no safe way to force-kill a
    thread, and it's daemon=True so it can never block process exit).

    This exists because of something directly observed while testing
    this module: pywebview's `evaluate_js`/`destroy` calls on a window
    whose JS bridge isn't responding (e.g. the window never got a real
    backend behind it) don't raise or return promptly -- they block for
    pywebview's own internal ~20 second per-call timeout. A `try/except`
    alone does nothing about that; the call still blocks *inside* the
    try for the full 20 seconds before anything is caught. A slow/stuck
    overlay update should never be able to stall whatever's driving it
    (a countdown that's supposed to tick once a second, or Stop/Cancel
    trying to clean up) -- dropping that one call and moving on is far
    better than freezing for up to 20 seconds per call, repeated for
    every single update."""
    result = {"value": default}

    def _run():
        try:
            result["value"] = fn()
        except Exception:
            pass

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout=timeout)
    return result["value"]


def _wait_for_real_navigation(window, expected_url_prefix: str,
                               max_wait: float = 15.0) -> bool:
    """Polls window.get_current_url() until it reports the real page
    (not "about:blank" or empty) before ever attempting evaluate_js on
    it -- confirmed as a real, plausible risk by reading pywebview's
    own Windows EdgeChrome backend source, not just theorized: on
    Windows, the WebView2 control's own initialization
    (EnsureCoreWebView2Async) is genuinely asynchronous and is NOT
    guaranteed to be finished just because create_window() has already
    returned a Window object -- calling evaluate_js's own
    ExecuteScriptAsync on a WebView2 control that hasn't finished that
    initialization can hang rather than fail fast, unlike a plain
    property getter like get_current_url(), which is what this
    function deliberately uses instead to probe readiness.

    Each individual poll goes through _call_with_timeout with a short
    per-attempt budget, so even if get_current_url() itself hangs on a
    not-yet-ready control, this whole function still can't block
    longer than roughly max_wait, bounding the worst case rather than
    risking the same indefinite hang one level up.

    Returns True once real navigation is confirmed, False if max_wait
    is exceeded without ever seeing it -- callers should treat False
    as a failure (destroy the window, return None) rather than
    proceeding to evaluate_js against a control that may never
    actually become responsive."""
    deadline = time.monotonic() + max_wait
    while time.monotonic() < deadline:
        url = _call_with_timeout(lambda: window.get_current_url(), timeout=1.0, default=None)
        if url and expected_url_prefix in url:
            return True
        time.sleep(0.2)
    return False


# How long to wait, after hiding the "test now" pre-test countdown
# window, before actually capturing the screen -- see
# ScreenIrApi._test_match_now_worker's own comment at its one call
# site for the full "why" (in short: window.destroy() returning is
# not a guarantee the OS has actually finished removing it from the
# screen yet). 5 seconds -- generous on purpose; this only costs time
# once per "Test now" click, and erring toward "too cautious" here is
# far cheaper than a silently corrupted capture that then reads as a
# confusing, hard-to-diagnose accuracy problem instead of a timing one.
_POST_COUNTDOWN_SETTLE_SECONDS = 5.0


class CountdownOverlay:
    """A small "mini window" showing dynamically updating countdown
    text -- used alongside (not instead of) whatever countdown text the
    main window's own UI already shows, since the whole point is being
    visible even when the main window isn't in focus (e.g. right after
    pressing the global hotkey to start Recording -- the user is
    looking at whatever they're about to record, not this app's
    window).

    Deliberately a real, framed OS window rather than a borderless
    transparent overlay glued to the desktop: it has its own visible
    title bar (so it can be minimized like any other window, out of
    the way, whenever it's not needed) but is permanently pinned
    non-resizable and non-maximizable -- `resizable=False` below is
    what disables both the maximize control and drag-to-resize on
    every backend pywebview supports, so this stays a small, fixed-size
    "mini window" no matter what the user does to it, while still
    remaining a completely ordinary window otherwise (movable,
    minimizable, closable). `on_top=True` keeps it above whatever
    application the countdown is actually about, exactly like before.

    The window's own content shows *only* two things, nothing else:
    which section the countdown belongs to (e.g. "RECORD SECTION"),
    colored to match that section's sidebar identity (see
    _SECTION_STYLES above), and the countdown line itself (e.g. "Delay
    before recording: 5 seconds") -- see update() below for how the
    section is passed in on every call.

    position: "center" (horizontally + vertically centered -- used for
    the "Delay before/after recording: N seconds" countdowns) or
    "top-center" (horizontally centered, near the top of the screen --
    used for the "Time remaining for task to end" display, so it
    doesn't sit on top of whatever's being automated in the middle of
    the screen for the whole task's duration).

    Usage:
        overlay = CountdownOverlay(position="top-center")
        overlay.show()          # safe no-op if window creation fails
        overlay.update("Time remaining before task ends:", "00:25:30", section="play")
        ...
        overlay.hide()
    """

    # Generously sized so the longest line this ever shows (e.g. "Time
    # remaining for task to end: 00:25:30") always fits on a single,
    # unwrapped line with real margin to spare -- deliberately erring
    # toward "bigger than strictly needed" rather than "just barely
    # fits". The countdown line and the section label above it are
    # still never allowed to wrap (see overlay_countdown.html's own
    # `white-space: nowrap` on those two specifically), so getting
    # THEIR sizing right still matters here; the static line and the
    # window as a whole now have their own fallbacks for "somehow
    # still didn't fit" instead (wrapping, and a scrollbar,
    # respectively -- see that file's own comments), but relying on
    # those as the FIRST line of defense rather than sizing this
    # generously in the first place would mean an ordinary Record/
    # Play/Queue countdown -- which has no long, unpredictable text
    # the way Test Now's own scroll-search label does -- would start
    # needing to scroll for no real reason.
    # width/height passed to webview.create_window() set the *whole*
    # window (title bar included, now that this is a framed window --
    # see frameless=False below), not just the content/client area,
    # and that title-bar height isn't something this module can query
    # cross-platform -- another reason to size generously rather than
    # tightly.
    # _WIDTH was 620 -- confirmed via a real screenshot to silently
    # clip the scroll-search variant of the static line ("Test now --
    # switch to your target app (this WILL scroll it for real):"),
    # since that line's own CSS is `white-space: nowrap` there and
    # this window's `overflow: hidden` cuts off whatever doesn't fit
    # rather than showing it. overlay_countdown.html's own static line
    # now wraps onto a second line rather than ever being silently
    # clipped (see that file's own top-of-file comment), so _WIDTH no
    # longer has to fit every possible static-line variant on one
    # line -- but it's still widened to 700 so the common, short
    # variants keep fitting on one line with real margin to spare, and
    # even the long scroll-search variant only wraps onto a short
    # second line rather than a cramped multi-line paragraph.
    # _HEIGHT was 260, then 300 -- raised again to 340 after a real
    # screenshot (a real Windows machine, scroll-search countdown)
    # showed the 4th line (the cancel-hotkey hint) completely absent
    # -- not merely cramped -- even though this exact content measures
    # a comfortable, real margin to spare under this module's own
    # Xvfb-based testing at 300. The same "actual rendered size can
    # come out smaller than expected on a real, DPI-scaled Windows
    # display" story as TestResultOverlay's own _HEIGHT history (see
    # that class's own docstring) -- this is the "size it generously"
    # half of the fix; overlay_countdown.html's own new overflow-y:
    # auto is the "and never silently lose content even if that still
    # isn't enough" half.
    _WIDTH = 700   # logical px -- physical size after DPI scaling below
    _HEIGHT = 340
    _TOP_MARGIN = 48  # logical px from the top of the screen, for position="top-center"

    def __init__(self, position: str = "center"):
        self._window = None
        self._position = position

    def show(self, closed_early: Optional[threading.Event] = None) -> bool:
        """closed_early: optional threading.Event, set if the person
        manually closes this window's own native close (X) button
        while it's showing -- entirely opt-in (None, the default,
        keeps this method's own signature and behavior identical to
        every existing call site: record/play/queue's own countdowns
        never pass this, and never had a way to detect an early
        manual close before this parameter existed). "test now"'s own
        pre-test countdown (see webui_app.py's own
        _test_match_now_worker) is what actually uses this -- an early
        close there means "I'm ready now, don't make me wait out the
        rest of the countdown," not "cancel the test outright"."""
        if self._window is not None:
            return True

        def _create():
            import webview
            scale = _win_logical_pixel_scale()
            w = max(1, round(self._WIDTH / scale)) if scale != 1.0 else self._WIDTH
            h = max(1, round(self._HEIGHT / scale)) if scale != 1.0 else self._HEIGHT

            screen = _physical_screen_size()
            x = y = None
            if screen is not None:
                screen_w, screen_h = screen
                phys_w, phys_h = w * scale, h * scale
                x = round(max(0, (screen_w - phys_w) / 2) / scale)
                if self._position == "top-center":
                    y = self._TOP_MARGIN
                else:
                    y = round(max(0, (screen_h - phys_h) / 2) / scale)

            window = webview.create_window(
                "memory_asst",
                url=(_ASSETS_DIR / "overlay_countdown.html").as_uri(),
                width=w, height=h, x=x, y=y,
                # frameless=False (the default) is what gives this
                # window a real title bar with a working minimize
                # button -- a fully frameless window has nothing for
                # the user to click to get it out of the way.
                frameless=False, on_top=True, transparent=False,
                easy_drag=True, focus=False,
                # resizable=False both blocks drag-to-resize and
                # disables the maximize control -- see the class
                # docstring above.
                resizable=False,
                shadow=True,
            )
            if closed_early is not None:
                window.events.closed += lambda: closed_early.set()
            return window

        # 3s, not the sub-second budget update()/hide() get below: this
        # is the one call whose result (the window itself) everything
        # else here actually needs, so it's worth a slightly longer
        # wait -- window creation itself was directly measured as fast
        # (well under 100ms) whenever it worked at all in this
        # environment, so 3s is generous headroom, not an expected wait.
        self._window = _call_with_timeout(_create, timeout=3.0, default=None)
        return self._window is not None

    def update(self, static_text: str, dynamic_text: str, section: str = "record",
               cancel_hint: Optional[str] = None):
        """Renders on two separate, always-unwrapped lines rather than
        one combined sentence:

        static_text: the unchanging part, e.g. "Delay before recording:"
        or "Time remaining before task ends:" -- always ends with a
        colon by convention (see every call site).

        dynamic_text: the part that actually ticks/changes on every
        call, e.g. "5 second(s)" or "00:25:30" -- shown on its own line
        directly below static_text, so the number changing doesn't
        reflow or resize anything else in the window.

        section: one of _SECTION_STYLES' keys ("record"/"play"/
        "queue") -- selects both the section label shown above both
        lines (e.g. "Record section") and the color everything is
        rendered in, matching that section's own sidebar color exactly
        (see _SECTION_STYLES). Falls back to a plain default rather
        than raising if an unrecognized key is ever passed.

        cancel_hint: OPTIONAL 4th line, e.g. "Press Ctrl+Alt+Shift+T at
        any time to stop this test." -- used ONLY by Test Now's own
        pre-test countdown (see _test_match_now_worker), never by
        Record/Play/Queue's own countdowns, which have no hotkey-cancel
        concept and must keep rendering exactly as before. Default
        None means "no hint line" -- always sent through as an
        explicit empty string on the JS side (never omitted), since
        this is a hand-built evaluate_js call string, not a real JS
        function call with real default-parameter semantics."""
        if self._window is None:
            return
        window = self._window
        label, accent, accent_bright = _SECTION_STYLES.get(section, _DEFAULT_SECTION_STYLE)
        _call_with_timeout(
            lambda: window.evaluate_js(
                f"setCountdownText({label!r}, {static_text!r}, {dynamic_text!r}, "
                f"{accent!r}, {accent_bright!r}, {(cancel_hint or '')!r})"),
            timeout=0.3, default=None)

    def hide(self):
        if self._window is None:
            return
        window = self._window
        self._window = None
        _call_with_timeout(lambda: window.destroy(), timeout=0.5, default=None)


class _TestResultApi:
    """js_api object for the "test now" result mini window below --
    the ONE call its own Confirm button (and its own auto-close timer,
    once it reaches zero) ever makes -- see overlay_test_result.html's
    own confirmResult."""

    def __init__(self):
        self.closed = threading.Event()

    def confirm(self):
        self.closed.set()
        return {"ok": True}


class TestResultOverlay:
    """A small "mini window" showing the "test now" feature's own
    found/not-found result, once a test finishes -- see
    _ScreenIRApi.test_match_now and screen_ir_window.html's own
    testMatchNow for the countdown-then-test-then-this flow this is
    the tail end of.

    Deliberately a SEPARATE window/class from CountdownOverlay above,
    not a reuse of it with extra flags bolted on: this one needs a
    real, clickable Confirm button and its own genuine auto-close
    countdown, neither of which CountdownOverlay's own page
    (overlay_countdown.html) was ever built to support -- see that
    file's own docstring, "Shows exactly three lines and nothing
    else." Same "real, framed, on-top, non-resizable mini window"
    shape otherwise (see CountdownOverlay's own docstring for the
    fuller reasoning on all of that, identical here).

    Usage:
        TestResultOverlay().show("Match found -- score 91.2%.", True)
    show() blocks the calling thread until the person actually
    dismisses it (Confirm, the window's own native close button, or
    its own auto-close timer elapsing) -- deliberately synchronous,
    unlike CountdownOverlay's own show/update/hide trio (meant to be
    driven tick-by-tick from an already-running background thread):
    the caller here (test_match_now's own countdown-then-test worker)
    has nothing else left to do once the result is ready but wait for
    the person to actually see and acknowledge it."""

    _WIDTH = 680
    # Was 280, then 340, then 460 -- all three confirmed too short via
    # real screenshots from a real Windows machine, each time showing
    # the Confirm button sitting cramped against the bottom edge
    # despite this module's own Xvfb-based verification (no real DPI
    # scaling to exercise there -- _win_logical_pixel_scale() always
    # returns 1.0 off Windows) measuring comfortable room at whatever
    # size was current at the time. The THIRD occurrence (this one) had
    # a concrete, confirmed root cause rather than an unexplained
    # Windows-DPI mystery: the "also replay this step's own actions"
    # Test Now feature (see overlay.py's own _test_match_now_worker)
    # started appending an "Also replayed: ..." sentence onto the same
    # result message shown here, and a several-line result pushed
    # everything below it down. overlay_test_result.html's own
    # #result-message now caps its OWN height and scrolls internally
    # rather than ever pushing the Confirm button further down no
    # matter how long a future message gets -- see that file's own
    # comment -- so this _HEIGHT no longer needs to keep chasing
    # whatever the longest message anyone happened to test with was.
    # Bumped once more anyway (460 -> 540), purely for comfortable
    # breathing room around that now-fixed-height message area, not as
    # another guess at absorbing unbounded text growth.
    _HEIGHT = 540

    def show(self, message: str, ok: bool, auto_close_seconds: int = 8, mode: str = "image",
              cancelled: bool = False) -> None:
        # cancelled=True gives a genuine THIRD visual state -- neutral,
        # not styled as either success or failure -- for a test that
        # was deliberately stopped via the cancel_test_now hotkey (see
        # _test_match_now_worker's own "cancelled" branch), rather than
        # forcing that case to fight for attention inside the ordinary
        # ok?success:danger styling below. ok is still passed through
        # as False for a cancelled run (nothing was actually found),
        # but overlay_test_result.html's own setResultText checks
        # `cancelled` FIRST and lets it win regardless of ok's value.
        api = _TestResultApi()

        def _create():
            import webview
            scale = _win_logical_pixel_scale()
            w = max(1, round(self._WIDTH / scale)) if scale != 1.0 else self._WIDTH
            h = max(1, round(self._HEIGHT / scale)) if scale != 1.0 else self._HEIGHT
            screen = _physical_screen_size()
            x = y = None
            if screen is not None:
                screen_w, screen_h = screen
                phys_w, phys_h = w * scale, h * scale
                x = round(max(0, (screen_w - phys_w) / 2) / scale)
                y = round(max(0, (screen_h - phys_h) / 2) / scale)
            window = webview.create_window(
                "memory_asst",
                url=(_ASSETS_DIR / "overlay_test_result.html").as_uri(),
                width=w, height=h, x=x, y=y, js_api=api,
                frameless=False, on_top=True, transparent=False,
                easy_drag=True,
                # focus=True (unlike CountdownOverlay's own focus=False)
                # -- this window has a real button on it the person is
                # meant to actually click, so it should come up
                # focused/frontmost, not just visible.
                focus=True,
                resizable=False, shadow=True,
            )
            # The person clicking this window's own native close (X)
            # button is just as much a genuine dismissal as clicking
            # Confirm -- both need to unblock the wait() below the
            # same way, not leave this method hanging until
            # auto_close_seconds finally elapses on its own.
            window.events.closed += lambda: api.closed.set()
            return window

        window = _call_with_timeout(_create, timeout=3.0, default=None)
        if window is None:
            return  # couldn't show it -- not fatal, just means the person won't see this particular popup

        label, accent, accent_bright = _SECTION_STYLES.get(
            "ocr_test" if mode == "ocr" else "screen_ir", _DEFAULT_SECTION_STYLE)
        # ok/auto_close_seconds go through json.dumps, not !r -- a
        # Python bool's own repr() is "True"/"False" (invalid JS;
        # confirmed as a real, live bug this exact pattern caused
        # elsewhere -- see applyTestNowResult's own call above this
        # class), and json.dumps handles the int fine too, so using it
        # for both is one consistent rule rather than "strings use !r,
        # everything else needs checking case by case."
        _call_with_timeout(
            lambda: window.evaluate_js(
                f"setResultText({label!r}, {message!r}, {json.dumps(ok)}, "
                f"{accent!r}, {accent_bright!r}, {json.dumps(auto_close_seconds)}, "
                f"{json.dumps(cancelled)})"),
            timeout=0.5, default=None)

        # +2s past the JS side's own auto-close timer -- that JS timer
        # calls pywebview.api.confirm() itself once it reaches zero
        # (see overlay_test_result.html), so this wait() should
        # normally wake up right around auto_close_seconds, not the
        # full buffered timeout; the extra 2s is only a backstop for
        # the (rare, but real -- a slow/loaded machine) case where
        # that JS-to-Python round trip itself takes a moment.
        api.closed.wait(timeout=auto_close_seconds + 2.0)
        _call_with_timeout(lambda: window.destroy(), timeout=0.5, default=None)


class _RegionSelectApi:
    """js_api object for the Screenshot special action's region-select
    overlay window (see overlay_screenshot_region_select.html) --
    receives the two calls that page's JS can make (Enter to confirm,
    Escape to cancel) and hands the result back to whoever's waiting
    in select_screen_region() below. x/y/width/height arrive already
    in absolute physical virtual-desktop pixels (the page computes
    that itself from the frozen screenshot's own real dimensions --
    see that file's fitRect/clientToImage), so no further coordinate
    conversion happens here, unlike the old transparent-overlay
    version of this class this replaced, which needed to convert CSS
    pixels back via window.devicePixelRatio."""

    def __init__(self):
        self.result: Optional[dict] = None
        self.done = threading.Event()

    def confirm_region(self, x, y, width, height):
        self.result = {"x": x, "y": y, "width": width, "height": height}
        self.done.set()
        return {"ok": True}

    def cancel_region(self):
        self.result = None
        self.done.set()
        return {"ok": True}


def _windows_virtual_screen_offset() -> "tuple[int, int]":
    """(x, y) top-left of the full virtual desktop (the union of every
    monitor) relative to the PRIMARY monitor's own top-left corner --
    negative when a secondary monitor sits left of or above the
    primary one. Windows-only (SM_XVIRTUALSCREEN=76/SM_YVIRTUALSCREEN=77
    via GetSystemMetrics, the same ctypes.windll.user32 access pattern
    _win_logical_pixel_scale above already uses); (0, 0) everywhere
    else, where the capture tools used in _capture_full_virtual_desktop
    below already return an image whose (0, 0) IS the virtual desktop's
    own top-left (X11's root window and macOS's combined-display
    capture both work this way natively, unlike Windows' per-monitor
    coordinate model)."""
    if sys.platform != "win32":
        return (0, 0)
    try:
        import ctypes
        user32 = ctypes.windll.user32
        return (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77))
    except Exception:
        return (0, 0)


def _capture_full_virtual_desktop(tmp_path) -> Optional["tuple[int, int]"]:
    """Saves a PNG of the ENTIRE virtual desktop (every monitor, one
    combined image) to tmp_path. Returns (offset_x, offset_y) -- where
    the saved image's own pixel (0, 0) sits in absolute virtual-desktop
    coordinates, see _windows_virtual_screen_offset's own docstring for
    why that's not always (0, 0) -- or None if capture failed.

    Deliberately writes straight to a file rather than returning a PIL
    Image in memory: this same file becomes the frozen screenshot's
    background image for the Screen IR overlay window (loaded via a
    file:// URL -- see open_screen_ir_window), and the file-based
    approach is exactly what special_actions.py's own Screenshot action
    already established per-platform (see that module's _screenshot),
    reused here rather than re-solving "how do I even get a full-screen
    image on Linux/macOS" a second time in this file.

    See _capture_full_virtual_desktop_in_memory below for a variant
    that skips the disk round-trip entirely on Windows -- what
    player.py's own live template-matching poll loop actually uses,
    since going through a file here has no purpose for that caller at
    all (nothing needs a file:// URL for it), and confirmed as a real,
    not just theoretical, cost: it was adding a full disk write PLUS a
    full disk re-read, on EVERY SINGLE poll of a Screen IR step's own
    live search loop -- for a task with more than one such step, or a
    poll that doesn't find a confident match on its first try, that
    compounds into genuinely noticeable playback delay."""
    if sys.platform == "win32":
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(all_screens=True)
            img.save(tmp_path)
            return _windows_virtual_screen_offset()
        except Exception:
            return None
    # Linux/macOS both go through _capture_full_virtual_desktop_posix
    # instead (see its own docstring) -- kept as a separate function,
    # not another branch here, purely so the small _run_cmd/
    # _first_success helpers below can sit between the two without
    # breaking up this function's own flow.
    return None


def _capture_full_virtual_desktop_in_memory():
    """(PIL.Image, offset_x, offset_y) for the full virtual desktop
    right now, or None on failure -- see _capture_full_virtual_desktop
    above for why this exists as a separate function rather than that
    one just always returning the image too: on Windows this skips the
    disk entirely (ImageGrab.grab already hands back a real in-memory
    Image; the file version above only writes one out because ITS OWN
    callers need a file:// URL, not because capture itself requires
    it). Linux/macOS have no in-memory capture path available at all
    (every tool _capture_full_virtual_desktop_posix shells out to only
    knows how to write a file) -- falls back to that file-based path
    and reads it back exactly once there, still cheaper than a
    caller doing its own separate write-then-reread on top of it."""
    if sys.platform == "win32":
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(all_screens=True)
            offset = _windows_virtual_screen_offset()
            if offset is None:
                return None
            return img, offset[0], offset[1]
        except Exception:
            return None

    import tempfile
    try:
        from PIL import Image
    except Exception:
        return None
    tmp_dir = Path(tempfile.mkdtemp(prefix="memory_asst_capture_"))
    tmp_png = tmp_dir / "capture.png"
    try:
        offset = _capture_full_virtual_desktop_posix(tmp_png)
        if offset is None or not tmp_png.is_file():
            return None
        with Image.open(tmp_png) as _img:
            _img.load()
            img = _img.copy()
        return img, offset[0], offset[1]
    except Exception:
        return None
    finally:
        try:
            tmp_png.unlink(missing_ok=True)
            tmp_dir.rmdir()
        except Exception:
            pass


# Deliberately NOT imported from special_actions.py (that module has
# its own, unrelated top-level side effects/catalog-building work best
# kept out of a code path that might run before this app's main window
# even exists) -- instead this duplicates its small _run_cmd/
# _first_success shape locally, the same "small and self-contained
# enough not to be worth a shared-module refactor" call
# _win_logical_pixel_scale/_physical_screen_size above already made
# for their own Windows-only duplication.
def _run_cmd(args) -> bool:
    try:
        import subprocess
        result = subprocess.run(args, capture_output=True, timeout=10)
        return result.returncode == 0
    except Exception:
        return False


def _first_success(attempts) -> bool:
    for attempt in attempts:
        if attempt():
            return True
    return False


def _capture_linux_with_pillow(tmp_path) -> bool:
    """Grab the X11 root window through Pillow directly, with no
    external screenshot tool involved at all.

    Tried FIRST on Linux, ahead of every command-line tool below, and
    that ordering is the fix for a real reported failure rather than a
    micro-optimisation. The shell-out list assumed one of
    gnome-screenshot / spectacle / scrot / import would be present,
    which holds on a stock GNOME or KDE install and does NOT hold on
    Xfce: Xubuntu ships none of them (its own tool is
    xfce4-screenshooter, added below). Every candidate failed, this
    returned None, and Screen IR silently did nothing -- the hotkey
    fired, the recording paused, and no selection window ever
    appeared, with no error anywhere.

    Pillow is already a hard dependency of this project, and its X11
    grab has been available since Pillow 9.2. It needs XCB support
    compiled in, which the official manylinux wheels have, so this
    path works on an ordinary pip install with nothing else installed.
    features.check is consulted first because a Pillow built without
    XCB raises on grab() rather than returning anything useful.

    Deliberately not used on Windows or macOS: both already have
    working, better-tested paths above and in this function's own
    caller (ImageGrab with all_screens=True, and screencapture).

    Returns True only if a real file was written, so a partial or
    silently-empty grab falls through to the tools below rather than
    being mistaken for success.
    """
    try:
        from PIL import ImageGrab, features
    except Exception:
        return False
    try:
        if not features.check("xcb"):
            return False
        img = ImageGrab.grab()
        if img.size[0] < 1 or img.size[1] < 1:
            return False
        img.save(str(tmp_path))
    except Exception:
        return False
    try:
        return Path(tmp_path).is_file() and Path(tmp_path).stat().st_size > 0
    except OSError:
        return False


# Every command-line screenshot tool this knows how to drive, in the
# order they are tried, as (executable, argv-builder). Kept as data
# rather than inline lambdas so linux_capture_diagnosis below can
# report on exactly the same list the capture itself uses, and the two
# cannot drift into disagreeing about what was attempted.
_LINUX_SCREENSHOT_TOOLS = [
    ("gnome-screenshot", lambda p: ["gnome-screenshot", "-f", p]),
    # Xfce's own tool. Its absence from this list is what made Screen
    # IR silently do nothing on Xubuntu.
    ("xfce4-screenshooter", lambda p: ["xfce4-screenshooter", "-f", "-s", p]),
    ("spectacle", lambda p: ["spectacle", "-b", "-n", "-o", p]),
    ("scrot", lambda p: ["scrot", "-o", p]),
    ("maim", lambda p: ["maim", p]),
    # ImageMagick. `import` is a deliberately generic name, so this is
    # last: on a machine without ImageMagick something else entirely
    # could own it.
    ("import", lambda p: ["import", "-window", "root", p]),
]


# Why the last screen capture failed, or None if the last attempt
# succeeded (or none has been made). Exists so a failure can be shown
# to the person rather than disappearing: open_screen_ir_window returns
# None both when the capture failed and when the person simply pressed
# Esc, and those two must not produce the same silence. Set at the one
# failure site, cleared at the start of each attempt.
_last_capture_error: Optional[str] = None


def last_capture_error() -> Optional[str]:
    """The reason the most recent capture attempt failed, or None."""
    return _last_capture_error


def linux_capture_diagnosis() -> str:
    """A human-readable explanation of why a Linux screen capture could
    not be taken, for showing to the person instead of failing
    silently. Safe to call at any time."""
    try:
        from PIL import features
        xcb = features.check("xcb")
    except Exception:
        xcb = False
    found = [name for name, _ in _LINUX_SCREENSHOT_TOOLS if shutil.which(name)]
    if xcb:
        return ("Pillow reports XCB support, so the screen grab should have "
                "worked -- this may be a display or permissions problem rather "
                "than a missing tool.")
    if found:
        return ("Pillow was built without XCB support, and the screenshot "
                f"tool(s) found ({', '.join(found)}) did not produce an image.")
    return ("Couldn't capture the screen. Pillow was built without XCB "
            "support and no screenshot tool was found. Install any one of "
            "these and try again: " +
            ", ".join(name for name, _ in _LINUX_SCREENSHOT_TOOLS[:5]) +
            " (on Xfce: sudo apt install xfce4-screenshooter).")


def _capture_full_virtual_desktop_posix(tmp_path) -> Optional["tuple[int, int]"]:
    """The actual Linux/macOS implementation -- see
    _capture_full_virtual_desktop's own docstring. Split into its own
    function (rather than inlined in the sys.platform branch above)
    purely so _run_cmd/_first_success can sit between the two without
    breaking up _capture_full_virtual_desktop's own flow."""
    tmp_path = str(tmp_path)
    if sys.platform == "darwin":
        ok = _run_cmd(["screencapture", "-x", tmp_path])
        return (0, 0) if ok else None
    if sys.platform.startswith("linux"):
        # Pillow first -- see _capture_linux_with_pillow for why the
        # tool-based list alone was not enough.
        candidates = [lambda: _capture_linux_with_pillow(tmp_path)]
        candidates += [
            (lambda argv: (lambda: _run_cmd(argv(tmp_path))))(builder)
            for _name, builder in _LINUX_SCREENSHOT_TOOLS
        ]
        ok = _first_success(candidates)
        return (0, 0) if ok else None
    return None


def _encode_image_data_uri(img, max_dim: int = 350) -> Optional[str]:
    """A PIL Image -> a "data:image/png;base64,..." URI an <img> tag
    can use directly as its own src, no separate file/URL needed --
    used by _ScreenIRApi.test_match_now's own side-by-side comparison
    (see that method's own docstring) to hand two small crops straight
    to screen_ir_window.html's own inline result panel.

    Downscales first if either dimension exceeds max_dim (preserving
    aspect ratio) -- keeps the encoded payload small and the two
    comparison images a predictable, comparable display size
    regardless of how large the person's own selected region happens
    to be; this is for "does this look like the same element", not
    pixel-perfect inspection, so some downscaling loses nothing that
    actually matters for that purpose. Returns None (never raises) on
    any failure -- a missing comparison image should degrade the
    feature, not break "test now" outright."""
    try:
        w, h = img.size
        if w < 1 or h < 1:
            return None
        if w > max_dim or h > max_dim:
            scale = min(max_dim / w, max_dim / h)
            img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))))
        import io
        import base64
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None


def _build_match_diagnosis(score: float, scale_factor: Optional[float]) -> str:
    """A short, human-readable explanation of a "test now" match
    result -- see _ScreenIRApi.test_match_now's own docstring for the
    feature this supports. Combines two genuinely different, both
    knowable-from-the-match-itself things, not just a restatement of
    the score as a sentence:

    1. How closely the match actually scored, categorized into plain
       language rather than left as a bare percentage for the person
       to interpret unaided.
    2. (image mode only, and only when the match itself is at least
       moderately plausible -- see the score gate below) whether the
       best match came from a DIFFERENT SCALE than the original
       template. This is a genuine, concrete clue a bare score can't
       give: cv2.matchTemplate's own multi-scale search (see
       player.py's own _match_template_multiscale) tries several
       scale factors and keeps whichever scored best, so if that best
       scorer wasn't the unscaled 1.0x original, the live element is
       measurably a different size than what was recorded -- a
       display zoom/scaling change, or the element itself resizing,
       are concrete, actionable explanations a person can actually go
       check, not vague noise.

    scale_factor is None for OCR mode (no template/scale concept
    there at all) or when nothing was found to measure a scale from --
    the scale-drift sentence is simply omitted in that case, not
    replaced with a placeholder.

    The score gate on the scale-drift sentence (>= 0.5) exists because
    citing a specific scale factor for an essentially coincidental,
    barely-above-noise match would overstate how meaningful that
    number actually is -- there's no real correspondence to describe
    the scale OF at that point."""
    if score >= 0.95:
        parts = ["This is a very close match -- essentially identical to what you selected."]
    elif score >= 0.75:
        parts = ["This is a fairly close match, with a small visual difference somewhere."]
    elif score >= 0.5:
        parts = ["This is a moderate match -- similar in outline, but with a real visual difference."]
    else:
        parts = [
            "This doesn't closely resemble your selection -- likely nothing similar is currently "
            "on screen. What's shown is simply wherever the search scored highest, not necessarily "
            "a meaningful match."
        ]

    if score >= 0.5 and scale_factor is not None and abs(scale_factor - 1.0) >= 0.03:
        pct = abs(1.0 - scale_factor) * 100
        direction = "smaller" if scale_factor < 1.0 else "larger"
        parts.append(
            f"It was also found at about {pct:.0f}% {direction} than your original selection -- "
            "the element may have resized, or your display's own zoom/scaling may have changed "
            "since this was recorded."
        )
    return " ".join(parts)


def _describe_action_for_message(action) -> str:
    """A short, human-readable summary of one already-replayed
    ImageRecognitionAction, for the "Also replayed: ..." trailer
    test_match_now/test_scroll_search_now's own run_actions support
    appends to a "test now" result (see those methods' own docstrings)
    -- lets the person confirm not just THAT the configured actions
    ran, but roughly WHAT ran, right there in the same inline result
    text, without having to reopen the wizard and re-read the actions
    list themselves. Deliberately terse (one short clause per action,
    not a full restatement of every field) since this is meant to be
    joined with "; " into a single sentence alongside however many
    other actions ran in the same test -- a long, multi-line
    description per action would make that sentence unreadable well
    before more than two or three actions were configured.

    text is truncated to 37 characters (plus an ellipsis) for the same
    reason -- a long typed string shouldn't be allowed to dominate the
    whole summary line the way an untruncated one eventually would."""
    if action.kind == "click":
        return f"click ({action.button})"
    if action.kind == "move":
        return "move the mouse along its recorded path"
    if action.kind == "type":
        preview = action.text if len(action.text) <= 40 else action.text[:37] + "..."
        return f"type {preview!r}"
    if action.kind == "wait":
        return f"wait {action.duration_ms}ms"
    if action.kind == "key":
        return f"press {action.key_combo}"
    return action.kind


def _run_test_now_actions(found: bool, match_xy: Optional[tuple], primary_actions, fallback_actions,
                           on_found: str, on_not_found: str, run_actions: bool, stop_event,
                           scale: float = 1.0) -> tuple:
    """Shared by test_match_now and test_scroll_search_now's own
    run_actions support (see both methods' own docstrings for the
    feature this is part of) -- one place that resolves this step's
    on_found/on_not_found choice against whether THIS test run found
    the target, then replays whichever action list that resolves to
    for real, rather than two near-identical copies of this logic
    living separately in each of those two methods.

    Deliberately reuses player.py's own _resolve_outcome_action (the
    EXACT function real playback itself calls -- see player.py's own
    _run_image_recognition_event/_run_ocr_text_event) rather than
    reimplementing the on_found/on_not_found -> run_primary/
    run_fallback/skip/stop mapping here a second time -- a person
    validating "does this step actually do what I configured" needs
    that mapping to be bit-for-bit the same one a real scheduled run
    would use, not a parallel copy that could quietly drift out of
    sync with it over time. Likewise reuses player.Player's own
    _run_image_recognition_action for the actual click/move/type/wait/
    key replay of each action -- see that method's own docstring; this
    function is just the "which list, at what offset" decision around
    it, never a reimplementation of the replay itself.

    Returns (actions_ran, actions_error) -- actions_ran is a list of
    short human-readable strings (see _describe_action_for_message),
    one per action that actually ran, PLUS a single explanatory string
    in place of any actions when nothing ran for a legitimate
    configured reason (on_found/on_not_found resolved to "skip", to a
    genuine "stop" choice, or simply had no actions configured for the
    winning list) -- so the person always sees an honest account of
    what happened rather than a silently empty result. actions_error
    is None on success, or a short string describing what went wrong
    partway through (e.g. a "type" action failing because a keyboard
    library call raised) -- the actions_ran entries collected before
    the failure are still returned alongside it, since "here's what
    DID run before it broke" is itself useful information.

    A _StopPlaybackSignal from _resolve_outcome_action (the
    stop_fail/stop_success choices) is caught here, not re-raised --
    unlike real playback, where that signal is meant to end the WHOLE
    task, a single "test now" run has no larger task to stop; the
    person just gets told, via actions_ran, that this step is
    configured to stop the task at this exact point, which is itself
    useful confirmation without this call ever needing to look like a
    failure.

    Called (with run_actions already checked truthy by the caller, so
    this never even imports pynput otherwise) with match_xy as (x, y)
    -- the live match's own top-left, always present whenever found is
    True along every reachable path today -- or None when nothing was
    found. Defensively falls back to (0, 0) if run_primary is somehow
    resolved with match_xy still None (should not happen, since
    run_primary only ever comes from matched=True, which every caller
    of this function only passes when it already has a real match
    position in hand -- but a silent crash over a coordinate that was
    never going to matter for a fallback list is worse than a
    defensive fallback here).

    scale: the SAME real-playback-matching correction
    player.py's own _match_scale_factor exists for (see that
    function's own docstring for the full "why" -- the live match can
    legitimately be found at a different pixel size than the template/
    region primary_actions' own x/y were originally recorded against).
    1.0 (a pure no-op) by default; every caller of THIS function
    already computes its own scale_factor for the side-by-side
    comparison's own scale-drift diagnosis (test_match_now/
    test_scroll_search_now's image-mode branches) or can derive an
    equivalent one from evt.region's own width for OCR mode -- passed
    straight through here rather than recomputed, so "Test Now" always
    replays a step's actions with the EXACT same positioning real
    playback would use for the exact same match, not a second,
    independently-derived approximation of it. Applied ONLY to a
    run_primary replay (offset_x/offset_y == the match's own top-left,
    the case this correction actually applies to) -- a run_fallback
    replay's own offset (0, 0) is already absolute, with no template/
    region of its own to have been scaled relative to, so `scale` is
    simply never passed through for that branch below, regardless of
    whatever value this parameter was given."""
    actions_ran: list = []
    actions_error = None
    if not run_actions:
        return actions_ran, actions_error
    try:
        from types import SimpleNamespace

        from . import player as _player

        pseudo_evt = SimpleNamespace(on_found=on_found, on_not_found=on_not_found)
        try:
            outcome_action = _player._resolve_outcome_action(pseudo_evt, matched=found)
        except _player._StopPlaybackSignal as sig:
            outcome_action = "skip"
            actions_ran.append(f"(configured to stop here instead: {sig.message})")

        effective_scale = 1.0
        if outcome_action == "run_primary":
            raw_actions = primary_actions or []
            offset_x, offset_y = match_xy if match_xy is not None else (0, 0)
            effective_scale = scale
        elif outcome_action == "run_fallback":
            raw_actions = fallback_actions or []
            offset_x, offset_y = 0, 0
        else:
            raw_actions = []
            offset_x, offset_y = 0, 0
            if not actions_ran:
                actions_ran.append("(no actions configured to run for this outcome)")

        if raw_actions:
            from pynput.keyboard import Controller as KeyboardController
            from pynput.mouse import Controller as MouseController

            mouse_ctl = MouseController()
            keyboard_ctl = KeyboardController()
            action_player = _player.Player()
            objs = sorted((ImageRecognitionAction.from_dict(a) for a in raw_actions), key=lambda a: a.order)
            for action in objs:
                if stop_event is not None and stop_event.is_set():
                    actions_ran.append("(cancelled)")
                    break
                action_player._run_image_recognition_action(
                    action, offset_x, offset_y, mouse_ctl, keyboard_ctl, stop_event, scale=effective_scale)
                actions_ran.append(_describe_action_for_message(action))
        elif outcome_action in ("run_primary", "run_fallback") and not actions_ran:
            # The outcome resolved to an actual run (not skip/stop), but
            # that list is simply empty -- e.g. matched, on_found is
            # "continue", but no primary_actions were ever configured.
            # Distinct from the "skip"/"stop" explanatory messages above.
            actions_ran.append("(no actions configured to run for this outcome)")
    except Exception as e:
        actions_error = str(e)
    return actions_ran, actions_error


class _ScreenIRApi:
    """js_api object for the shared freeze-and-select window (see
    webui/screen_ir_window.html) -- used for BOTH Screen IR (pixel
    template matching) and OCR Text (see events.py's OcrTextEvent)
    steps, one shared window rather than a second persistent WebEngine-
    based window alongside it (see open_screen_ir_window's own mode
    parameter and this module's own _screen_ir_window docstring for
    why: a second such window would reintroduce the exact Chromium/
    QtWebEngine instability multiple windows caused before this file's
    own persistent-window redesign).

    All phases (full-image action capture, region select, the OCR-
    mode-only text-confirm step, cropped-region action capture) live
    in that page's own JS/canvas state -- finish/cancel are only
    called twice total per session, at the very end: once if the whole
    flow completes (finish, with everything Python needs to build one
    ImageRecognitionEvent or OcrTextEvent, depending on mode), or once
    if it's cancelled at any point (cancel, with nothing recorded).
    close_now is called separately, strictly AFTER finish -- see that
    method's own docstring and open_screen_ir_window's own on_finished
    parameter for the fuller "why a save success/failure confirmation
    screen sits between finish and the window actually closing" story.

    ONE instance is reused across every session (Screen IR OR OCR
    Text) for the whole app's lifetime -- reset() below is what makes
    that safe: called at the start of every session, fresh Events each
    time so a thread from a PREVIOUS session that's somehow still
    waiting on the OLD Event object can never be woken by this new
    one, or vice versa."""

    def __init__(self):
        self.result: Optional[dict] = None
        self.done = threading.Event()
        # Set once the save-result confirmation screen is ready to
        # close -- either its own countdown reaching zero, or the
        # person clicking its Close button (see the page's own
        # showSaveResult()). Deliberately a SEPARATE event from `done`
        # above: `done` means "the person finished step 3 and handed
        # over a result"; `close_requested` means "the confirmation
        # screen that came AFTER that is now done being looked at".
        self.close_requested = threading.Event()
        # Set once per session by open_screen_ir_window itself (not by
        # reset(), which runs before that session's own frozen
        # screenshot even exists yet) -- what run_ocr_on_region reads
        # to crop and OCR a region of THIS session's own frozen
        # desktop image. None outside of an OCR-mode session.
        self.frozen_png_path: Optional[Path] = None
        self.desktop_offset: "Tuple[int, int]" = (0, 0)
        # Set fresh by start_test_match_now on EVERY "Test now" click
        # (not just once per session, the way `done`/`close_requested`
        # above are) -- see cancel_test_now's own docstring for what
        # setting this actually does, and start_test_match_now's own
        # docstring for why a brand new Event is made per click rather
        # than reusing one across runs (so a stale, already-set event
        # left over from a PREVIOUS test the person cancelled can never
        # bleed into cancelling the very next one before it even
        # starts).
        self.test_now_stop_event = threading.Event()

    def reset(self):
        """Prepares this same instance for a brand new session -- see
        this class's own docstring on why one instance is reused
        rather than a fresh one constructed each time (the window
        itself is reused too, for the same reason)."""
        self.result = None
        self.done = threading.Event()
        self.close_requested = threading.Event()
        self.test_now_stop_event = threading.Event()

    def get_ui_setting(self, key: str, default=None):
        """Same per-user UI-preference store webui_app.py's own Api
        exposes for the main window (see ui_settings.py) -- needed
        here too because this window's own js_api is THIS class, not
        that one. Without this method, screen_ir_window.html's own
        makeFloaterCollapsible calling window.pywebview.api.
        get_ui_setting(...) at the very start of every initScreenIRWindow
        call (see initFloaterPanels) throws (not a function), aborting
        the rest of that init function -- the window opens but nothing
        past that point (including the phase="A" reset just after it)
        ever runs, which is exactly the "Screen IR window doesn't open
        any more" regression this method fixes."""
        return _ui_settings.get(key, default)

    def set_ui_setting(self, key: str, value) -> dict:
        ok = _ui_settings.set(key, value)
        return {"ok": ok}

    def finish(self, region, primary_actions, fallback_actions, desktop_size, target_text="",
               on_found="continue", on_not_found="continue",
               outcome_timeout_ms=None, custom_image_path=None, scroll_point=None,
               scroll_directions=None, delay_before_ms=0, delay_after_ms=0,
               match_mode="best", match_index=1, relaxed_confidence_delta=0.0,
               confidence=None, poll_interval_ms=None, extra_template_paths=None,
               grayscale=False, actual_mode="image", optimize_ocr_for_ui_text=True,
               try_wide_dpi_range=False, try_rotation_tolerance=False,
               try_feature_matching_fallback=False, try_edge_matching_fallback=False,
               remember_location=False, auto_learn_location=False, persist_location=False,
               region_mode="pixels"):
        self.result = {
            "region": region,
            # "pixels" (the default, and the only thing every session
            # predating this feature ever sends) or "relative" -- see
            # events.py's own ImageRecognitionEvent.region_mode
            # docstring, and screen_ir_window.html's own "Use relative
            # (%) coordinates" checkbox next to the region display.
            "region_mode": region_mode,
            "primary_actions": primary_actions,
            "fallback_actions": fallback_actions,
            "desktop_size": desktop_size,
            # Only ever non-empty for an OCR-mode session (see
            # screen_ir_window.html's own finalizeAndSave) -- ignored
            # entirely by an image-mode caller, the same way image-
            # mode's own template crop below is meaningless for an
            # OCR-mode caller.
            "target_text": target_text,
            # Step 4's own outcome-conditions menu, both modes -- see
            # events.py's own OUTCOME_CHOICES for the full menu/
            # semantics. "continue" for both (the default in both this
            # signature and events.py's own dataclass fields) is the
            # original, only-ever-existed-before behavior.
            "on_found": on_found,
            "on_not_found": on_not_found,
            # None means "use this recording's own current global
            # default" -- webui_app.py's own _build_screen_ir_event/
            # _build_ocr_text_event only overrides timeout_ms when this
            # is genuinely set, so leaving Step 4's timeout field
            # untouched costs nothing and changes nothing.
            "outcome_timeout_ms": outcome_timeout_ms,
            # Step 2's own "use a custom image instead of the live
            # screenshot" choice (see pick_custom_image above and
            # screen_ir_window.html's own pickCustomImage) -- None
            # (the default, both here and there) means "region was
            # selected on the live screenshot, as this always worked
            # before"; a real path means region (above) is in THAT
            # image's own local pixel space instead, and
            # open_screen_ir_window's own post-processing below needs
            # to crop the saved template from it rather than from
            # tmp_png. Image mode only in practice (region is
            # meaningless for OCR's own target_text-only result), but
            # accepted here regardless -- an OCR-mode caller simply
            # never has a reason to set it.
            "custom_image_path": custom_image_path,
            # "Scroll x/y until found" -- see events.py's own
            # ImageRecognitionEvent.scroll_point/scroll_directions
            # docstrings for the full feature and exact semantics.
            # scroll_point is [x, y] in absolute desktop coordinates
            # (already offset-adjusted by screen_ir_window.html's own
            # finalizeAndSave, same as fallback_actions above) or None
            # -- the sole flag for "this step doesn't use scrolling at
            # all", both mode. scroll_directions is a list of plain
            # dicts already matching ScrollDirectionConfig's own field
            # names -- webui_app.py's own _build_screen_ir_event/
            # _build_ocr_text_event reconstruct the real dataclass
            # instances from them.
            "scroll_point": scroll_point,
            "scroll_directions": scroll_directions or [],
            # Step 7's own two plain delay fields (the final step,
            # both modes) -- see events.py's own delay_before_ms/
            # delay_after_ms docstring for the full feature. REPLACES
            # the old "custom_wait_seconds" parameter this method used
            # to accept entirely (a recording-time clock trick with no
            # field of its own -- see that same docstring for why it
            # needed no migration path when removed). 0 (the default,
            # both here and on the event itself) is a complete no-op.
            "delay_before_ms": delay_before_ms,
            "delay_after_ms": delay_after_ms,
            # "Which occurrence" and "one more, gentler try" -- see
            # events.py's own match_mode/match_index/
            # relaxed_confidence_delta docstrings. "best"/1/0.0 (the
            # defaults, both here and on the event itself) reproduce
            # this app's own original, only-ever-existed-before
            # behavior exactly.
            "match_mode": match_mode,
            "match_index": match_index,
            "relaxed_confidence_delta": relaxed_confidence_delta,
            # Per-step overrides for this recording's own global
            # confidence/poll_interval_ms defaults -- same "starts at
            # the real current default, can be edited, whatever's
            # there at save time wins" pattern outcome_timeout_ms
            # above already established. None means the wizard's own
            # UI never actually sent a value (shouldn't normally
            # happen, since the field always shows a real number) --
            # webui_app.py's own _build_screen_ir_event/
            # _build_ocr_text_event fall back to the recording-level
            # default in that case.
            "confidence": confidence,
            "poll_interval_ms": poll_interval_ms,
            # "Try image A, then B, then C" -- see events.py's own
            # extra_templates docstring. Raw filesystem paths here
            # (not yet the task-relative filenames extra_templates
            # itself stores) -- webui_app.py's own save path is what
            # actually copies each one into the task directory and
            # converts to that relative form, same as the primary
            # template/custom_image_path already work.
            "extra_template_paths": extra_template_paths or [],
            # See events.py's own ImageRecognitionEvent.grayscale
            # docstring.
            "grayscale": bool(grayscale),
            # The ACTUAL, final mode chosen on Phase MATCH_TYPE -- see
            # screen_ir_window.html's own finalizeAndSave for the full
            # "why this, not the mode open_screen_ir_window was called
            # with" reasoning. This is what open_screen_ir_window's own
            # post-processing (and, through it, webui_app.py's own
            # on_finished routing) actually uses to decide whether to
            # build an ImageRecognitionEvent or an OcrTextEvent now.
            "actual_mode": actual_mode,
            # OCR-mode only in practice (meaningless for image-mode's
            # own pixel-template matching) but accepted regardless,
            # same as target_text above -- see ocr.py's own
            # extract_word_boxes.optimize_for_ui_text docstring for
            # what this actually changes and why it defaults True.
            "optimize_ocr_for_ui_text": bool(optimize_ocr_for_ui_text),
            # Image mode only in practice (meaningless for OCR's own
            # text search, which has no template/scale concept at all)
            # but accepted regardless, same as grayscale above -- see
            # events.py's own ImageRecognitionEvent.try_wide_dpi_range
            # docstring for what this actually changes and why it
            # defaults off.
            "try_wide_dpi_range": bool(try_wide_dpi_range),
            # Image mode only, same reasoning as try_wide_dpi_range
            # immediately above -- see events.py's own
            # ImageRecognitionEvent.try_rotation_tolerance docstring.
            "try_rotation_tolerance": bool(try_rotation_tolerance),
            # Image mode only, same reasoning as try_wide_dpi_range
            # above -- see events.py's own
            # ImageRecognitionEvent.try_feature_matching_fallback
            # docstring.
            "try_feature_matching_fallback": bool(try_feature_matching_fallback),
            # Same reasoning again -- see events.py's own
            # ImageRecognitionEvent.try_edge_matching_fallback
            # docstring.
            "try_edge_matching_fallback": bool(try_edge_matching_fallback),
            # Image mode only (meaningless for OCR's own text search,
            # which has no fixed template rectangle to narrow a
            # future search around) -- see events.py's own
            # ImageRecognitionEvent.remember_location/
            # auto_learn_location docstrings for the full feature.
            # known_location itself is never set here -- it always
            # starts empty (meaning "use region above") for a
            # freshly-recorded step; it's only ever populated later,
            # in memory, by a real playback run (see player.py's own
            # _run_image_recognition_event).
            "remember_location": bool(remember_location),
            "auto_learn_location": bool(auto_learn_location),
            # Same "image mode only" scoping as remember_location/
            # auto_learn_location just above -- see events.py's own
            # ImageRecognitionEvent.persist_location docstring for the
            # full feature.
            "persist_location": bool(persist_location),
        }
        self.done.set()
        return {"ok": True}

    def finish_capture(self, region, variable_name, desktop_size):
        """Sibling to finish() above, for the "capture" choice on
        Phase MATCH_TYPE (see events.py's own CaptureTextEvent
        docstring for the full feature) -- deliberately a SEPARATE,
        much simpler method rather than overloading finish()'s own
        already-large signature with parameters (primary_actions,
        outcome conditions, delays, match_mode, ...) that have no
        meaning at all for a step that just reads a region's text once
        and stores it: there's no match to find, no found/not-found
        outcome to configure, no fallback location, no template image
        to save.

        region: absolute virtual-desktop coordinates ([x1, y1, x2,
        y2]), same convention as finish()'s own region parameter.
        variable_name: the plain identifier this value will be
        referenced by later via {{name}} in typed text (see events.py's
        own CaptureTextEvent docstring) -- validated client-side
        (screen_ir_window.html's own confirmCapture) before this is
        ever called; a genuinely empty/invalid name still reaches here
        if that check is somehow bypassed, and webui_app.py's own
        _build_capture_text_event is what actually refuses to save
        one, same defense-in-depth as every other field this whole
        window hands back."""
        self.result = {
            "region": region,
            "variable_name": variable_name,
            "desktop_size": desktop_size,
            "actual_mode": "capture",
        }
        self.done.set()
        return {"ok": True}

    def pick_custom_image(self):
        """Called from JS (both modes) -- opens a native "choose an
        image file" dialog and, if something was actually picked,
        validates it's a real, readable image (via PIL, not just a
        file extension check) before handing it back. Returns
        {"ok": True, "path": ..., "url": ..., "width": ..., "height": ...}
        on success (path is the real filesystem path, for Python's own
        later use -- e.g. run_ocr_on_region/open_screen_ir_window's own
        post-processing below; url is that same path as a file://
        URI, for the JS side's own `new Image().src`), or
        {"ok": False, "error": None} if the dialog was simply
        cancelled (not a failure -- the person changed their mind,
        screen_ir_window.html's own pickCustomImage treats this as a
        silent no-op, not an error to surface), or
        {"ok": False, "error": "..."} if a file WAS chosen but isn't
        actually a valid image (picked the wrong file, a corrupted
        download, etc.) -- genuinely worth surfacing, not silently
        falling through to whatever backdrop was already active."""
        try:
            import webview
        except Exception:
            return {"ok": False, "error": "Internal error: webview unavailable."}
        result = _screen_ir_window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=str(Path.home()),
            file_types=("Image files (*.png;*.jpg;*.jpeg;*.bmp;*.gif;*.webp)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False, "error": None}  # cancelled, not a failure -- see docstring
        path = Path(result[0] if isinstance(result, (list, tuple)) else result)
        try:
            from PIL import Image
            with Image.open(path) as img:
                width, height = img.size
        except Exception as e:
            return {"ok": False, "error": f"Couldn't open '{path.name}' as an image: {e}"}
        return {"ok": True, "path": str(path), "url": path.as_uri(), "width": width, "height": height}

    def pick_extra_template_images(self):
        """Called from JS (image mode only) -- the "try image A, then
        B, then C" fallback-through-alternates feature (see events.py's
        own extra_templates docstring): opens a native file dialog that
        allows selecting SEVERAL image files at once (allow_multiple=
        True), for adding a batch of alternate reference images in one
        pick rather than repeating a single-file dialog per image.

        Returns {"ok": True, "images": [{"path": ..., "url": ...,
        "width": ..., "height": ...}, ...]} -- one entry per file that
        was ACTUALLY a valid, readable image; a file that turned out
        not to be (picked the wrong file, a corrupted download) is
        silently skipped rather than failing the whole batch over one
        bad file, since the person may have picked several good ones
        alongside it. {"ok": False, "error": None} if the dialog was
        simply cancelled outright (not a failure -- see
        pick_custom_image's own identical convention), or {"ok": True,
        "images": []} if files WERE chosen but literally none of them
        were valid images -- still not a hard error, since screen_ir_
        window.html's own JS can word "none of those were valid
        images" more specifically than a generic error string here
        could."""
        try:
            import webview
        except Exception:
            return {"ok": False, "error": "Internal error: webview unavailable."}
        result = _screen_ir_window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=str(Path.home()),
            allow_multiple=True,
            file_types=("Image files (*.png;*.jpg;*.jpeg;*.bmp;*.gif;*.webp)", "All files (*.*)"),
        )
        if not result:
            return {"ok": False, "error": None}  # cancelled, not a failure -- see docstring
        paths = result if isinstance(result, (list, tuple)) else [result]
        images = []
        from PIL import Image
        for raw_path in paths:
            path = Path(raw_path)
            try:
                with Image.open(path) as img:
                    width, height = img.size
            except Exception:
                continue  # not a valid image -- skip it, don't sink the whole batch
            images.append({"path": str(path), "url": path.as_uri(), "width": width, "height": height})
        return {"ok": True, "images": images}

    def run_ocr_on_region(self, region, custom_image_path=None, optimize_for_ui_text=True):
        """Called from JS (OCR mode only), right after a region is
        selected -- runs OCR on that crop and returns the detected
        text (words joined in reading order), for the person to
        confirm or edit rather than having to type the whole target
        string from scratch themselves.

        region is [x1, y1, x2, y2] -- in absolute virtual-desktop
        coordinates (same convention as finish's own region parameter)
        when cropping THIS session's own frozen screenshot (the
        default, custom_image_path=None); in that OTHER image's own
        local pixel space, no desktop offset involved at all, when
        custom_image_path is given instead -- see
        screen_ir_window.html's own pickCustomImage/finalizeAndSave
        for why a custom image needs no offset math at all: it isn't
        a crop of the desktop to begin with, so there's no desktop
        offset for it to even be relative to.

        Returns {"text": ..., "error": None} on success, or
        {"text": "", "error": "..."} if tesseract genuinely isn't
        installed or OCR itself raised -- surfaced directly in the
        text field (see screen_ir_window.html's own goToPhaseText) as
        a real, readable error rather than a silently blank field with
        no indication anything went wrong. Confirmed as a real, not
        just theoretical, gap: an earlier version of this caught every
        exception and always returned an empty string, meaning a
        genuine problem on someone's machine (a broken tessdata path,
        a permissions error reading the frozen screenshot, tesseract
        itself erroring) looked IDENTICAL to "OCR correctly found no
        text here" -- completely undiagnosable from the person's own
        side. An empty crop or nothing detected still returns "" with
        no error, same as before -- that's a normal, expected outcome,
        not a failure."""
        source_path = Path(custom_image_path) if custom_image_path else self.frozen_png_path
        if source_path is None:
            return {"text": "", "error": "Internal error: no frozen screenshot for this session."}
        tesseract_path = _ocr.find_tesseract()
        if tesseract_path is None:
            return {"text": "", "error": "tesseract isn't installed (or isn't on PATH) -- type the target text by hand instead, or install tesseract and try again."}
        try:
            from PIL import Image
            x1, y1, x2, y2 = region
            if custom_image_path:
                box = (x1, y1, x2, y2)  # already local to that image -- see this method's own docstring
            else:
                ox, oy = self.desktop_offset
                box = (x1 - ox, y1 - oy, x2 - ox, y2 - oy)
            with Image.open(source_path) as full_img:
                crop = full_img.crop(box).copy()
            words = _ocr.extract_word_boxes(crop, tesseract_path, optimize_for_ui_text=optimize_for_ui_text)
        except Exception as e:
            return {"text": "", "error": f"OCR failed: {e}"}
        # Grouped into distinct LINES (see extract_word_boxes' own
        # line_key -- tesseract's own block_num/par_num/line_num),
        # not flattened into one single space-joined string -- a
        # region can genuinely contain several separate, unrelated
        # lines of text (a paragraph, several stacked UI elements),
        # and the person needs to actually SEE that structure to
        # pick/edit down to the one specific line or phrase they
        # actually want as the target -- see screen_ir_window.html's
        # own #ocr-text-input, now a multi-line textarea for exactly
        # this reason. Lines ordered top-to-bottom (by each line's own
        # topmost word), words within a line ordered left-to-right --
        # matches how a person would actually read the region back,
        # not just whatever order tesseract itself happened to emit
        # them in.
        lines_by_key: Dict[tuple, list] = {}
        for w in words:
            lines_by_key.setdefault(w["line_key"], []).append(w)
        ordered_lines = sorted(
            lines_by_key.values(), key=lambda line_words: min(w["top"] for w in line_words))
        text = "\n".join(
            " ".join(w["text"] for w in sorted(line_words, key=lambda w: w["left"]))
            for line_words in ordered_lines
        )
        return {"text": text, "error": None}

    def start_test_match_now(self, mode, region, confidence, target_text="", custom_image_path=None,
                              countdown_seconds=0, result_auto_close_seconds=8, grayscale=False,
                              optimize_ocr_for_ui_text=True, try_wide_dpi_range=False,
                              try_rotation_tolerance=False, try_feature_matching_fallback=False,
                              try_edge_matching_fallback=False, scroll_point=None,
                              scroll_directions=None, primary_actions=None, fallback_actions=None,
                              on_found="continue", on_not_found="continue", run_actions=False):
        """The real entry point the "test now" button actually calls
        now (see screen_ir_window.html's own testMatchNow) -- replaces
        a direct call to test_match_now below with one that first
        gives the person a real, visible countdown to switch to (and
        bring to the front of) whatever they actually want tested,
        then runs the real test, then shows the result in its own mini
        window -- see _test_match_now_worker's own docstring for the
        full flow this kicks off.

        scroll_point/scroll_directions -- the SAME "scroll x/y until
        found" configuration screen_ir_window.html's own Step 7
        registers (see events.py's own ImageRecognitionEvent.
        scroll_point/scroll_directions docstrings), passed straight
        through from this session's own IN-PROGRESS, not-yet-saved
        wizard state, exactly as region/confidence/etc. above already
        are. scroll_point is [x, y] absolute desktop pixels or None
        (the sole flag, same convention as the real event field);
        scroll_directions is a list of plain dicts matching
        ScrollDirectionConfig's own field names, same shape finish()
        above already accepts and webui_app.py's own
        _build_screen_ir_event/_build_ocr_text_event already
        reconstruct real dataclasses from. When scroll_point is set,
        _test_match_now_worker below dispatches to
        test_scroll_search_now instead of test_match_now -- see that
        method's own docstring for why this is a THIN WRAPPER around
        player.py's own _run_scroll_search, not a second
        reimplementation of it.

        Deliberately fire-and-forget, not a call the JS side awaits
        the result of: the whole countdown-then-test-then-result flow
        can legitimately run for many seconds (a long countdown, plus
        however long the result window stays up before being
        dismissed), and blocking a single JS-to-Python RPC call for
        that long isn't a risk worth taking when the existing
        Record/Play/Queue countdowns already prove out a
        fire-and-forget background-thread pattern for exactly this
        shape of "count down, then do the real thing" flow (see
        webui_app.py's own _record_countdown_worker) -- this mirrors
        that same, already-working design rather than inventing a new
        one. Returns immediately once the background thread is
        started; the actual result reaches the person via the result
        mini window, and reaches this session's own inline "Test now"
        result display via a direct evaluate_js call back into this
        window once the test itself completes (see
        _test_match_now_worker).

        Also minimizes THIS window (the Screen IR editor itself)
        immediately, before the countdown/thread even starts -- a
        person running "Test now" is very often already looking at
        their actual target app, and the editor window (which can be
        large, and typically sits front-and-center since it was just
        being used to configure this step) has no reason to still be
        in the way for however long the countdown+capture takes. Not
        just a convenience: it also means one less large window that
        could itself end up inside the eventual screenshot if it
        happens to overlap the target region. Best-effort (see
        _call_with_timeout) -- if it fails for any reason, the person
        can still minimize it manually the way they always could,
        exactly as before this existed.

        A fresh threading.Event is made here (self.test_now_stop_event)
        on EVERY call, not reused across clicks -- see cancel_test_now
        for what it's actually for (letting the person abort a
        potentially lengthy scroll-search test early). A fresh Event
        per click means a person who cancelled a PREVIOUS test can
        never have that same, already-set Event silently abort the
        very next one before it even gets going -- the same "give
        every run its own signal" reasoning reset() already applies to
        `done`/`close_requested` above.

        primary_actions/fallback_actions/on_found/on_not_found/
        run_actions -- opt-in "also replay this step's own configured
        actions for real" support (see test_match_now/
        test_scroll_search_now's own docstrings, and
        _run_test_now_actions, for the full feature) -- passed straight
        through to _test_match_now_worker below, which threads them the
        rest of the way into whichever of those two methods actually
        runs. run_actions defaults to False, matching this whole
        wizard's "real clicks/keystrokes are strictly opt-in" posture --
        screen_ir_window.html's own Test Now handler only ever sends
        True when the person has explicitly checked its own dedicated
        "also perform this step's actions for real" checkbox, right
        next to its own inline warning."""
        if _screen_ir_window is not None:
            _call_with_timeout(lambda: _screen_ir_window.minimize(), timeout=0.5, default=None)
        self.test_now_stop_event = threading.Event()
        # The new action-replay params are threaded through via this
        # closure's own captured kwargs, not appended onto the args
        # tuple below -- self.test_now_stop_event stays the LAST
        # element of that tuple, byte-for-byte unchanged from before
        # this feature existed, since an existing test keys off exactly
        # that position (args[-1]) to find the stop_event a given run
        # was given; a plain args-tuple append would have silently
        # broken that.
        def _run_worker():
            self._test_match_now_worker(
                mode, region, confidence, target_text, custom_image_path,
                countdown_seconds, result_auto_close_seconds, grayscale,
                optimize_ocr_for_ui_text, try_wide_dpi_range, try_rotation_tolerance,
                try_feature_matching_fallback, try_edge_matching_fallback,
                scroll_point, scroll_directions, self.test_now_stop_event,
                primary_actions=primary_actions, fallback_actions=fallback_actions,
                on_found=on_found, on_not_found=on_not_found, run_actions=run_actions)

        threading.Thread(target=_run_worker, args=(), daemon=True).start()
        return {"ok": True}

    def cancel_test_now(self):
        """Aborts an in-flight "Test now" run early -- wired to a
        Cancel button screen_ir_window.html's own testMatchNow shows
        specifically while a scroll-search test is running (see that
        function's own comment for why it's scoped to the scroll-
        search variant: an ordinary, non-scrolling test is already a
        single near-instant check once its countdown finishes, with
        nothing meaningful left to cancel once it starts, while a
        scroll-search test can legitimately run for tens of seconds
        per configured direction -- see events.py's own
        ScrollDirectionConfig.duration_s).

        Setting self.test_now_stop_event here reaches TWO different
        places _test_match_now_worker's own thread may currently be
        sitting in, depending on timing:

        - Still inside the pre-test countdown: the countdown loop
          below checks this Event on every ~0.05s tick, same cadence
          it already checks its own `closed_early` on, and aborts the
          WHOLE test (no test ever runs) rather than falling into
          "run the test immediately" the way closing the countdown
          window itself (closed_early) deliberately does -- Cancel and
          "I'm ready now" are different signals, so they're kept as
          two different Events rather than overloading one.

        - Already inside test_scroll_search_now's own per-direction
          calls into player.py's own _run_scroll_search: that
          function already checks stop_event.is_set() on every single
          scroll tick (see its own docstring) -- the exact same
          responsive-cancellation mechanism real playback's own Stop
          button already relies on, reused here as-is rather than
          reimplemented, since this passes the very same Event through
          as _run_scroll_search's own stop_event parameter.

        A no-op, not an error, if nothing is currently running (the
        Event is simply left set, harmlessly replaced by
        start_test_match_now's own fresh Event before the next run
        ever starts)."""
        self.test_now_stop_event.set()
        return {"ok": True}

    def get_cancel_test_now_hotkey_display(self) -> str:
        """The formatted, human-readable combo currently bound to the
        "cancel Test Now" global hotkey (e.g. "Ctrl+Alt+Shift+T") --
        read fresh on every call (not cached) so it reflects whatever
        the person has it customized to via Customize Hotkeys right
        now, not whatever it was when this window/session first opened.
        Used by screen_ir_window.html to tell the person what to press,
        both under the Cancel button and inside the pre-test countdown
        mini window (see start_test_match_now/_test_match_now_worker)."""
        return _hotkeys.format_hotkey_for_display(_hotkeys.get_hotkey("cancel_test_now"))

    def _test_match_now_worker(self, mode, region, confidence, target_text, custom_image_path,
                                countdown_seconds, result_auto_close_seconds, grayscale=False,
                                optimize_ocr_for_ui_text=True, try_wide_dpi_range=False,
                                try_rotation_tolerance=False, try_feature_matching_fallback=False,
                                try_edge_matching_fallback=False, scroll_point=None,
                                scroll_directions=None, stop_event=None, primary_actions=None,
                                fallback_actions=None, on_found="continue", on_not_found="continue",
                                run_actions=False):
        """Runs entirely on its own background thread (see
        start_test_match_now above) -- ticks down a real, visible
        CountdownOverlay (same "person needs time to switch to their
        target app first" reasoning as Record's own pre-recording
        delay, and the same mini-window CLASS, just this feature's own
        section identity/message text), then runs the actual test
        (test_match_now below, unchanged), then shows the result via
        TestResultOverlay, AND separately pushes that same result back
        into this session's own Screen IR window (the inline "Test
        now" display screen_ir_window.html's own applyTestNowResult
        renders) so it's still there to read once the result window
        itself is dismissed -- the popup is for getting the person's
        attention right when it matters (they may well be looking at
        their target app, not this app's window, the instant the test
        finishes); the inline display is what's left once they're
        looking at this window again.

        Closing the countdown window early (its own native close/X
        button) means "I'm ready now" -- skips the rest of the
        countdown and runs the test immediately, rather than
        cancelling anything; see CountdownOverlay.show's own
        closed_early parameter. Setting stop_event (see cancel_test_now)
        is the genuinely DIFFERENT signal -- it aborts the countdown
        outright, with no test run at all, checked at the same ~0.05s
        cadence as closed_early just below.

        scroll_point/scroll_directions -- see start_test_match_now's
        own docstring for what these are. When scroll_point is set
        (and the countdown wasn't itself cancelled), this dispatches to
        test_scroll_search_now instead of test_match_now for the
        actual check -- everything else about this method (the
        countdown, the popup, pushing the result back into the inline
        display) stays identical either way, since both methods return
        the same {"ok", "found"/"error", ...} result shape.

        primary_actions/fallback_actions/on_found/on_not_found/
        run_actions -- passed straight through, unchanged, to whichever
        of test_match_now/test_scroll_search_now ends up running (see
        start_test_match_now's own docstring for what these are); when
        run_actions is True and the test itself succeeded, the message
        built below also gets an "Also replayed: ..." (or a "couldn't
        finish replaying..." error) sentence appended, from
        result["actions_ran"]/result["actions_error"] -- see the
        message-building block below."""
        countdown_seconds = max(0, int(countdown_seconds or 0))
        cancelled = False
        # Fetched ONCE, before the countdown loop even starts, since
        # it's Python-internal use of the exact same helper
        # get_cancel_test_now_hotkey_display exposes to the wizard's
        # own JS -- no need to round-trip through the Api method here.
        cancel_hotkey_display = _hotkeys.format_hotkey_for_display(
            _hotkeys.get_hotkey("cancel_test_now"))
        if countdown_seconds > 0:
            countdown = CountdownOverlay()
            closed_early = threading.Event()
            countdown.show(closed_early=closed_early)
            # See test_scroll_search_now's own docstring for why the
            # countdown message itself calls out the real, physical
            # scrolling about to happen when this is a scroll-search
            # test -- the same "give the person a moment to prepare"
            # window ordinary Test Now already uses, just with wording
            # that's honest about what's actually about to happen this
            # time (a real mouse move + real scroll-wheel input, not
            # just a screenshot).
            countdown_label = ("Test now -- switch to your target app "
                                "(this WILL scroll it for real):") if scroll_point else \
                "Test now -- switch to your target app:"
            remaining = countdown_seconds
            while remaining > 0:
                if closed_early.is_set() or (stop_event is not None and stop_event.is_set()):
                    break
                countdown.update(
                    countdown_label,
                    f"{remaining} second{'s' if remaining != 1 else ''}",
                    section="ocr_test" if mode == "ocr" else "screen_ir",
                    cancel_hint=f"Press {cancel_hotkey_display} at any time to stop this test.")
                end = time.monotonic() + 1.0
                while time.monotonic() < end:
                    if closed_early.is_set() or (stop_event is not None and stop_event.is_set()):
                        break
                    time.sleep(0.05)
                if closed_early.is_set() or (stop_event is not None and stop_event.is_set()):
                    break
                remaining -= 1
            countdown.hide()
            cancelled = stop_event is not None and stop_event.is_set()
            if not cancelled:
                # Confirmed real bug (reported with a screenshot): calling
                # test_match_now immediately after hide() can capture the
                # countdown window's OWN pixels still partway through
                # disappearing -- window.destroy() returning doesn't
                # guarantee the OS compositor has actually finished
                # removing it from the screen by the time the very next
                # instruction runs, especially with animation/redraw
                # latency (any close/minimize transition, a slower
                # display pipeline, remote desktop, etc.). A few pixels of
                # leftover overlay right in/near the search region is
                # exactly the kind of thing that quietly tanks a match
                # score without an obvious cause. This fixed settle delay
                # -- deliberately after hide() finishes, not shortening
                # the countdown itself -- gives the OS the time it needs
                # to genuinely finish clearing the window before the
                # actual capture happens.
                time.sleep(_POST_COUNTDOWN_SETTLE_SECONDS)

        if cancelled:
            result = {"ok": False, "error": "Test cancelled.", "cancelled": True}
        elif scroll_point:
            result = self.test_scroll_search_now(
                mode, region, confidence, target_text, custom_image_path, scroll_point,
                scroll_directions, stop_event, grayscale=grayscale,
                optimize_ocr_for_ui_text=optimize_ocr_for_ui_text,
                try_wide_dpi_range=try_wide_dpi_range, try_rotation_tolerance=try_rotation_tolerance,
                try_edge_matching_fallback=try_edge_matching_fallback,
                primary_actions=primary_actions, fallback_actions=fallback_actions,
                on_found=on_found, on_not_found=on_not_found, run_actions=run_actions)
        else:
            result = self.test_match_now(mode, region, confidence, target_text, custom_image_path,
                                          grayscale=grayscale, optimize_ocr_for_ui_text=optimize_ocr_for_ui_text,
                                          try_wide_dpi_range=try_wide_dpi_range,
                                          try_rotation_tolerance=try_rotation_tolerance,
                                          try_feature_matching_fallback=try_feature_matching_fallback,
                                          try_edge_matching_fallback=try_edge_matching_fallback,
                                          primary_actions=primary_actions, fallback_actions=fallback_actions,
                                          on_found=on_found, on_not_found=on_not_found,
                                          run_actions=run_actions, stop_event=stop_event)

        if _screen_ir_window is not None:
            _call_with_timeout(
                lambda: _screen_ir_window.evaluate_js(f"applyTestNowResult({json.dumps(result)})"),
                timeout=0.5, default=None)

        if result.get("cancelled"):
            # Checked BEFORE the generic "not ok" branch below -- a
            # cancelled run would otherwise fall into that branch too
            # (cancelled results also have ok=False), showing as a
            # plain, indistinguishable failure instead of the genuine
            # third "deliberately stopped" state this is meant to be
            # (see TestResultOverlay.show's own cancelled parameter).
            message = "Test stopped -- cancelled via hotkey."
            ok = False
        elif not result.get("ok"):
            message = result.get("error") or "Test failed for an unknown reason."
            ok = False
        elif result.get("found"):
            ok = True
            if result.get("scroll_direction"):
                # Scroll-search found it -- say WHERE, not just THAT,
                # since "which direction/how far" is exactly the
                # diagnostic information a person validating a scroll-
                # search setup is running this test to see (see this
                # module's own feature docstring on test_scroll_search_now).
                message = (f"Match found after scrolling {result['scroll_direction']} "
                           f"({result.get('scroll_ticks', 0)} tick(s)) -- score "
                           f"{result['score'] * 100:.1f}% (confidence needed: {confidence * 100:.0f}%+).")
            else:
                score_pct = f"{result['score'] * 100:.1f}"
                needed_pct = f"{confidence * 100:.0f}"
                message = f"Match found -- score {score_pct}% (confidence needed: {needed_pct}%+)."
        else:
            ok = False
            if scroll_point:
                # See test_scroll_search_now's own docstring for why
                # there's no single "best score" to report here the way
                # the ordinary, non-scrolling path always has one --
                # check_fn along this path is a binary found/not-found
                # gate, not a running best-score tracker.
                message = "No match found after scrolling through every configured direction."
            else:
                score_pct = f"{result['score'] * 100:.1f}"
                needed_pct = f"{confidence * 100:.0f}"
                message = f"No match -- best score is {score_pct}% (confidence needed: {needed_pct}%+)."

        # Only reachable for a test that actually ran to completion (the
        # cancelled/"not ok" branches above never get here, and never
        # ran any actions in the first place) -- appends what
        # _run_test_now_actions actually did onto whichever message the
        # found/not-found branch above already built, so the popup AND
        # the inline result both say what happened to the CLICK, not
        # just the detection.
        if run_actions and result.get("actions_ran"):
            # Capped at 4 entries (+ a "and N more" trailer) -- belt
            # and suspenders alongside overlay_test_result.html's own
            # #result-message height cap/internal scroll (see that
            # file's own comment on why THIS message is what pushed
            # the Confirm button down in the first place): a step with
            # many configured actions could otherwise make this one
            # sentence grow without any real bound, and there's no
            # reason the popup/inline text needs to spell out every
            # single one when "here's the first few, plus how many
            # more ran" already answers the question this line exists
            # to answer -- did my configured actions actually run.
            actions_ran = result["actions_ran"]
            shown = actions_ran[:4]
            summary = "; ".join(shown)
            if len(actions_ran) > 4:
                summary += f"; and {len(actions_ran) - 4} more"
            message += " Also replayed: " + summary + "."
        if run_actions and result.get("actions_error"):
            message += f" (Couldn't finish replaying the configured actions: {result['actions_error']})"

        TestResultOverlay().show(message, ok, auto_close_seconds=max(1, int(result_auto_close_seconds or 8)),
                                  mode=mode, cancelled=bool(result.get("cancelled")))

    def test_match_now(self, mode, region, confidence, target_text="", custom_image_path=None,
                        grayscale=False, optimize_ocr_for_ui_text=True, try_wide_dpi_range=False,
                        try_rotation_tolerance=False, try_feature_matching_fallback=False,
                        try_edge_matching_fallback=False, primary_actions=None, fallback_actions=None,
                        on_found="continue", on_not_found="continue", run_actions=False, stop_event=None):
        """The "test now" feature (Step 7, both modes) -- called from
        JS on demand, when the person clicks the button, never
        automatically. Tests THIS session's own template/text against
        a FRESH screenshot of the real, live desktop taken right now
        -- deliberately NOT against this session's own frozen
        screenshot (region/custom_image_path below are only ever used
        here to know WHAT to test, cropping the template from wherever
        it was actually selected from, exactly like finish's own later
        real crop does -- never as what gets tested AGAINST). Testing
        against the session's own frozen image would trivially score
        near-perfectly regardless of confidence, since it would just be
        comparing the template to (a crop of) itself -- not informative
        feedback about anything. Testing against the real, current
        desktop is meaningful even mid-wizard: if nothing on screen has
        changed since the window opened, a real, live capture still
        naturally comes back nearly identical to the frozen one, a
        genuine (if modest) sanity check that the template itself
        isn't malformed; if something HAS changed in the background, a
        live test can surface that directly, which testing against the
        frozen image never could.

        mode is "image" or "ocr" -- this window is shared between both
        (see this class's own docstring), and each needs a completely
        different check: image mode template-matches the region
        cropped from region/custom_image_path against the live
        capture; OCR mode text-searches for target_text on the live
        capture directly (no template crop of its own to speak of).

        Returns {"ok": True, "found": bool, "score": float,
        "template_crop": Optional[str], "live_crop": Optional[str]} on
        a completed check (found/score reflect confidence exactly the
        way a real search would -- "found" true iff score >=
        confidence). template_crop is Step 2's own selected region (a
        base64 data URI an <img> tag can use directly -- see
        _encode_image_data_uri); live_crop is the SAME-shaped area
        cropped from wherever the best match was actually found on the
        live screen just now, so the person can visually compare what
        they selected against what the tool is currently seeing there
        -- shown regardless of score, including a low one, since even
        "here's what we compared it to and it plainly isn't the same
        thing" is itself useful, legible information, not noise to
        hide. live_crop is None specifically when nothing was found
        anywhere at all to crop from (OCR read zero text on the whole
        screen, say) -- a real, if rare, case the UI needs to word
        differently from "found it, but it doesn't look similar."

        Or {"ok": False, "error": "..."} for a real problem
        (tesseract missing for an OCR-mode test, a live capture
        failing, region/template data that doesn't make sense) -- kept
        as a completely separate shape from the found/not-found result
        so the UI can tell "this genuinely didn't match" apart from
        "the test itself couldn't run" and word the message accordingly.

        Does NOT hide this session's own Screen IR window before
        capturing (an earlier version did, briefly, automatically) --
        removed after real-world use found that unreliable. The
        person's own pre-test countdown (see screen_ir_window.html's
        own testMatchNow, which shows a CountdownOverlay before ever
        calling this) is what's meant to solve the same underlying
        problem instead: it gives them a real window of time to switch
        to -- and bring to the front of -- whatever they actually want
        tested, the same deliberate, person-driven way "delay before
        recording" already works, rather than this module trying to
        cleverly get itself out of the way on its own.

        primary_actions/fallback_actions/on_found/on_not_found/
        run_actions/stop_event -- opt-in support for ALSO replaying
        this step's own configured click/type/wait/key actions for
        real once detection finishes, not just testing detection in
        isolation the way this method always has (see this module's
        own _run_test_now_actions for the full "why" and the shared
        logic both this method and test_scroll_search_now lean on).
        run_actions defaults to False and every other new param
        defaults to a value that's a no-op when run_actions is False,
        so every EXISTING call site -- and every existing test -- keeps
        working completely unchanged. primary_actions/fallback_actions
        are plain dicts in the same shape screen_ir_window.html's own
        buildFinalAction already produces (i.e. already fully resolved
        -- primary_actions crop-relative, fallback_actions absolute --
        by the JS side before this is ever called; see
        ImageRecognitionAction.from_dict for the reconstruction).
        on_found/on_not_found are the same OUTCOME_CHOICES strings
        events.py defines. stop_event lets an in-flight action replay
        be cancelled the same way start_test_match_now's own Cancel
        button already cancels a scroll-search test -- harmless to
        leave None for the OLD (no run_actions) call shape, since
        nothing in that shape ever checks it.

        Adds "actions_ran"/"actions_error" to the returned dict ONLY
        when run_actions is True (see the end of this method) --
        deliberately not always-present, so an existing caller/test
        asserting the exact key set of a run_actions=False result
        never breaks over a new, always-empty key it never asked
        for."""
        from PIL import Image
        from . import player as _player

        capture = _capture_full_virtual_desktop_in_memory()
        if capture is None:
            return {"ok": False, "error": "Couldn't capture the current screen."}
        live_img, live_offset_x, live_offset_y = capture

        if mode == "ocr":
            tesseract_path = _ocr.find_tesseract()
            if tesseract_path is None:
                return {"ok": False,
                        "error": "tesseract isn't installed (or isn't on PATH) -- install it to test this "
                                 "step, or to actually use it during playback (this step needs it either way)."}
            if not target_text.strip():
                return {"ok": False, "error": "No target text to test yet."}
            try:
                match = _ocr.find_text_on_image(live_img, target_text, tesseract_path,
                                                 optimize_for_ui_text=optimize_ocr_for_ui_text)
            except Exception as e:
                return {"ok": False, "error": f"OCR failed: {e}"}
            score = match[4] if match is not None else 0.0

            # Step 2's own selected region -- the "what you selected"
            # side of the comparison. OCR has no template image of its
            # own the way image mode does (see below), so this crops
            # fresh here, same source-and-box logic run_ocr_on_region
            # already uses for the exact same region.
            template_crop = None
            try:
                source_path = Path(custom_image_path) if custom_image_path else self.frozen_png_path
                if source_path is not None:
                    x1, y1, x2, y2 = region
                    if custom_image_path:
                        box = (x1, y1, x2, y2)
                    else:
                        ox, oy = self.desktop_offset
                        box = (x1 - ox, y1 - oy, x2 - ox, y2 - oy)
                    with Image.open(source_path) as full_img:
                        template_crop = _encode_image_data_uri(full_img.crop(box).copy())
            except Exception:
                template_crop = None

            live_crop = None
            if match is not None:
                mx, my, mw, mh, _score = match
                try:
                    live_crop = _encode_image_data_uri(live_img.crop((mx, my, mx + mw, my + mh)).copy())
                except Exception:
                    live_crop = None

            # OCR has no scale-factor concept of its own (no template
            # image, no multi-scale search) -- see
            # _build_match_diagnosis's own docstring for why that
            # sentence is simply omitted rather than faked here.
            diagnosis = _build_match_diagnosis(score, None) if match is not None else None

            found = score >= confidence
            result = {"ok": True, "found": found, "score": score,
                      "template_crop": template_crop, "live_crop": live_crop,
                      "diagnosis": diagnosis}
            if run_actions:
                # match_xy is only knowable when OCR actually found
                # something to crop mx/my from above -- see this
                # method's own docstring on why a defensive (0, 0)
                # fallback still beats a crash here even though
                # run_primary should never be reachable with found True
                # but match somehow None.
                match_xy = (mx, my) if match is not None else None
                # OCR mode has no template of its own, but evt.region's
                # analog here -- the `region` param, the box the person
                # selected around the target text for THIS session --
                # is the same "size primary_actions' own x/y were
                # recorded against" reference player.py's own
                # _ocr_region_reference_width uses for real playback;
                # see player.py's own _match_scale_factor docstring for
                # the full "why this matters" (the same real, confirmed
                # bug this whole fix addresses).
                ocr_action_scale = 1.0
                if match is not None and region and len(region) == 4:
                    ocr_action_scale = _player._match_scale_factor(mw, region[2] - region[0])
                actions_ran, actions_error = _run_test_now_actions(
                    found, match_xy, primary_actions, fallback_actions,
                    on_found, on_not_found, run_actions, stop_event, scale=ocr_action_scale)
                result["actions_ran"] = actions_ran
                if actions_error:
                    result["actions_error"] = actions_error
            return result

        # mode == "image"
        source_path = Path(custom_image_path) if custom_image_path else self.frozen_png_path
        if source_path is None:
            return {"ok": False, "error": "Internal error: no frozen screenshot for this session."}
        try:
            x1, y1, x2, y2 = region
            if custom_image_path:
                box = (x1, y1, x2, y2)  # same "no desktop offset" reasoning as run_ocr_on_region
            else:
                ox, oy = self.desktop_offset
                box = (x1 - ox, y1 - oy, x2 - ox, y2 - oy)
            with Image.open(source_path) as full_img:
                template_img = full_img.crop(box).copy()
        except Exception as e:
            return {"ok": False, "error": f"Couldn't read the region/template: {e}"}
        if template_img.width < 1 or template_img.height < 1:
            return {"ok": False, "error": "The selected region is empty -- go back and select a real region first."}
        try:
            match = _player._match_template_multiscale(
                live_img, template_img, _player._effective_ir_match_scales(try_wide_dpi_range),
                grayscale=grayscale,
                rotation_angles=_player._effective_ir_rotation_angles(try_rotation_tolerance))
        except Exception as e:
            return {"ok": False, "error": f"Matching failed: {e}"}
        score = match[4] if match is not None else 0.0

        # ORB fallback -- "Test Now" is already a single, one-shot
        # check (no polling loop the way live playback has), so this
        # fits naturally as a direct "NCC didn't confidently succeed,
        # try ORB once" step, no separate bookkeeping needed to bound
        # it to one attempt the way _find_image_recognition_match's
        # own timeout loop needs. Only replaces match/score if ORB's
        # own score is BETTER than NCC's -- if NCC already did better
        # (even if still below confidence), that's the more
        # informative result to actually show the person testing.
        if try_feature_matching_fallback and score < confidence:
            try:
                orb_match = _player._match_orb_features(live_img, template_img, grayscale=grayscale)
            except Exception:
                orb_match = None
            if orb_match is not None and orb_match[4] > score:
                match = orb_match
                score = orb_match[4]

        # Edge-matching fallback -- same "one bounded extra attempt,
        # only replaces if it scores better" shape as ORB's own
        # immediately above, tried independently (both run if both are
        # enabled, targeting different failure modes -- see
        # events.py's own ImageRecognitionEvent.try_edge_matching_fallback
        # docstring).
        if try_edge_matching_fallback and score < confidence:
            try:
                edge_match = _player._match_template_edges(
                    live_img, template_img, _player._effective_ir_match_scales(try_wide_dpi_range),
                    rotation_angles=_player._effective_ir_rotation_angles(try_rotation_tolerance))
            except Exception:
                edge_match = None
            if edge_match is not None and edge_match[4] > score:
                match = edge_match
                score = edge_match[4]

        template_crop = _encode_image_data_uri(template_img)
        live_crop = None
        scale_factor = None
        if match is not None:
            mx, my, mw, mh, _score = match
            try:
                live_crop = _encode_image_data_uri(live_img.crop((mx, my, mx + mw, my + mh)).copy())
            except Exception:
                live_crop = None
            # Not returned by _match_template_multiscale itself (see
            # that function's own return value -- just top-left/width/
            # height/score, no scale) -- derived here instead by
            # comparing the matched width back to the ORIGINAL
            # template's own width, since matchTemplate's own scaling
            # is always uniform (both dimensions scale by the same
            # factor together), so either dimension alone is enough.
            if template_img.width > 0:
                scale_factor = mw / template_img.width

        diagnosis = _build_match_diagnosis(score, scale_factor) if match is not None else None

        found = score >= confidence
        result = {"ok": True, "found": found, "score": score,
                  "template_crop": template_crop, "live_crop": live_crop,
                  "diagnosis": diagnosis}
        if run_actions:
            # Same defensive "match could in principle be None even
            # though found is True" guard as the OCR branch above --
            # see this method's own docstring. scale_factor was already
            # derived, just above, from this exact match's own width vs
            # the template's native one -- for the same reason the OCR
            # branch above computes its own analog from region width --
            # reused as-is rather than recomputed a second time.
            match_xy = (mx, my) if match is not None else None
            actions_ran, actions_error = _run_test_now_actions(
                found, match_xy, primary_actions, fallback_actions,
                on_found, on_not_found, run_actions, stop_event,
                scale=scale_factor if scale_factor is not None else 1.0)
            result["actions_ran"] = actions_ran
            if actions_error:
                result["actions_error"] = actions_error
        return result

    def test_scroll_search_now(self, mode, region, confidence, target_text, custom_image_path,
                                scroll_point, scroll_directions, stop_event,
                                grayscale=False, optimize_ocr_for_ui_text=True,
                                try_wide_dpi_range=False, try_rotation_tolerance=False,
                                try_edge_matching_fallback=False, primary_actions=None,
                                fallback_actions=None, on_found="continue", on_not_found="continue",
                                run_actions=False):
        """The scroll-search counterpart to test_match_now above --
        called instead of it (see _test_match_now_worker's own
        dispatch) exactly when the step currently being configured in
        the wizard has a scroll_point set, i.e. "Scroll x/y until
        found" mode is active for it. Answers a DIFFERENT question
        than test_match_now's ordinary, one-shot check does: not "is
        the target visible right now, without touching anything", but
        "if I actually run this step's own real scroll-and-search
        sequence, right now, does it find the target" -- see this
        module's own feature request/docstring context for why a
        step that's specifically configured to scroll needed its own
        Test Now path rather than reusing the static one.

        THIN WRAPPER, NOT A REIMPLEMENTATION: the actual scrolling,
        per-tick checking, two-tier quick/full match gate, and
        backtrack-on-miss behavior are ALL still player.py's own
        _run_scroll_search and _build_scroll_search_image_check_fn,
        called here exactly as _run_image_recognition_event/
        _run_ocr_text_event call them during real playback -- see
        those functions' own docstrings for the full mechanism. This
        method's own job is just: (1) build the SAME shape of
        check_fn a real playback run would build, from whatever the
        wizard currently has filled in (even though none of it is
        saved to the task yet), (2) drive a real pynput mouse
        Controller the same way player.py's own play() does, (3) call
        _run_scroll_search once per configured direction (see below
        for why per-direction rather than one single call with the
        whole list) so this can report back WHICH direction actually
        found it, and (4) translate whatever comes back into the same
        {"ok"/"found"/"score"/...} result shape test_match_now already
        returns, so screen_ir_window.html's own applyTestNowResult can
        render either one without needing to know which path ran.

        Deliberately real, not simulated: scroll_point is moved the
        mouse to for real (see player.py's own _move_mouse) and
        mouse.scroll(...) is called for real on whatever's actually
        under the cursor at that point on the real desktop -- exactly
        the same characteristic real playback's own _run_scroll_search
        already has (it has no idea what window is under scroll_point
        either), so this sharing that behavior is CORRECT, not a bug
        to work around: a person testing a MIS-configured scroll point
        (one that lands on, say, this very wizard window instead of
        their target app) needs to see exactly that happen here, in
        the safety of "Test now", rather than discovering it for the
        first time when a real scheduled run silently scrolls the
        wrong window. screen_ir_window.html's own testMatchNow shows
        an explicit inline warning about this before ever calling
        start_test_match_now in scroll mode, and this session's own
        pre-test countdown (see _test_match_now_worker) gives the
        person real time to bring their actual target app to the
        front first -- same tools, same reasoning, as the ordinary
        (non-scroll) test already leans on.

        Calls _run_scroll_search ONCE PER CONFIGURED DIRECTION, IN
        THEIR OWN LIST ORDER, rather than a single call with the whole
        scroll_directions list at once (the way the real playback call
        sites do) -- purely a diagnostic-reporting concern, not a
        behavior change: _run_scroll_search itself has no way to say
        WHICH direction (of possibly several) actually produced its
        return value, since it just returns the match tuple or None.
        Splitting into one call per direction, stopping the instant one
        succeeds, lets this method know exactly which direction/how
        many ticks were needed -- useful diagnostic info a person
        validating their scroll-search setup genuinely wants (see this
        module's own feature request) -- while running through
        _run_scroll_search's own real tick loop, two-tier check, and
        backtrack step UNCHANGED for each individual direction it's
        given. The only difference from one combined call: scroll_point
        gets re-visited (a harmless, idempotent _move_mouse to the same
        coordinates) between directions instead of just once at the
        very start -- everything about the actual scrolling/checking
        cadence within each direction is bit-for-bit the same either
        way, since _run_scroll_search's own per-direction loop body
        doesn't know or care whether it's mid-way through a longer list
        or handling a length-1 list of its very own.

        Builds a temporary template PNG file for image mode (cropped
        from region/custom_image_path, same box math test_match_now's
        own image branch already uses) because
        _build_scroll_search_image_check_fn -- shared, UNCHANGED, with
        the real playback path -- takes a template PATH (it opens the
        file itself), not an in-memory image, exactly the way a real
        event's own evt.template field always names a real file on
        disk. This session's frozen screenshot/custom image is never
        itself a usable "template file" (it's the WHOLE screen/custom
        image, not just the selected region), so a real crop still has
        to be written out somewhere -- this temp file is deleted again
        in a finally block regardless of how the check turns out.

        OCR mode needs no such file -- _find_ocr_text_match text-
        searches the live screen directly, so its check_fn closes over
        target_text the same way _run_ocr_text_event's own identical
        scroll-search branch does, timeout/poll args pinned to (1, 1)
        for the exact same "single, cheap, one-shot-per-tick check, no
        retry loop of its own" reasoning that call site already uses.

        Returns the same overall shape test_match_now does, PLUS
        (only on a found result) "scroll_direction" (that direction's
        own string, e.g. "down") and "scroll_ticks" (how many forward
        scroll ticks ran in that direction before the match landed) --
        both omitted (left absent, not null, so a naive `if
        res.scroll_direction` on the JS side behaves the same as an
        ordinary test's result, which never has the key at all) when
        found is False, since there's no single direction to attribute
        a NOT-found result to (every configured direction was tried).
        Also unlike test_match_now's own not-found case, "score" is
        NOT included on a not-found result here -- see this method's
        own comment just above the final "not found" return for why
        no single meaningful "best score" exists along this path the
        way it always does for the ordinary, non-scrolling search.
        Every completed (ok=True) result also carries "scroll_search":
        True regardless of found/not-found -- an explicit, always-
        present tag test_match_now's own results never have, so
        screen_ir_window.html's own applyTestNowResult can tell "this
        came from the scroll-search path" apart from "this is an
        ordinary result that merely happens to be missing a field"
        without having to infer it from which OTHER keys are absent.

        primary_actions/fallback_actions/on_found/on_not_found/
        run_actions -- the exact same opt-in action-replay support
        test_match_now above has; see that method's own docstring for
        the full "why" and _run_test_now_actions for the shared logic
        both methods lean on (this method already takes stop_event as
        an existing positional param, reused as-is for cancelling an
        in-flight action replay too -- no second Event needed).
        Backward compatible the same way: every new param defaults to
        a no-op, so every existing call site/test is unaffected, and
        "actions_ran"/"actions_error" are only added to the returned
        dict when run_actions is True."""
        if not scroll_directions:
            return {"ok": False, "error": "No scroll directions configured to test."}
        scroll_cfgs = [ScrollDirectionConfig(**sd) for sd in scroll_directions]

        try:
            from pynput.mouse import Controller as MouseController
        except ImportError as e:
            return {"ok": False, "error": f"pynput is required to test scrolling: {e}"}
        mouse = MouseController()

        from . import player as _player
        from PIL import Image

        # Holds the EXACT capture (screen image + its own virtual-
        # desktop offset) that produced whichever match actually wins
        # this test, filled in by _remember_match_capture below the
        # instant player.py's own check_fn recognizes it -- see
        # _player._build_scroll_search_image_check_fn's own
        # on_match_capture docstring for the full "why": the live_crop
        # comparison built further down used to take a brand-new,
        # SEPARATE capture after _run_scroll_search had already
        # returned, and the real, non-trivial compute time multiscale/
        # OCR matching costs meant that second capture could genuinely
        # show a different, further-scrolled frame than the one the
        # score itself was actually computed from -- confirmed as a
        # real bug (reported with a screenshot: "very close match"
        # text next to a visibly different, partially-cropped picture).
        # A plain mutable list (not a bare variable) so the nested
        # closure below can assign into it without a `nonlocal`
        # declaration tying it to one specific enclosing scope.
        _last_match_capture = []

        def _remember_match_capture(screen_img, offset_x, offset_y):
            _last_match_capture[:] = [screen_img, offset_x, offset_y]

        tmp_template_path: Optional[Path] = None
        try:
            if mode == "ocr":
                tesseract_path = _ocr.find_tesseract()
                if tesseract_path is None:
                    return {"ok": False,
                            "error": "tesseract isn't installed (or isn't on PATH) -- install it to test "
                                     "this step, or to actually use it during playback (this step needs it "
                                     "either way)."}
                if not target_text.strip():
                    return {"ok": False, "error": "No target text to test yet."}

                # Same crop-the-selected-region logic as test_match_now's
                # own OCR branch -- the "what you selected" side of the
                # eventual comparison; OCR has no template file of its
                # own the way image mode does.
                template_crop = None
                try:
                    source_path = Path(custom_image_path) if custom_image_path else self.frozen_png_path
                    if source_path is not None:
                        x1, y1, x2, y2 = region
                        if custom_image_path:
                            box = (x1, y1, x2, y2)
                        else:
                            ox, oy = self.desktop_offset
                            box = (x1 - ox, y1 - oy, x2 - ox, y2 - oy)
                        with Image.open(source_path) as full_img:
                            template_crop = _encode_image_data_uri(full_img.crop(box).copy())
                except Exception:
                    template_crop = None

                # Same "pinned to (1, 1)" reasoning as
                # _run_ocr_text_event's own scroll-search branch (see
                # this method's own docstring) -- one cheap, direct
                # check per tick, no retry loop of check_fn's own.
                def image_or_ocr_check_fn():
                    return _player._find_ocr_text_match(
                        target_text, confidence, 1, 1, stop_event,
                        optimize_for_ui_text=optimize_ocr_for_ui_text,
                        on_match_capture=_remember_match_capture)
            else:
                source_path = Path(custom_image_path) if custom_image_path else self.frozen_png_path
                if source_path is None:
                    return {"ok": False, "error": "Internal error: no frozen screenshot for this session."}
                try:
                    x1, y1, x2, y2 = region
                    if custom_image_path:
                        box = (x1, y1, x2, y2)
                    else:
                        ox, oy = self.desktop_offset
                        box = (x1 - ox, y1 - oy, x2 - ox, y2 - oy)
                    with Image.open(source_path) as full_img:
                        template_img = full_img.crop(box).copy()
                except Exception as e:
                    return {"ok": False, "error": f"Couldn't read the region/template: {e}"}
                if template_img.width < 1 or template_img.height < 1:
                    return {"ok": False,
                            "error": "The selected region is empty -- go back and select a real region first."}
                template_crop = _encode_image_data_uri(template_img)

                tmp_fd, tmp_path_str = tempfile.mkstemp(suffix=".png")
                os.close(tmp_fd)
                tmp_template_path = Path(tmp_path_str)
                template_img.save(tmp_template_path)

                # SAME factory the real playback scroll-search branch
                # uses (_run_image_recognition_event) -- see that
                # function's own docstring for the two-tier quick/full
                # check and unconditional ORB fallback this builds.
                image_or_ocr_check_fn = _player._build_scroll_search_image_check_fn(
                    tmp_template_path, confidence, stop_event, grayscale=grayscale,
                    try_wide_dpi_range=try_wide_dpi_range, try_rotation_tolerance=try_rotation_tolerance,
                    try_edge_matching_fallback=try_edge_matching_fallback,
                    on_match_capture=_remember_match_capture)

            # See this method's own docstring for why _run_scroll_search
            # is called once PER direction (for the diagnostic "which
            # direction found it" info) rather than once with the whole
            # list -- the tick-counting wrapper below is purely local
            # bookkeeping around the REAL, unmodified check_fn; it never
            # changes what check_fn itself does or returns.
            match = None
            found_direction: Optional[str] = None
            found_ticks = 0
            for cfg in scroll_cfgs:
                if stop_event is not None and stop_event.is_set():
                    break
                ticks = {"n": 0}

                def counting_check_fn(_ticks=ticks, _inner=image_or_ocr_check_fn):
                    _ticks["n"] += 1
                    return _inner()

                match = _player._run_scroll_search(scroll_point, [cfg], mouse, counting_check_fn, stop_event)
                if match is not None:
                    found_direction = cfg.direction
                    found_ticks = ticks["n"]
                    break

            if match is None and stop_event is not None and stop_event.is_set():
                return {"ok": False, "error": "Test cancelled.", "cancelled": True}

            if match is None:
                # Unlike test_match_now's own not-found case, there's no
                # single "best score seen" to report here -- check_fn
                # along this path (both the OCR lambda and the image
                # two-tier closure) is a binary found/not-found gate at
                # `confidence`, never a running best-score tracker the
                # way the ordinary, non-scrolling search's own timeout
                # loop keeps. Reporting "no meaningful score" honestly
                # here beats fabricating one that would just be a random
                # snapshot of whatever the very LAST tick happened to see.
                not_found_result = {"ok": True, "found": False, "scroll_search": True,
                                    "template_crop": template_crop, "live_crop": None, "diagnosis": None}
                if run_actions:
                    actions_ran, actions_error = _run_test_now_actions(
                        False, None, primary_actions, fallback_actions,
                        on_found, on_not_found, run_actions, stop_event)
                    not_found_result["actions_ran"] = actions_ran
                    if actions_error:
                        not_found_result["actions_error"] = actions_error
                return not_found_result

            mx, my, mw, mh, score = match

            # Crop the "what's on screen right now, at the spot it was
            # actually found" comparison image from _last_match_capture
            # -- the EXACT same capture check_fn scored this match
            # against (see _remember_match_capture above and
            # _player._build_scroll_search_image_check_fn's own
            # on_match_capture docstring for why a later, separate
            # capture here was a real, confirmed bug). match's own
            # (mx, my) are already ABSOLUTE virtual-desktop coordinates
            # (see _run_scroll_search's own docstring/callers), so that
            # capture's own offset still has to be subtracted back out
            # before cropping -- unlike test_match_now's own live_crop
            # (which crops directly from the SAME capture the match
            # itself came from, already in that capture's own local
            # space), this one just gets that same guarantee via
            # _last_match_capture instead of automatically.
            #
            # Falls back to one fresh, separate capture ONLY if
            # _last_match_capture somehow never got filled in (should
            # not happen along any reachable path today -- see
            # on_match_capture's own docstring on when it fires -- but
            # showing a slightly-stale comparison is still better than
            # showing none at all if some future change ever left it
            # empty).
            live_crop = None
            if _last_match_capture:
                live_img, live_offset_x, live_offset_y = _last_match_capture
            else:
                capture = _capture_full_virtual_desktop_in_memory()
                live_img, live_offset_x, live_offset_y = capture if capture is not None else (None, 0, 0)
            if live_img is not None:
                try:
                    box = (mx - live_offset_x, my - live_offset_y,
                           mx - live_offset_x + mw, my - live_offset_y + mh)
                    live_crop = _encode_image_data_uri(live_img.crop(box).copy())
                except Exception:
                    live_crop = None

            scale_factor = None
            if mode != "ocr" and template_img.width > 0:
                scale_factor = mw / template_img.width
            diagnosis = _build_match_diagnosis(score, scale_factor if mode != "ocr" else None)

            found_result = {"ok": True, "found": True, "score": score, "scroll_search": True,
                            "template_crop": template_crop, "live_crop": live_crop,
                            "diagnosis": diagnosis, "scroll_direction": found_direction,
                            "scroll_ticks": found_ticks}
            if run_actions:
                # scale_factor above is None for OCR mode (no template/
                # scale-drift concept for the DIAGNOSIS text -- see
                # _build_match_diagnosis's own docstring), but the
                # action-replay correction below still needs SOME
                # reference for OCR: the same region-width comparison
                # test_match_now's own OCR branch uses (see that
                # branch's own comment) -- computed fresh here rather
                # than reusing `scale_factor` since that variable is
                # deliberately None for OCR for a completely different
                # (diagnosis-text) reason.
                if mode == "ocr":
                    action_scale = (_player._match_scale_factor(mw, region[2] - region[0])
                                     if region and len(region) == 4 else 1.0)
                else:
                    action_scale = scale_factor if scale_factor is not None else 1.0
                actions_ran, actions_error = _run_test_now_actions(
                    True, (mx, my), primary_actions, fallback_actions,
                    on_found, on_not_found, run_actions, stop_event, scale=action_scale)
                found_result["actions_ran"] = actions_ran
                if actions_error:
                    found_result["actions_error"] = actions_error
            return found_result
        except Exception as e:
            return {"ok": False, "error": f"Scroll-search test failed: {e}"}
        finally:
            # The one real side effect on disk this method has -- a
            # scratch crop of the template, never anything the person
            # ever sees a path to or needs to clean up themselves. See
            # this method's own docstring for why it has to exist at
            # all (_build_scroll_search_image_check_fn takes a file
            # path, not an in-memory image).
            if tmp_template_path is not None:
                try:
                    tmp_template_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def close_now(self):
        self.close_requested.set()
        return {"ok": True}

    def cancel(self):
        self.result = None
        self.done.set()
        return {"ok": True}


# Persistent Screen IR window + its js_api, shared across every call to
# open_screen_ir_window() for the whole app's lifetime -- see that
# function's own docstring for the full "why reuse instead of create/
# destroy each time" reasoning. None until the first Screen IR session
# of the process ever actually happens; never reset back to None once
# created (the window is hidden, not destroyed, between sessions).
# Not guarded by a lock: this app only ever runs one Screen IR session
# at a time by construction (see webui_app.py's own self._screen_ir_
# active guard against overlapping invocations), so these two module
# globals are never actually written from more than one thread at once
# in practice.
_screen_ir_window = None
_screen_ir_window_api = None

def open_screen_ir_window(timeout_seconds: float = 900.0, on_started=None,
                           on_finished=None, show_resume_reminder: bool = False,
                           resume_hotkey_display: str = "", mode: str = "image",
                           default_timeout_ms: int = 5000,
                           default_confidence: float = 0.85,
                           default_poll_interval_ms: int = 200) -> Optional[dict]:
    """Opens an ordinary, resizable, app-themed window (see
    webui/screen_ir_window.html) showing the frozen screenshot like an
    image viewer, replacing an earlier fullscreen-overlay design (see
    this module's own top-of-file docstring, "Screen coverage: why
    fullscreen=True, not explicit geometry", for the real, source-
    traced Windows DPI/WebView2 bugs that design kept running into).

    default_timeout_ms: this recording's own current global search-
    timeout setting (self._pending_screen_ir_timeout_ms/self._pending_
    ocr_timeout_ms in webui_app.py, depending on mode) -- purely so
    Step 4's own timeout-override field (see screen_ir_window.html's
    own #oc-timeout-input) can show the actual value it would be
    overriding, rather than an empty field with no indication of what
    "default" even means numerically right now.

    mode: "image" (default, produces an ImageRecognitionEvent -- see
    events.py) or "ocr" (produces an OcrTextEvent instead). One shared
    window/flow for both rather than a second persistent WebEngine-
    based window for OCR specifically -- seriously considered and
    deliberately rejected: a second such window would reintroduce the
    exact instability multiple simultaneous WebEngine-based windows
    caused before this function's own persistent-window redesign (see
    this module's own _screen_ir_window docstring), for the sake of
    two flows that already share the vast majority of their own UI
    (freeze, pan/zoom, region select, register click(s), a save-result
    confirmation screen) -- see screen_ir_window.html's own handling
    of this same parameter for the one real divergence between them
    (an OCR-only text-detect-and-confirm step between region select
    and action registration).

    This function REUSES one persistent window across every call for
    the whole app's lifetime (see _screen_ir_window/_screen_ir_window_
    api just below) -- hidden between sessions, shown again for the
    next one -- rather than creating and destroying a fresh window
    each time, which is what the earlier version of this function did.
    That change is not a nicety: destroying a WebEngine-based window
    while ANOTHER one (the main app window) is still alive was
    confirmed, live, to trigger a real Chromium/QtWebEngine crash
    ("Release of profile requested but WebEnginePage still not
    deleted") the moment a second Screen IR session tried to open
    shortly after the first one closed -- and confirmed NOT to be a
    timing issue fixable with a delay (tested up to a full 5 seconds
    before the second window's creation, with no change in outcome).
    Reusing one window instead of repeatedly creating/destroying one
    sidesteps the whole class of issue rather than trying to time
    around it.

    The three-phase state machine (full-image action capture, region
    select, zoomed-region action capture) lives inside the page itself
    -- see webui/screen_ir_window.html, whose own initScreenIRWindow
    now fully resets every session-scoped piece of state on each call
    (phase, registering, both action lists, the region, any in-
    progress move path, the confirmation screen) precisely because the
    page itself is no longer guaranteed to be freshly loaded -- nothing
    from a previous session may leak into the next one just because
    the underlying page never actually reloaded in between.

    Returns (on success):
        {
          "template_image": PIL.Image.Image,   # the cropped region, ready to save as-is
          "region": [x1, y1, x2, y2],            # absolute virtual-desktop coords
          "recorded_desktop_size": [w, h],       # full virtual desktop, all monitors
          "primary_actions": [...],              # crop-relative -- see ImageRecognitionAction
          "fallback_actions": [...],             # absolute virtual-desktop coords
        }
    or None if the user cancelled (Esc at any point) or the flow
    couldn't be started at all. timeout_seconds defaults generously
    high: a normal window has no realistic "stuck WebView2 init"
    failure mode the way the from-scratch overlay window did (see
    _wait_for_real_navigation, still used here for the same layer of
    protection regardless), and someone carefully zooming/panning to
    select a precise region may legitimately want real time to do it
    rather than a tight bound.

    on_finished: Optional[Callable[[dict], bool]] -- if given, called
    with the built result dict the MOMENT step 3's Save/Enter fires,
    BEFORE the window hides (not after this function returns, the way
    callers used to have to do their own save work). Should perform
    whatever real save the caller needs (writing the template PNG,
    splicing the event into a task) and return True/False for whether
    it actually succeeded. The window then shows a save-result
    confirmation screen -- green/success or red/failure, matching that
    return value -- with a live countdown, closing on its own once
    that reaches zero or immediately if the person clicks its Close
    button (or the window's own native close control) first. This
    exists for two real reasons, not just as a nicety: (1) the window
    used to close the INSTANT step 3 finished, before the actual save
    (which happens in webui_app.py, not here) had even been attempted
    -- if that save then failed, the person had no way to know, since
    the window reporting it was already gone; (2) auto-resuming a
    paused recording the moment this window closes means the very next
    stray mouse movement as the person moves back to their actual work
    can get swept into the real recording -- requiring a deliberate
    action (closing this confirmation screen, then pressing the pause/
    resume hotkey themselves) avoids that. If on_finished is None, the
    window hides immediately on finish, the same as before this
    parameter existed.

    show_resume_reminder: only meaningful when on_finished is given --
    adds a line to the confirmation screen reminding the person to
    resume their paused recording themselves, shown on BOTH a success
    AND a failure result -- a failed save still leaves the recording
    paused (see _run_screen_ir_worker's own comment on why: nothing
    was captured to blame the pause on undoing automatically, but
    nothing about a save FAILING makes it safe to silently resume
    either -- the person still stepped away to do this, and still
    needs to deliberately choose to continue). True for the live-
    Recording context (see webui_app.py's own _run_screen_ir_worker);
    False for Edit Task's own insertion flow (see
    _run_screen_ir_edit_worker), which never pauses a recording in the
    first place, so that reminder would be actively confusing there.

    resume_hotkey_display: the actual formatted hotkey (e.g.
    "Ctrl+Alt+Shift+B") shown inline in that reminder, so the person
    doesn't have to already remember it -- see
    _hotkeys.format_hotkey_for_display, which is what a caller should
    already be passing get_hotkey('record_pause_resume') through
    before handing it here. Empty string omits the parenthetical
    entirely rather than showing a blank "()"."""
    try:
        import webview
    except Exception:
        return None

    import tempfile
    try:
        from PIL import Image
    except Exception:
        return None

    tmp_dir = Path(tempfile.mkdtemp(prefix="memory_asst_screen_ir_"))
    tmp_png = tmp_dir / "frozen_desktop.png"

    def _cleanup_tmp():
        try:
            tmp_png.unlink(missing_ok=True)
            tmp_dir.rmdir()
        except Exception:
            pass

    global _last_capture_error
    _last_capture_error = None

    offset = _capture_full_virtual_desktop(tmp_png)
    if offset is None:
        offset = _capture_full_virtual_desktop_posix(tmp_png)
    if offset is None or not tmp_png.is_file():
        # Record WHY before returning. Without this the caller cannot
        # tell a failed capture from a deliberate cancel, so the whole
        # feature appeared to do nothing at all -- which is exactly how
        # this was reported: the hotkey fired, recording paused, and no
        # window ever appeared.
        if sys.platform.startswith("linux"):
            _last_capture_error = linux_capture_diagnosis()
        else:
            _last_capture_error = (
                "Couldn't capture the screen, so there was nothing to select "
                "from. Screen IR and OCR steps both need a screenshot to work.")
        _cleanup_tmp()
        return None
    offset_x, offset_y = offset

    try:
        with Image.open(tmp_png) as _img:
            desktop_w, desktop_h = _img.size
    except Exception:
        _cleanup_tmp()
        return None

    global _screen_ir_window, _screen_ir_window_api

    is_fresh_creation = _screen_ir_window is None

    # Built once, used by both branches below (reuse calls this BEFORE
    # window.show(); fresh creation calls it after, once navigation is
    # confirmed -- see each branch's own comment for why the ordering
    # differs between them).
    file_uri = tmp_png.as_uri()

    def _run_init_js(w):
        return _call_with_timeout(
            lambda: w.evaluate_js(
                f"initScreenIRWindow({file_uri!r}, {desktop_w}, {desktop_h}, "
                f"{offset_x}, {offset_y}, {mode!r}, {default_timeout_ms!r}, {default_confidence!r}, "
                f"{default_poll_interval_ms!r})"),
            timeout=3.0, default=_CALL_DID_NOT_COMPLETE)

    if is_fresh_creation:
        # First use for the whole app's lifetime -- create the
        # persistent window now. Every later call reuses this exact
        # window/api pair instead (see the else branch below).
        api = _ScreenIRApi()

        def _create():
            # maximized=True, but deliberately NOT on_top=True at the
            # same time -- confirmed as a real, known WinForms
            # conflict, not just theorized: setting a window topmost
            # and maximized SIMULTANEOUSLY at construction time can
            # silently lose the maximize (Windows computes the
            # maximized bounds against the window's insertion into the
            # topmost Z-order band at the same moment, and the two can
            # race). on_top is applied entirely AFTER creation instead
            # (see the re-assert further below) -- by then the window
            # is already maximized and stable, so toggling topmost
            # afterward doesn't fight it.
            #
            # No x=/y= given -- confirmed by reading pywebview's own
            # winforms.py source, that specific omission (not a manual
            # centering calculation of our own, which would risk the
            # same DPI-scale pitfall documented at the top of this
            # file) is what makes it fall through to WinForms' own
            # native FormStartPosition.CenterScreen, computed with the
            # correct per-window DPI scale WinForms already has on
            # hand -- the same trustworthy source this module's own
            # top-of-file docstring already leans on elsewhere, not
            # the unreliable webview.screens path. That centered
            # position becomes this window's own "restored" position:
            # what the person sees if they later un-maximize it.
            return webview.create_window(
                "memory_asst -- Screen IR",
                url=(_ASSETS_DIR / "screen_ir_window.html").as_uri(),
                js_api=api,
                width=1200, height=820,
                min_size=(760, 560),
                resizable=True, frameless=False, on_top=False, maximized=True,
                focus=True, confirm_close=False,
                background_color="#0d1420",
            )

        window = _call_with_timeout(_create, timeout=3.0, default=None)
        if window is None:
            _cleanup_tmp()
            return None
        if not _wait_for_real_navigation(window, "screen_ir_window.html"):
            # Never successfully usable even once -- destroying here
            # is fine (nothing to reuse), and this is still the very
            # FIRST WebEngine-based window this app has created beyond
            # the main one, so the destroy-while-another-is-alive crash
            # this whole redesign exists to avoid doesn't apply to
            # this specific, one-time failure path.
            _call_with_timeout(lambda: window.destroy(), timeout=3.0, default=None)
            _cleanup_tmp()
            return None
        _screen_ir_window = window
        _screen_ir_window_api = api
    else:
        # Reusing the persistent window -- see this function's own
        # docstring for why. It was hidden (not destroyed) at the end
        # of the previous session; bring it back and reset its own
        # js_api state before handing it a new screenshot.
        #
        # Deliberately just ONE call here (show()), not also
        # restore()+maximize() the way an earlier version of this did
        # -- confirmed as a real, not just theoretical, stability
        # concern after a live report of the reused window becoming
        # genuinely unresponsive (Windows' own "(Not Responding)"
        # state) shortly after reopening: hide()/show() are ordinary
        # visibility toggles, not state resets, so a window that was
        # maximized when hidden should already come back maximized on
        # its own -- the extra restore()/maximize() calls were pure
        # unverified risk (more cross-thread WinForms marshaling in
        # quick succession) for a state change that was very possibly
        # already a no-op.
        window = _screen_ir_window
        api = _screen_ir_window_api
        api.reset()
        # Confirmed real bug (reported: the PREVIOUS session's own
        # "Screen IR step saved" confirmation screen briefly flashing
        # on reopen, before this session's fresh screenshot replaces
        # it) -- window.show() used to run BEFORE the page's own JS
        # state got reset, so whatever the DOM last looked like (that
        # confirmation screen, if that's how the last session ended)
        # was genuinely on screen, visible, for the real span of time
        # between show() and the init call further below actually
        # completing. Every piece of data initScreenIRWindow needs is
        # already available at this point (the capture above already
        # ran) -- there's no reason not to reset the page FIRST and
        # only make it visible once it's actually showing the new
        # session's own content, so the person never sees stale state
        # at all, not even briefly. Unlike the fresh-creation branch
        # below, no _wait_for_real_navigation gate is needed here --
        # this window has been alive and loaded for a while already.
        init_ok = _run_init_js(window)
        if init_ok is _CALL_DID_NOT_COMPLETE:
            _cleanup_tmp()
            return None
        _call_with_timeout(lambda: window.show(), timeout=1.0, default=None)

    # Set regardless of which branch just ran (fresh creation or
    # reuse) -- run_ocr_on_region (OCR mode only) reads these to know
    # which frozen screenshot and offset to crop against for THIS
    # session specifically.
    api.frozen_png_path = tmp_png
    api.desktop_offset = (offset_x, offset_y)

    try:
        if on_started is not None:
            try:
                on_started(api)
            except Exception:
                pass
        # Grabs attention/front-most position -- Windows can be
        # reluctant to hand focus to a window a background process
        # just created or re-shown, even with focus=True already set
        # at creation time -- without this, the window can silently
        # open/reappear BEHIND whatever real app the person was using
        # when the hotkey fired, easy to miss entirely.
        #
        # Deliberately left ON afterward for the rest of this session
        # now, not switched back off part-way through the way an
        # earlier version of this did -- see this function's own
        # module-level docstring for why: every extra cross-thread
        # WinForms call in this sequence is unverified risk on real
        # Windows/WebView2, confirmed the hard way once already (the
        # destroy-while-another-window-is-alive crash this whole
        # persistent-window redesign exists to avoid). One fewer call
        # here, at the cost of the window staying topmost for its own
        # session instead of releasing that partway through, is a
        # trade worth making until there's a way to actually verify
        # the safer-looking version on real Windows.
        _call_with_timeout(lambda: setattr(window, "on_top", True), timeout=1.0, default=None)
        # Confirmed real bug (reported: pressing the Screen IR hotkey
        # for the very FIRST time in a session -- the fresh-creation
        # path below -- could bring the window up maximized but
        # sitting BEHIND whatever app already had focus, even though
        # on_top had just been set True immediately above; every LATER
        # activation of the same, now-reused window worked fine). The
        # one real difference between the two paths: reuse (the else
        # branch above) always calls window.show() to bring the
        # existing-but-hidden window back, while fresh creation never
        # does -- create_window() itself is trusted to already show
        # the window, so nothing here ever asked Windows to actually
        # activate it. A bare on_top=True only changes Z-order
        # (SetWindowPos with HWND_TOPMOST); it doesn't necessarily
        # transfer actual keyboard focus/foreground-activation the way
        # show() does, and Windows' own foreground-lock rules can make
        # that gap matter specifically for a window a background
        # process just spun up, before it's ever been shown once.
        # Explicitly calling show() here too -- a genuine no-op if the
        # window is already visible, since this backend already treats
        # it as a plain, idempotent visibility toggle elsewhere (see
        # the reuse branch's own comment) -- gives fresh creation the
        # exact same "actually ask the OS to activate this" nudge reuse
        # already gets, rather than relying solely on creation-time
        # focus=True plus a Z-order-only on_top flip.
        if is_fresh_creation:
            _call_with_timeout(lambda: window.show(), timeout=1.0, default=None)
        # Only actually needed on the fresh-creation path (a reused
        # window's page finished navigating long ago) -- skipped
        # entirely on reuse now, for the same "fewer cross-thread
        # calls" reasoning as above, not just as a speed nicety.
        if is_fresh_creation and not _wait_for_real_navigation(window, "screen_ir_window.html"):
            return None
        # Reuse already ran its own init call, above, BEFORE show() --
        # see that branch's own comment for why. Only fresh creation
        # still needs to run it here.
        if is_fresh_creation:
            init_ok = _run_init_js(window)
            if init_ok is _CALL_DID_NOT_COMPLETE:
                return None

        finished = api.done.wait(timeout=timeout_seconds)
        if not finished or api.result is None:
            return None

        # "capture" (see events.py's own CaptureTextEvent docstring)
        # branches off HERE, before any of the image/ocr-only result-
        # dict construction below even starts -- that dict directly
        # indexes api.result["primary_actions"]/["fallback_actions"],
        # neither of which _ScreenIRApi.finish_capture's own, much
        # simpler result dict has any reason to include (there's no
        # match to find, so no actions to run on a match -- see that
        # method's own docstring). No template/target_text to resolve
        # either -- straight to on_finished with just region/variable_
        # name/desktop_size.
        if api.result.get("actual_mode") == "capture":
            result = {
                "region": api.result["region"],
                "recorded_desktop_size": api.result["desktop_size"],
                "variable_name": api.result.get("variable_name", ""),
                "mode": "capture",
            }
            if on_finished is None:
                return result
            try:
                success = bool(on_finished(result))
            except Exception:
                success = False
            _call_with_timeout(
                lambda: window.evaluate_js(
                    f"showSaveResult({str(success).lower()}, {str(show_resume_reminder).lower()}, "
                    f"10, {resume_hotkey_display!r})"),
                timeout=2.0, default=None)
            api.close_requested.wait(timeout=13.0)
            return result

        region = api.result["region"]
        custom_image_path = api.result.get("custom_image_path")
        result = {
            "region": region,
            "recorded_desktop_size": api.result["desktop_size"],
            "region_mode": api.result.get("region_mode") or "pixels",
            "primary_actions": api.result["primary_actions"],
            "fallback_actions": api.result["fallback_actions"],
            # Step 7's own two plain delay fields (the final step,
            # both modes) -- see _ScreenIRApi.finish's own docstring
            # and events.py's own delay_before_ms/delay_after_ms
            # docstring for the full feature.
            "delay_before_ms": api.result.get("delay_before_ms", 0) or 0,
            "delay_after_ms": api.result.get("delay_after_ms", 0) or 0,
            # "Which occurrence" and "one more, gentler try" -- see
            # _ScreenIRApi.finish's own docstring and events.py's own
            # match_mode/match_index/relaxed_confidence_delta
            # docstrings.
            "match_mode": api.result.get("match_mode") or "best",
            "match_index": api.result.get("match_index") or 1,
            "relaxed_confidence_delta": api.result.get("relaxed_confidence_delta", 0.0) or 0.0,
            # Per-step confidence/poll_interval_ms overrides -- see
            # _ScreenIRApi.finish's own docstring. None (not 0/0.0) is
            # the real "not sent" sentinel here -- 0.0 confidence or
            # a 0ms poll interval would themselves be meaningless, so
            # there's no ambiguity in only falling back when this is
            # genuinely None, unlike match_index/relaxed_confidence_
            # delta above where 0/0.0 are real, valid values a naive
            # `or` would incorrectly treat as "missing".
            "confidence": api.result.get("confidence"),
            "poll_interval_ms": api.result.get("poll_interval_ms"),
            "extra_template_paths": api.result.get("extra_template_paths") or [],
            "grayscale": bool(api.result.get("grayscale")),
            # Step 4's own outcome-conditions menu, both modes -- see
            # _ScreenIRApi.finish's own docstring and events.py's
            # OUTCOME_CHOICES for the full menu/semantics.
            "on_found": api.result.get("on_found") or "continue",
            "on_not_found": api.result.get("on_not_found") or "continue",
            "outcome_timeout_ms": api.result.get("outcome_timeout_ms"),
            # See events.py's own ImageRecognitionEvent.template_source
            # docstring -- purely metadata, matching never reads it.
            "template_source": "custom_image" if custom_image_path else "screenshot",
            # "Scroll x/y until found", both modes -- see
            # _ScreenIRApi.finish's own scroll_point/scroll_directions
            # docstring.
            "scroll_point": api.result.get("scroll_point"),
            "scroll_directions": api.result.get("scroll_directions") or [],
            # The ACTUAL, final mode -- see _ScreenIRApi.finish's own
            # actual_mode docstring for the full "why not the `mode`
            # parameter this function itself was called with" reasoning.
            # webui_app.py's own on_finished callback reads THIS to
            # decide which save function to call, not the stale `mode`
            # parameter above (which is always "image" now, regardless
            # of what was actually chosen -- the wizard always opens
            # the same way; the real choice happens mid-wizard).
            "mode": api.result.get("actual_mode") or "image",
        }
        actual_mode = result["mode"]
        if actual_mode == "ocr":
            # No template PNG needed for OCR -- the target is a text
            # string (already resolved client-side, see
            # screen_ir_window.html's own finalizeAndSave), not an
            # image to save alongside the task.
            result["target_text"] = api.result.get("target_text", "")
        else:
            # A custom image (see _ScreenIRApi.finish's own
            # custom_image_path docstring) is cropped AS-IS, region
            # already in that image's own local pixel space with no
            # desktop offset to subtract -- unlike tmp_png (the frozen
            # desktop screenshot), which was never at the desktop's own
            # (0, 0) origin to begin with on a multi-monitor setup.
            if custom_image_path:
                crop_source, local_box = Path(custom_image_path), tuple(region)
            else:
                rx0, ry0, rx1, ry1 = region
                crop_source = tmp_png
                local_box = (rx0 - offset_x, ry0 - offset_y, rx1 - offset_x, ry1 - offset_y)
            try:
                with Image.open(crop_source) as full_img:
                    result["template_image"] = full_img.crop(local_box).copy()
            except Exception:
                return None

        if on_finished is None:
            return result

        # Real save happens HERE, while the window is still open --
        # see this function's own on_finished docstring for why that
        # matters (the old "close immediately, save afterward"
        # sequencing meant a save failure was invisible; this
        # confirmation screen is what makes it visible).
        try:
            success = bool(on_finished(result))
        except Exception:
            success = False
        _call_with_timeout(
            lambda: window.evaluate_js(
                f"showSaveResult({str(success).lower()}, {str(show_resume_reminder).lower()}, "
                f"10, {resume_hotkey_display!r})"),
            timeout=2.0, default=None)
        # Bounded wait for the confirmation screen's own close --
        # either its countdown reaching zero or the person clicking
        # Close (see close_requested's own docstring on _ScreenIRApi).
        # 13s (10s countdown + a small buffer) rather than something
        # open-ended: if the person instead uses the window's own
        # native close control (which now just hides it -- see
        # _screen_ir_window's own docstring on why this window is
        # never actually destroyed -- but close_requested is still
        # never set either way, since that control doesn't go through
        # close_now()), this bound is what keeps that case from
        # blocking this function (and the background thread it's
        # running on) any longer than necessary to notice.
        api.close_requested.wait(timeout=13.0)
        return result
    except Exception:
        return None
    finally:
        # HIDE, never destroy -- see this function's own docstring for
        # the full reasoning (a confirmed Chromium/QtWebEngine crash
        # when destroying one WebEngine-based window while another is
        # still alive). The window, and its own WebEngine renderer,
        # stay alive for the rest of the app's lifetime, reused by the
        # next Screen IR session instead of recreated.
        _call_with_timeout(lambda: window.hide(), timeout=2.0, default=None)
        _cleanup_tmp()


def capture_full_screenshot_preview_base64(max_dim: int = 320) -> Optional[str]:
    """A small PNG preview (base64) of the whole desktop right now, for
    the Screenshot special action's "Full screen" mode (item 1 of the
    screenshot-preview feature) -- there's no drag-to-select overlay
    for this mode (nothing to select), so this takes its own quick,
    separate capture instead of reusing select_screen_region's frozen
    image. Returns None on any failure (unsupported platform, no PIL,
    capture error) -- the frontend falls back to a plain "Full screen"
    placeholder graphic when this comes back empty, same fail-safe
    "degrade, don't block the insert" pattern as select_screen_region
    itself."""
    result = _capture_full_virtual_desktop_in_memory()
    if result is None:
        return None
    img, _offset_x, _offset_y = result
    try:
        import base64
        import io
        img = img.copy()
        img.thumbnail((max_dim, max_dim))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None


def select_screen_region(timeout_seconds: float = 120.0) -> Optional[dict]:
    """Freezes the screen (a real screenshot of the full virtual
    desktop, same capture path Screen IR uses -- see
    _capture_full_virtual_desktop/_capture_full_virtual_desktop_posix),
    then opens a full-screen, always-on-top overlay showing that frozen
    image for the user to drag a rectangle on, confirming with Enter
    (or cancelling with Escape) -- same freeze-then-select interaction
    Screen IR's own region-selection step uses, standalone here since
    the Screenshot special action doesn't need Screen IR's click-
    capture or zoom/crop steps.

    Blocks the calling thread (never the GUI thread -- see the module
    docstring) until one of those happens or timeout_seconds elapses.
    Returns {"x", "y", "width", "height"} in absolute physical virtual-
    desktop pixels (ready to hand straight to special_actions.py's
    screenshot region params), or None if cancelled/timed out/anything
    failed -- including a screenshot capture failure, which previously
    couldn't happen here (the old transparent-overlay version didn't
    need to freeze anything first) and is now handled the same
    fail-safe way every other failure in this function already is.

    Window creation and teardown both go through _call_with_timeout,
    same as CountdownOverlay -- see that helper's docstring for why a
    plain try/except isn't enough (pywebview calls to an unresponsive
    window's JS bridge block for ~20s internally rather than raising)."""
    try:
        import webview
    except Exception:
        return None

    import tempfile
    try:
        from PIL import Image
    except Exception:
        return None

    tmp_dir = Path(tempfile.mkdtemp(prefix="memory_asst_region_select_"))
    tmp_png = tmp_dir / "frozen_desktop.png"

    def _cleanup_tmp():
        try:
            tmp_png.unlink(missing_ok=True)
            tmp_dir.rmdir()
        except Exception:
            pass

    offset = _capture_full_virtual_desktop(tmp_png)
    if offset is None:
        offset = _capture_full_virtual_desktop_posix(tmp_png)
    if offset is None or not tmp_png.is_file():
        _cleanup_tmp()
        return None
    offset_x, offset_y = offset

    try:
        with Image.open(tmp_png) as _img:
            desktop_w, desktop_h = _img.size
        Image.open(tmp_png).verify()  # confirms it's a real, readable image before showing it (fresh handle, per PIL's own verify() contract)
    except Exception:
        _cleanup_tmp()
        return None

    def _region_preview_base64(x: int, y: int, width: int, height: int) -> Optional[str]:
        """A small PNG preview of exactly the region the user selected,
        cropped from the SAME frozen full-desktop capture used for the
        selection overlay itself (no second screenshot needed) -- see
        webui_app.py's insert_special_action for where this gets saved
        to disk as the Screenshot step's own preview thumbnail (item 1
        of the screenshot-preview feature). Returns None (never raises)
        on any failure -- a missing preview degrades to the existing
        "image missing" placeholder in Edit Task, not a broken insert."""
        try:
            with Image.open(tmp_png) as full_img:
                # x/y/width/height arrive in absolute virtual-desktop
                # pixels (see this function's own docstring); the
                # frozen image's own (0, 0) is offset_x/offset_y in
                # that same space (see _windows_virtual_screen_offset),
                # so the crop box needs the same offset subtracted.
                left = max(0, x - offset_x)
                top = max(0, y - offset_y)
                right = min(full_img.width, left + max(1, width))
                bottom = min(full_img.height, top + max(1, height))
                if right <= left or bottom <= top:
                    return None
                cropped = full_img.crop((left, top, right, bottom))
                cropped.thumbnail((320, 320))
                import io
                import base64
                buf = io.BytesIO()
                cropped.convert("RGB").save(buf, format="PNG")
                return base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return None

    api = _RegionSelectApi()

    def _create():
        # fullscreen=True -- see this module's own docstring ("Screen
        # coverage: why fullscreen=True, not explicit geometry") for
        # the full reasoning behind this choice. Screen IR's own
        # window (see open_screen_ir_window) no longer needs this --
        # it's an ordinary window now, not a freeze covering the real
        # screen -- but this one still is: the Screenshot special
        # action's region picker still needs to show (and let someone
        # select from) the actual live desktop underneath.
        return webview.create_window(
            "memory_asst region select",
            url=(_ASSETS_DIR / "overlay_screenshot_region_select.html").as_uri(),
            js_api=api,
            fullscreen=True,
            frameless=True, on_top=True, transparent=False,
            easy_drag=False, focus=True, resizable=False, shadow=False,
        )

    window = _call_with_timeout(_create, timeout=3.0, default=None)
    try:
        if window is None:
            return None
        # Re-asserting on_top right after creation is a cheap,
        # harmless nudge at real window-manager focus/z-order quirks
        # (Windows in particular can be reluctant to hand keyboard/
        # mouse focus to a window a background process just created,
        # even one marked topmost at creation time -- toggling the
        # property is a commonly used workaround for exactly that).
        _call_with_timeout(lambda: setattr(window, "on_top", True), timeout=1.0, default=None)
        # Confirms the page has genuinely finished navigating before
        # ever attempting evaluate_js -- see _wait_for_real_navigation's
        # own docstring for why this isn't just extra caution: calling
        # evaluate_js too early, before WebView2 finishes its own
        # asynchronous initialization, risks a genuine hang rather than
        # a clean failure on at least one real Windows configuration.
        if not _wait_for_real_navigation(window, "overlay_screenshot_region_select.html"):
            return None
        file_uri = tmp_png.as_uri()
        init_ok = _call_with_timeout(
            lambda: window.evaluate_js(f"initRegionSelect({file_uri!r}, {offset_x}, {offset_y})"),
            timeout=3.0, default=_CALL_DID_NOT_COMPLETE)
        if init_ok is _CALL_DID_NOT_COMPLETE:
            return None
        finished = api.done.wait(timeout=timeout_seconds)
        if not finished or api.result is None:
            return None
        preview = _region_preview_base64(
            api.result["x"], api.result["y"], api.result["width"], api.result["height"])
        if preview is not None:
            api.result["previewPngBase64"] = preview
        return api.result
    except Exception:
        return None
    finally:
        if window is not None:
            _call_with_timeout(lambda: window.destroy(), timeout=0.5, default=None)
        _cleanup_tmp()
