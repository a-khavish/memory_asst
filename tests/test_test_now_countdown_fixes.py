"""
Tests for two real, user-reported "Test now" fixes:

1. A settle delay after the pre-test countdown window is hidden, and
   before the actual screen capture -- fixes a confirmed race where
   the countdown window's own pixels could still be visible in the
   capture (window.destroy() returning is not a guarantee the OS has
   actually finished removing it from the screen yet).
2. Minimizing the Screen IR editor window itself the instant "Test
   now" is clicked, so it can't itself end up in the eventual
   screenshot and the person doesn't have to minimize it by hand.

Both are timing/OS-window-manager concerns with no meaningful way to
exercise the REAL window behavior in a headless test environment --
these tests instead confirm the call ORDERING and PARAMETERS
overlay.py commits to, via mocks, which is what's actually verifiable
and correctness-relevant here.
"""

import threading

from memory_asst import overlay as overlay_module


def _make_screen_ir_api():
    api = overlay_module._ScreenIRApi.__new__(overlay_module._ScreenIRApi)
    api.result = None
    api.done = threading.Event()
    api.close_requested = threading.Event()
    api.frozen_png_path = None
    api.desktop_offset = (0, 0)
    return api


def test_post_countdown_settle_seconds_is_a_sane_positive_number():
    assert overlay_module._POST_COUNTDOWN_SETTLE_SECONDS > 0
    # Sanity bound -- catches an accidental typo (e.g. 50 instead of
    # 5) turning this into an unreasonable wait, without pinning the
    # exact value in case it's deliberately retuned later.
    assert overlay_module._POST_COUNTDOWN_SETTLE_SECONDS <= 30


class _FakeTestResultOverlay:
    def show(self, *a, **kw):
        pass


def test_test_match_now_worker_sleeps_after_hide_before_capturing(monkeypatch):
    """The settle sleep must happen strictly AFTER the countdown
    window is hidden and strictly BEFORE the actual match attempt --
    confirmed here by recording the order every relevant call
    actually happens in, not just that each one happens at all.

    Only the settle sleep itself is faked away (as a no-op, so this
    test doesn't actually wait out the real delay) -- every OTHER
    time.sleep call (the countdown loop's own per-tick 0.05s
    throttling) is left real. Faking every sleep call indiscriminately
    was tried first and broke this test in an interesting way: the
    countdown loop's `while time.monotonic() < end: time.sleep(0.05)`
    self-throttling depends on that sleep call actually costing real
    time -- turn it into a no-op and time.monotonic() alone can't
    advance, so the loop spins effectively forever (confirmed
    directly: it produced millions of recorded calls before ever
    reaching hide()) instead of the ~1 second it's meant to take."""
    calls = []
    real_sleep = overlay_module.time.sleep

    class _FakeCountdown:
        def __init__(self, *a, **kw):
            pass

        def show(self, closed_early=None):
            calls.append("show")
            return True

        def update(self, *a, **kw):
            calls.append("update")

        def hide(self):
            calls.append("hide")

    def _selective_fake_sleep(seconds):
        if seconds == overlay_module._POST_COUNTDOWN_SETTLE_SECONDS:
            calls.append(("settle_sleep", seconds))
        else:
            real_sleep(seconds)  # the countdown loop's own real per-tick throttling

    monkeypatch.setattr(overlay_module, "CountdownOverlay", _FakeCountdown)
    monkeypatch.setattr(overlay_module.time, "sleep", _selective_fake_sleep)
    monkeypatch.setattr(overlay_module, "_screen_ir_window", None)
    monkeypatch.setattr(overlay_module, "TestResultOverlay", _FakeTestResultOverlay)

    api = _make_screen_ir_api()
    monkeypatch.setattr(
        api, "test_match_now",
        lambda *a, **kw: calls.append("test_match_now") or {"ok": True, "found": True, "score": 0.9})

    api._test_match_now_worker(
        mode="image", region=[0, 0, 10, 10], confidence=0.85, target_text="",
        custom_image_path=None, countdown_seconds=1, result_auto_close_seconds=8)

    hide_idx = calls.index("hide")
    settle_idx = next(i for i, c in enumerate(calls) if isinstance(c, tuple) and c[0] == "settle_sleep")
    test_idx = calls.index("test_match_now")

    assert hide_idx < settle_idx < test_idx
    assert calls[settle_idx][1] == overlay_module._POST_COUNTDOWN_SETTLE_SECONDS


def test_test_match_now_worker_skips_settle_sleep_when_no_countdown_configured(monkeypatch):
    """countdown_seconds=0 -- no countdown window is ever shown at
    all, so there's nothing to settle after; the settle sleep must not
    run either (it would just be a pure, pointless delay)."""
    sleeps = []

    monkeypatch.setattr(overlay_module.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(overlay_module, "_screen_ir_window", None)
    monkeypatch.setattr(overlay_module, "TestResultOverlay", _FakeTestResultOverlay)

    api = _make_screen_ir_api()
    monkeypatch.setattr(api, "test_match_now", lambda *a, **kw: {"ok": True, "found": True, "score": 0.9})

    api._test_match_now_worker(
        mode="image", region=[0, 0, 10, 10], confidence=0.85, target_text="",
        custom_image_path=None, countdown_seconds=0, result_auto_close_seconds=8)

    assert overlay_module._POST_COUNTDOWN_SETTLE_SECONDS not in sleeps

def test_start_test_match_now_minimizes_screen_ir_window(monkeypatch):
    """Clicking "Test now" must minimize the Screen IR editor window
    itself, synchronously, before the background worker thread even
    starts -- not something that only happens later, after the
    countdown."""
    minimize_calls = []

    class _FakeWindow:
        def minimize(self):
            minimize_calls.append(1)

    monkeypatch.setattr(overlay_module, "_screen_ir_window", _FakeWindow())

    api = _make_screen_ir_api()
    # The worker itself is irrelevant to what this test checks (the
    # minimize() call happens synchronously in start_test_match_now,
    # BEFORE any thread is even spawned) -- stubbed out so the real
    # background thread it'd otherwise start has nothing slow/real to
    # do.
    monkeypatch.setattr(api, "_test_match_now_worker", lambda *a, **kw: None)

    result = api.start_test_match_now(
        mode="image", region=[0, 0, 10, 10], confidence=0.85, target_text="",
        custom_image_path=None, countdown_seconds=3, result_auto_close_seconds=8)

    assert result == {"ok": True}
    assert len(minimize_calls) == 1


def test_start_test_match_now_handles_no_screen_ir_window_gracefully(monkeypatch):
    """No Screen IR window exists yet (shouldn't happen in practice --
    "Test now" only exists inside that window -- but must never crash
    the whole flow if it somehow does)."""
    monkeypatch.setattr(overlay_module, "_screen_ir_window", None)

    api = _make_screen_ir_api()
    monkeypatch.setattr(api, "_test_match_now_worker", lambda *a, **kw: None)

    result = api.start_test_match_now(
        mode="image", region=[0, 0, 10, 10], confidence=0.85, target_text="",
        custom_image_path=None, countdown_seconds=3, result_auto_close_seconds=8)

    assert result == {"ok": True}


def test_start_test_match_now_minimize_failure_does_not_block_the_test(monkeypatch):
    """_call_with_timeout's own fail-safe behavior (see that
    function's own docstring) -- a window whose minimize() call
    hangs/raises must not prevent "Test now" from still running."""
    class _BadWindow:
        def minimize(self):
            raise RuntimeError("window backend not responding")

    monkeypatch.setattr(overlay_module, "_screen_ir_window", _BadWindow())

    api = _make_screen_ir_api()
    monkeypatch.setattr(api, "_test_match_now_worker", lambda *a, **kw: None)

    result = api.start_test_match_now(
        mode="image", region=[0, 0, 10, 10], confidence=0.85, target_text="",
        custom_image_path=None, countdown_seconds=3, result_auto_close_seconds=8)

    assert result == {"ok": True}
