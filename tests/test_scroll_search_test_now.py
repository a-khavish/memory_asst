"""
Tests for the "Test now" scroll-search feature: when a step being
configured in the Screen IR wizard has a scroll_point set (scroll-
search mode active), "Test now" must actually run the REAL scroll-
and-search sequence (player.py's own _run_scroll_search) instead of
the ordinary static, non-scrolling check -- see overlay.py's own
_ScreenIRApi.test_scroll_search_now docstring for the full feature.

These tests cover:
  1. _test_match_now_worker dispatches to test_scroll_search_now when
     scroll_point is set, and to the ordinary test_match_now when it
     isn't -- the ordinary path must be completely unaffected.
  2. test_scroll_search_now genuinely calls player.py's own real
     _run_scroll_search (not a reimplementation) -- confirmed both by
     a spy wrapping the real function, and by a true end-to-end
     integration test where a template only becomes matchable after
     a simulated scroll tick.
  3. The richer found-result reporting (which direction, how many
     ticks) and the not-found wording/shape (no fabricated score).
  4. cancel_test_now's stop-event wiring, both during the countdown
     and mid scroll-search.
"""

import shutil
import sys
import threading
import types

import pytest
from PIL import Image

from memory_asst import overlay as overlay_module


def _install_fake_pynput_isolated(monkeypatch):
    """Same fake pynput.mouse install every other scroll-search test
    in this suite already uses (see test_screen_ir.py's own identical
    helper) -- duplicated here rather than imported cross-file since
    test modules in this suite don't import fixtures from one another."""
    mouse_mod = types.ModuleType("pynput.mouse")

    class _FakeButton:
        left = "left"

    mouse_mod.Controller = lambda: _FakeMouseForScrollTest()
    mouse_mod.Button = _FakeButton

    pynput_mod = types.ModuleType("pynput")
    pynput_mod.mouse = mouse_mod

    monkeypatch.setitem(sys.modules, "pynput", pynput_mod)
    monkeypatch.setitem(sys.modules, "pynput.mouse", mouse_mod)


class _FakeMouseForScrollTest:
    def __init__(self):
        self.positions = []
        self.scrolls = []

    @property
    def position(self):
        return self.positions[-1] if self.positions else (0, 0)

    @position.setter
    def position(self, value):
        self.positions.append(tuple(value))

    def scroll(self, dx, dy):
        self.scrolls.append((dx, dy))


def _make_test_png(path, size=(40, 30), color=(255, 0, 0)):
    from PIL import Image
    img = Image.new("RGB", size, color)
    img.save(path)
    return path


def _make_api(tmp_path=None):
    api = overlay_module._ScreenIRApi()
    if tmp_path is not None:
        api.frozen_png_path = tmp_path / "frozen.png"
        _make_test_png(api.frozen_png_path, size=(200, 200), color=(10, 10, 10))
    api.desktop_offset = (0, 0)
    return api


# -- _test_match_now_worker: dispatch -------------------------------------

def test_worker_dispatches_to_scroll_search_when_scroll_point_set(monkeypatch, tmp_path):
    api = _make_api(tmp_path)
    calls = []
    monkeypatch.setattr(api, "test_scroll_search_now",
                         lambda *a, **kw: calls.append(("scroll", a, kw)) or {"ok": True, "found": True,
                                                                                "score": 0.9,
                                                                                "scroll_search": True,
                                                                                "scroll_direction": "down",
                                                                                "scroll_ticks": 2})
    monkeypatch.setattr(api, "test_match_now",
                         lambda *a, **kw: calls.append(("static", a, kw)) or {"ok": True, "found": True, "score": 0.9})
    monkeypatch.setattr(overlay_module, "TestResultOverlay", lambda: types.SimpleNamespace(show=lambda *a, **kw: None))
    monkeypatch.setattr(overlay_module, "_screen_ir_window", None)

    api._test_match_now_worker(
        "image", [0, 0, 10, 10], 0.85, "", None, 0, 8,
        scroll_point=[100, 200], scroll_directions=[{"direction": "down"}], stop_event=threading.Event())

    assert [c[0] for c in calls] == ["scroll"]  # ONLY the scroll-search path ran


def test_worker_dispatches_to_static_test_when_scroll_point_not_set(monkeypatch, tmp_path):
    """The ordinary, non-scroll path must be completely unaffected by
    this feature's addition -- confirmed here by asserting
    test_scroll_search_now is never even touched, and test_match_now
    receives exactly the same positional/keyword arguments it always
    did."""
    api = _make_api(tmp_path)
    calls = []
    monkeypatch.setattr(api, "test_scroll_search_now",
                         lambda *a, **kw: calls.append(("scroll", a, kw)) or {"ok": False, "error": "should not run"})
    monkeypatch.setattr(api, "test_match_now",
                         lambda *a, **kw: calls.append(("static", a, kw)) or {"ok": True, "found": False, "score": 0.1})
    monkeypatch.setattr(overlay_module, "TestResultOverlay", lambda: types.SimpleNamespace(show=lambda *a, **kw: None))
    monkeypatch.setattr(overlay_module, "_screen_ir_window", None)

    api._test_match_now_worker(
        "image", [0, 0, 10, 10], 0.85, "", None, 0, 8,
        scroll_point=None, scroll_directions=None, stop_event=threading.Event())

    assert [c[0] for c in calls] == ["static"]
    # Same call shape test_match_now always received -- no new args
    # silently threaded through onto the unrelated path.
    static_args, static_kwargs = calls[0][1], calls[0][2]
    assert static_args == ("image", [0, 0, 10, 10], 0.85, "", None)


def test_worker_cancelled_during_countdown_never_calls_either_test_method(monkeypatch, tmp_path):
    api = _make_api(tmp_path)
    calls = []
    monkeypatch.setattr(api, "test_scroll_search_now", lambda *a, **kw: calls.append("scroll"))
    monkeypatch.setattr(api, "test_match_now", lambda *a, **kw: calls.append("static"))
    shown = {}
    monkeypatch.setattr(overlay_module, "TestResultOverlay",
                         lambda: types.SimpleNamespace(show=lambda msg, ok, **kw: shown.update(msg=msg, ok=ok)))
    monkeypatch.setattr(overlay_module, "_screen_ir_window", None)

    class _FakeCountdown:
        def show(self, closed_early=None):
            pass

        def update(self, *a, **kw):
            pass

        def hide(self):
            pass
    monkeypatch.setattr(overlay_module, "CountdownOverlay", _FakeCountdown)

    stop_event = threading.Event()
    stop_event.set()  # already cancelled before the worker even starts ticking down
    api._test_match_now_worker(
        "image", [0, 0, 10, 10], 0.85, "", None, 3, 8,
        scroll_point=[1, 2], scroll_directions=[{"direction": "down"}], stop_event=stop_event)

    assert calls == []
    assert shown["ok"] is False
    assert "cancelled" in shown["msg"].lower()


# -- cancel_test_now --------------------------------------------------------

def test_cancel_test_now_sets_the_stop_event():
    api = overlay_module._ScreenIRApi()
    assert not api.test_now_stop_event.is_set()
    result = api.cancel_test_now()
    assert result == {"ok": True}
    assert api.test_now_stop_event.is_set()


def test_start_test_match_now_gives_each_run_a_fresh_stop_event(monkeypatch):
    """A stop event left set by a PREVIOUS cancelled run must never
    bleed into the next run -- start_test_match_now has to hand
    _test_match_now_worker a brand new Event every time."""
    api = overlay_module._ScreenIRApi()
    api.test_now_stop_event.set()  # simulate a previous cancelled run's leftover state
    monkeypatch.setattr(overlay_module, "_screen_ir_window", None)
    seen_events = []
    monkeypatch.setattr(api, "_test_match_now_worker",
                         lambda *a, **kw: seen_events.append(a[-1] if not kw.get("stop_event") else kw["stop_event"]))
    monkeypatch.setattr(threading, "Thread", lambda target, args, daemon: types.SimpleNamespace(start=lambda: target(*args)))

    api.start_test_match_now("image", [0, 0, 1, 1], 0.85)

    assert len(seen_events) == 1
    assert not seen_events[0].is_set()  # fresh, unset Event -- not the old, already-set one
    assert seen_events[0] is api.test_now_stop_event


# -- test_scroll_search_now: plumbing into the REAL _run_scroll_search ----

def test_scroll_search_now_calls_the_real_run_scroll_search_once_per_direction(monkeypatch, tmp_path):
    """Confirms this is a THIN WRAPPER, not a reimplementation: the
    actual player.py._run_scroll_search is called (spied on, not
    replaced), once per configured direction, in list order, with the
    scroll_point/mouse/stop_event this method was given."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module

    api = _make_api(tmp_path)
    # A distinctive checkerboard template with nothing resembling it
    # anywhere in the plain gray "live desktop" below -- a genuine,
    # reliable non-match, not a coincidental one from two solid colors
    # both happening to correlate.
    with Image.open(api.frozen_png_path) as im:
        im = im.convert("RGB")
        for x in range(10, 20):
            for y in range(10, 20):
                im.putpixel((x, y), (255, 0, 0) if (x + y) % 2 == 0 else (0, 255, 255))
        im.save(api.frozen_png_path)
    live_desktop_img = Image.new("RGB", (50, 50), (120, 120, 120))

    real_run_scroll_search = player_module._run_scroll_search
    spy_calls = []

    def _spy(scroll_point, scroll_directions, mouse, check_fn, stop_event):
        spy_calls.append((tuple(scroll_point), [c.direction for c in scroll_directions]))
        return real_run_scroll_search(scroll_point, scroll_directions, mouse, check_fn, stop_event)

    monkeypatch.setattr(player_module, "_run_scroll_search", _spy)
    monkeypatch.setattr(player_module, "_capture_live_desktop", lambda: (live_desktop_img.copy(), 0, 0))

    stop_event = threading.Event()
    result = api.test_scroll_search_now(
        "image", [10, 10, 20, 20], 0.9, "", None, [100, 100],
        [{"direction": "down", "duration_s": 0.01, "amount": 3, "interval_ms": 0},
         {"direction": "up", "duration_s": 0.01, "amount": 3, "interval_ms": 0}],
        stop_event)

    assert [c[1] for c in spy_calls] == [["down"], ["up"]]  # one real call per direction, in order
    assert all(c[0] == (100, 100) for c in spy_calls)  # same scroll_point every time
    assert result["ok"] is True
    assert result["found"] is False
    assert result["scroll_search"] is True
    assert "score" not in result  # no fabricated best-score for a not-found scroll-search result


def test_scroll_search_now_reports_direction_and_ticks_on_a_real_find(monkeypatch, tmp_path):
    """True end-to-end integration: a template that is NOT visible on
    the first simulated capture becomes visible starting from the
    second one (as if a scroll had just revealed it) -- proves the
    real per-tick check_fn/_run_scroll_search loop actually re-checks
    after each scroll, not just once up front."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from PIL import Image

    api = _make_api(tmp_path)
    # The "selected region" of the frozen screenshot -- a red square at
    # (10, 10)-(30, 30) -- this becomes the template test_scroll_search_now
    # crops out and searches for.
    Image.new("RGB", (200, 200), (10, 10, 10)).save(api.frozen_png_path)
    with Image.open(api.frozen_png_path) as im:
        im = im.convert("RGB")
        for x in range(10, 30):
            for y in range(10, 30):
                im.putpixel((x, y), (255, 0, 0))
        im.save(api.frozen_png_path)

    blank = Image.new("RGB", (200, 200), (10, 10, 10))
    found_img = Image.new("RGB", (200, 200), (10, 10, 10))
    for x in range(60, 80):
        for y in range(60, 80):
            found_img.putpixel((x, y), (255, 0, 0))

    capture_calls = {"n": 0}

    def _fake_capture():
        capture_calls["n"] += 1
        # First tick: nothing there yet. From the second tick on: the
        # target has scrolled into view.
        img = blank if capture_calls["n"] == 1 else found_img
        return img.copy(), 0, 0

    monkeypatch.setattr(player_module, "_capture_live_desktop", _fake_capture)
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (found_img.copy(), 0, 0))

    stop_event = threading.Event()
    result = api.test_scroll_search_now(
        "image", [10, 10, 30, 30], 0.9, "", None, [500, 500],
        [{"direction": "down", "duration_s": 5.0, "amount": 3, "interval_ms": 0}],
        stop_event)

    assert result["ok"] is True
    assert result["found"] is True
    assert result["scroll_search"] is True
    assert result["scroll_direction"] == "down"
    assert result["scroll_ticks"] >= 1
    assert result["score"] >= 0.9
    assert result["template_crop"] is not None
    assert result["live_crop"] is not None


def test_scroll_search_now_live_crop_is_the_exact_frame_that_was_scored_not_a_later_recapture(
        monkeypatch, tmp_path):
    """Regression test for a real, reported bug: the comparison shown
    for a scroll-search "Test now" result used to be built from a
    brand-new, SEPARATE screen capture taken AFTER _run_scroll_search
    had already returned -- not the capture check_fn actually scored
    the match against. Any on-screen movement between those two
    captures (residual scroll-inertia settling, a live-updating page,
    or simply the real, non-trivial compute time multiscale matching
    itself costs) meant the picture shown to the person could
    genuinely be a different, further-scrolled frame than the one the
    "very close match" text was actually judging -- exactly the
    "partial/offset picture next to a high-confidence result" symptom
    that was reported.

    This test makes _capture_live_desktop (what check_fn itself
    captures and scores against, on every tick) and
    _capture_full_virtual_desktop_in_memory (the OLD, separate,
    after-the-fact capture this method used to fall back to) return
    two DELIBERATELY DIFFERENT images, so a live_crop built from the
    wrong one is unambiguously detectable by pixel color alone --
    proving the fix actually reuses the scored frame rather than
    merely "usually agreeing with it" the way the pre-fix code
    coincidentally could in a static test."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module
    from PIL import Image
    np = __import__("numpy")

    def _textured_patch(seed):
        # SAME "flat background, one small RANDOM-TEXTURE patch"
        # approach test_screen_ir.py's own _textured_image_with_patch
        # establishes -- a flat/solid-colored patch is degenerate for
        # cv2's TM_CCOEFF_NORMED (its normalization divides by the
        # template's own standard deviation, and it reliably reports a
        # spurious, uniform 1.0 "match" everywhere for a zero-variance
        # template -- confirmed directly while writing this test, not
        # a theoretical concern). Real texture gives matchTemplate
        # something genuine to discriminate on, so a patch only scores
        # highly where its own exact pixels actually are.
        rng = np.random.default_rng(seed)
        return rng.integers(0, 256, size=(20, 20, 3), dtype=np.uint8)

    def _flat_frame_with_patch(patch_arr=None, box=None):
        img = Image.new("RGB", (200, 200), (10, 10, 10))
        if patch_arr is not None:
            arr = np.array(img)
            x0, y0 = box
            arr[y0:y0 + 20, x0:x0 + 20] = patch_arr
            img = Image.fromarray(arr)
        return img

    patch = _textured_patch(seed=42)

    api = _make_api(tmp_path)
    _flat_frame_with_patch(patch, (10, 10)).save(api.frozen_png_path)

    # The frame check_fn actually scores the match against -- the
    # SAME textured patch, at (60,60)-(80,80).
    scored_frame = _flat_frame_with_patch(patch, (60, 60))

    # A DIFFERENT, later frame -- the SAME patch, but moved well away
    # to (140,140)-(160,160), simulating the page having genuinely
    # scrolled further (or otherwise changed) by the time an old-style
    # separate, after-the-fact recapture would have run. Cropping this
    # frame at the coordinates the match was ACTUALLY found at (around
    # (60,60), from scored_frame) lands on plain background here, not
    # on the patch -- if that leak ever happens, the sampled pixel
    # below reads as flat background instead of the patch's own
    # top-left pixel.
    drifted_later_frame = _flat_frame_with_patch(patch, (140, 140))

    capture_calls = {"n": 0}

    def _fake_live_capture():
        capture_calls["n"] += 1
        # First tick: nothing there yet -- forces at least one real
        # scroll tick, same as the existing "reports direction and
        # ticks" test above, so this exercises the real per-tick loop,
        # not just a first-try match. From the second tick on: the
        # target is visible in the frame that gets SCORED.
        img = Image.new("RGB", (200, 200), (10, 10, 10)) if capture_calls["n"] == 1 else scored_frame
        return img.copy(), 0, 0

    monkeypatch.setattr(player_module, "_capture_live_desktop", _fake_live_capture)
    # The OLD code path's own separate capture -- still wired up (in
    # case _last_match_capture were ever somehow empty) but must NOT be
    # what live_crop actually gets built from here.
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (drifted_later_frame.copy(), 0, 0))

    stop_event = threading.Event()
    result = api.test_scroll_search_now(
        "image", [10, 10, 30, 30], 0.9, "", None, [500, 500],
        [{"direction": "down", "duration_s": 5.0, "amount": 3, "interval_ms": 0}],
        stop_event)

    assert result["ok"] is True
    assert result["found"] is True
    assert result["live_crop"] is not None

    # Decode the returned data-URI PNG and confirm it shows the textured
    # patch (the frame actually scored, cropped at the coordinates the
    # match was actually found at) -- NOT background, which is what
    # cropping the SAME coordinates out of the drifted, separately-
    # recaptured frame would show instead, since that frame's own patch
    # sits far away at (140,140)-(160,160).
    import base64
    import io
    header, b64_data = result["live_crop"].split(",", 1)
    live_crop_img = Image.open(io.BytesIO(base64.b64decode(b64_data))).convert("RGB")
    sampled = live_crop_img.getpixel((5, 5))  # well inside the cropped match region
    expected_pixel = tuple(int(v) for v in patch[5, 5])
    assert sampled == expected_pixel, (
        f"live_crop must come from the exact frame that was scored (the textured "
        f"patch at its real location), not a later, separately-recaptured frame "
        f"(which would show background here instead, since its own patch is "
        f"elsewhere) -- got {sampled}, expected {expected_pixel}")


def test_scroll_search_now_no_directions_configured_is_a_clear_error(tmp_path):
    api = _make_api(tmp_path)
    result = api.test_scroll_search_now(
        "image", [0, 0, 10, 10], 0.9, "", None, [1, 1], [], threading.Event())
    assert result["ok"] is False
    assert "no scroll directions" in result["error"].lower()


def test_scroll_search_now_cancelled_before_any_direction_reports_cancelled(monkeypatch, tmp_path):
    _install_fake_pynput_isolated(monkeypatch)
    api = _make_api(tmp_path)
    stop_event = threading.Event()
    stop_event.set()

    result = api.test_scroll_search_now(
        "image", [10, 10, 20, 20], 0.9, "", None, [1, 1],
        [{"direction": "down", "duration_s": 5.0, "amount": 3, "interval_ms": 0}],
        stop_event)

    assert result["ok"] is False
    assert result.get("cancelled") is True


def test_scroll_search_now_ocr_mode_builds_a_direct_check_fn(monkeypatch, tmp_path):
    """OCR mode has no template file of its own -- confirms this
    branch calls player.py's own _find_ocr_text_match directly (the
    same call _run_ocr_text_event's own scroll-search branch makes),
    rather than routing through the image-only
    _build_scroll_search_image_check_fn."""
    _install_fake_pynput_isolated(monkeypatch)
    from memory_asst import player as player_module

    api = _make_api(tmp_path)
    monkeypatch.setattr(overlay_module._ocr, "find_tesseract", lambda: "/usr/bin/tesseract")

    ocr_calls = []

    def _fake_find_ocr_text_match(target_text, confidence, timeout_ms, poll_interval_ms, stop_event,
                                   optimize_for_ui_text=True, **kw):
        ocr_calls.append((target_text, timeout_ms, poll_interval_ms))
        return (100, 100, 20, 10, 0.95)  # a match on the very first tick

    monkeypatch.setattr(player_module, "_find_ocr_text_match", _fake_find_ocr_text_match)
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (Image.new("RGB", (200, 200)), 0, 0))

    result = api.test_scroll_search_now(
        "ocr", [0, 0, 10, 10], 0.8, "Submit", None, [1, 1],
        [{"direction": "down", "duration_s": 5.0, "amount": 3, "interval_ms": 0}],
        threading.Event())

    assert result["ok"] is True
    assert result["found"] is True
    assert ocr_calls and ocr_calls[0][0] == "Submit"
    assert ocr_calls[0][1:] == (1, 1)  # pinned to (1, 1) -- one cheap check per tick, no retry loop of its own


@pytest.mark.skipif(
    shutil.which("tesseract") is None,
    reason="needs a real tesseract on PATH: without it the OCR path reports "
           "the missing engine before it ever reaches the target-text "
           "validation this test is checking",
)
def test_scroll_search_now_requires_target_text_for_ocr(tmp_path):
    api = _make_api(tmp_path)
    result = api.test_scroll_search_now(
        "ocr", [0, 0, 10, 10], 0.8, "   ", None, [1, 1],
        [{"direction": "down"}], threading.Event())
    assert result["ok"] is False
    assert "no target text" in result["error"].lower()
