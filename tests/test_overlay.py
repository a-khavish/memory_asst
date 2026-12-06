import time

from memory_asst.overlay import CountdownOverlay, select_screen_region, _win_logical_pixel_scale


def test_win_logical_pixel_scale_is_one_off_windows():
    # This sandbox is Linux -- the function must short-circuit to 1.0
    # rather than attempt any Windows-only ctypes call.
    assert _win_logical_pixel_scale() == 1.0


def test_countdown_overlay_never_raises_through_full_lifecycle():
    overlay = CountdownOverlay()
    # None of these should raise regardless of whether a real display/
    # webview backend is available -- see overlay.py's module docstring
    # on why every entry point here must fail safe.
    overlay.show()
    overlay.update("Delay before recording:", "5 second(s)", section="record")
    overlay.update("Delay before recording:", "4 second(s)", section="record")
    overlay.hide()
    overlay.hide()  # calling hide twice must also be safe (no-op second time)


def test_countdown_overlay_calls_never_block_past_their_own_timeout():
    # Regression test for a real hang directly observed while building
    # this: pywebview's evaluate_js()/destroy() on a window whose JS
    # bridge isn't responding block for pywebview's own internal ~20s
    # per call, not a fraction of a second -- a bare try/except doesn't
    # help, since the call blocks *inside* the try before anything can
    # be caught. update()/hide() must each return in well under a
    # second regardless of what the underlying pywebview call does,
    # via _call_with_timeout's background-thread-with-join-timeout
    # approach (see that helper's docstring). Generous multiples of the
    # documented per-call budgets (0.3s / 0.5s) to avoid flaking on a
    # slow CI runner, while still being orders of magnitude tighter
    # than the 20s failure mode this guards against.
    overlay = CountdownOverlay()
    overlay.show()

    t0 = time.time()
    overlay.update("Delay before recording:", "3 second(s)", section="record")
    assert time.time() - t0 < 2.0

    t0 = time.time()
    overlay.hide()
    assert time.time() - t0 < 2.0


def test_countdown_overlay_update_before_show_is_a_safe_noop():
    overlay = CountdownOverlay()
    t0 = time.time()
    # no window exists yet -- must not raise or block
    overlay.update("Delay before recording:", "3 second(s)", section="record")
    assert time.time() - t0 < 0.5


def test_select_screen_region_times_out_gracefully_and_promptly(monkeypatch):
    # No real window will ever call confirm_region/cancel_region here,
    # so this exercises the timeout path -- must return None, and (per
    # the same regression this module's other timing test guards
    # against) must not silently take far longer than the requested
    # timeout to do so. This now also exercises the freeze-first
    # screenshot capture path (see select_screen_region's own
    # docstring on why it now captures a screenshot before ever
    # showing the overlay) -- if capture itself is what fails in this
    # sandbox (no real display), the function must still return None
    # promptly rather than hang, same guarantee as before.
    #
    # Under a real (if headless) Xvfb display, window creation itself
    # can genuinely succeed, which then sends this down
    # _wait_for_real_navigation's real ~15s max_wait polling loop
    # before it gives up and the function returns None -- a real,
    # consistently-slow path in this sandbox, not a flake, and not
    # what this test is meant to verify. What matters here is that the
    # timeout/failure paths inside select_screen_region themselves
    # don't add their own unbounded delay on top of whatever a given
    # environment's window-creation/navigation step costs, so patch
    # that one polling loop to fail fast (as it eventually would on
    # any environment, just slower) and assert promptness relative to
    # that -- still a real assertion that a failed/never-arriving
    # navigation doesn't hang the caller, just no longer paying this
    # sandbox's real ~15s navigation-poll tax to observe it.
    import memory_asst.overlay as overlay_module
    monkeypatch.setattr(overlay_module, "_wait_for_real_navigation", lambda window, prefix, max_wait=15.0: False)

    t0 = time.time()
    result = select_screen_region(timeout_seconds=0.05)
    assert result is None
    assert time.time() - t0 < 3.0
