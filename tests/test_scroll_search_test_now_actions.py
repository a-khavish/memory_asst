"""
Tests for "Test now"'s opt-in "also perform this step's configured
click/keyboard actions for real" support (run_actions=True) -- see
overlay.py's own _run_test_now_actions docstring for the full feature.

Strictly opt-in and off by default: run_actions=False (the default)
must NEVER touch mouse/keyboard, even when primary_actions/
fallback_actions are passed in -- confirmed directly here by making
pynput's own Controller constructors raise if ever instantiated.

When run_actions=True, the actual action replay is delegated to
player.Player._run_image_recognition_action -- confirmed here by
monkeypatching THAT method to record (action, offset_x, offset_y)
tuples rather than reimplementing a second fake mouse/keyboard layer,
since that method already has its own dedicated test coverage
elsewhere; this suite's job is only to confirm _run_test_now_actions
picks the right list/offset/outcome, not to re-prove the replay itself
works.
"""

import sys
import threading
import types

from memory_asst import overlay as overlay_module
from memory_asst import player as player_module

from tests.test_scroll_search_test_now import _install_fake_pynput_isolated, _make_api


def _install_fake_pynput_keyboard_too(monkeypatch):
    """_install_fake_pynput_isolated (imported above) only fakes
    pynput.mouse -- this module's own action-replay path also touches
    pynput.keyboard (see _run_test_now_actions), so this adds a fake
    keyboard.Controller alongside it, in the same isolated-module
    style."""
    _install_fake_pynput_isolated(monkeypatch)
    keyboard_mod = types.ModuleType("pynput.keyboard")
    keyboard_mod.Controller = lambda: types.SimpleNamespace(
        type=lambda *_a, **_kw: None, press=lambda *_a, **_kw: None, release=lambda *_a, **_kw: None)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", keyboard_mod)
    pynput_mod = sys.modules["pynput"]
    pynput_mod.keyboard = keyboard_mod


def _install_pynput_that_raises_if_touched(monkeypatch):
    """The opposite of the two helpers above -- proves run_actions=False
    never even constructs a mouse/keyboard controller, by making both
    constructors blow up the instant they're called."""
    def _boom(*_a, **_kw):
        raise AssertionError("pynput Controller should never be instantiated when run_actions=False")

    mouse_mod = types.ModuleType("pynput.mouse")
    mouse_mod.Controller = _boom

    class _FakeButton:
        left = "left"
    mouse_mod.Button = _FakeButton

    keyboard_mod = types.ModuleType("pynput.keyboard")
    keyboard_mod.Controller = _boom

    pynput_mod = types.ModuleType("pynput")
    pynput_mod.mouse = mouse_mod
    pynput_mod.keyboard = keyboard_mod

    monkeypatch.setitem(sys.modules, "pynput", pynput_mod)
    monkeypatch.setitem(sys.modules, "pynput.mouse", mouse_mod)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", keyboard_mod)


def _click_action(order=0, x=5, y=7, action_id="a1"):
    return {"order": order, "kind": "click", "button": "left", "x": x, "y": y, "action_id": action_id}


def _make_matching_image_api(tmp_path):
    """A test_match_now-ready api whose frozen template is IDENTICAL to
    the live capture (see below) -- a deliberate, trivial "always
    found" setup, since these tests care about what happens AROUND the
    match (which action list runs, at what offset), not about matching
    fidelity itself (already covered elsewhere).

    Deliberately a CHECKERBOARD pattern, not a solid color -- a
    uniform/flat template has zero variance, which makes normalized
    cross-correlation (cv2.matchTemplate's own TM_CCOEFF_NORMED)
    degenerate: it can score a perfect 1.0 match against ANY equally
    flat region, including plain background far from where the real
    target actually is, which would make this test's own offset
    assertions meaningless (confirmed directly while writing this
    test -- a solid-red template/target matched at (0, 0) instead of
    the real (60, 60))."""
    from PIL import Image
    api = _make_api(tmp_path)
    with Image.open(api.frozen_png_path) as im:
        im = im.convert("RGB")
        for x in range(10, 30):
            for y in range(10, 30):
                im.putpixel((x, y), (255, 0, 0) if (x + y) % 2 == 0 else (0, 255, 255))
        im.save(api.frozen_png_path)

    live_img = Image.new("RGB", (200, 200), (10, 10, 10))
    for x in range(60, 80):
        for y in range(60, 80):
            live_img.putpixel((x, y), (255, 0, 0) if (x + y) % 2 == 0 else (0, 255, 255))

    return api, live_img


# -- opt-in default is safe --------------------------------------------------

def test_run_actions_false_never_touches_pynput_even_with_actions_configured(monkeypatch, tmp_path):
    _install_pynput_that_raises_if_touched(monkeypatch)
    api, live_img = _make_matching_image_api(tmp_path)
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (live_img.copy(), 0, 0))

    result = api.test_match_now(
        "image", [10, 10, 30, 30], 0.9,
        primary_actions=[_click_action()], fallback_actions=[_click_action()],
        run_actions=False)

    assert result["ok"] is True
    assert result["found"] is True
    # No new keys at all when run_actions is False -- see this
    # method's own docstring on why this is deliberate, not an
    # oversight (an existing caller must never see a surprise key).
    assert "actions_ran" not in result
    assert "actions_error" not in result


# -- run_actions=True: primary/fallback selection and offsets --------------

def test_run_actions_true_found_continue_runs_primary_actions_at_match_position(monkeypatch, tmp_path):
    _install_fake_pynput_keyboard_too(monkeypatch)
    api, live_img = _make_matching_image_api(tmp_path)
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (live_img.copy(), 0, 0))

    recorded = []
    monkeypatch.setattr(
        player_module.Player, "_run_image_recognition_action",
        lambda self, action, offset_x, offset_y, mouse, keyboard, stop_event, scale=1.0:
            recorded.append((action.order, offset_x, offset_y)))

    primary = [_click_action(order=1, action_id="second"), _click_action(order=0, action_id="first")]
    result = api.test_match_now(
        "image", [10, 10, 30, 30], 0.9,
        primary_actions=primary, fallback_actions=[_click_action(action_id="should-not-run")],
        on_found="continue", on_not_found="continue", run_actions=True)

    assert result["ok"] is True and result["found"] is True
    # Ran in `order`, not list order -- "first" (order 0) before
    # "second" (order 1) even though it appears second in the list.
    assert [r[0] for r in recorded] == [0, 1]
    # Offset is the match's own live position, not (0, 0) -- fallback's
    # own convention.
    assert all((r[1], r[2]) == (60, 60) for r in recorded)
    assert result["actions_ran"] == ["click (left)", "click (left)"]
    assert "actions_error" not in result


def test_run_actions_true_not_found_runs_fallback_actions_at_zero_offset(monkeypatch, tmp_path):
    _install_fake_pynput_keyboard_too(monkeypatch)
    api = _make_api(tmp_path)
    # A distinctive checkerboard template with nothing resembling it in
    # the plain solid-color "live desktop" below -- a genuine, reliable
    # non-match.
    from PIL import Image
    with Image.open(api.frozen_png_path) as im:
        im = im.convert("RGB")
        for x in range(10, 20):
            for y in range(10, 20):
                im.putpixel((x, y), (255, 0, 0) if (x + y) % 2 == 0 else (0, 255, 255))
        im.save(api.frozen_png_path)
    live_img = Image.new("RGB", (50, 50), (120, 120, 120))
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (live_img.copy(), 0, 0))

    recorded = []
    monkeypatch.setattr(
        player_module.Player, "_run_image_recognition_action",
        lambda self, action, offset_x, offset_y, mouse, keyboard, stop_event, scale=1.0:
            recorded.append((action.order, offset_x, offset_y)))

    result = api.test_match_now(
        "image", [10, 10, 20, 20], 0.9,
        primary_actions=[_click_action(action_id="should-not-run")],
        fallback_actions=[_click_action(order=0, action_id="fb")],
        on_found="continue", on_not_found="continue", run_actions=True)

    assert result["ok"] is True and result["found"] is False
    assert recorded == [(0, 0, 0)]  # fallback actions -- already-absolute, so (0, 0) offset
    assert result["actions_ran"] == ["click (left)"]


# -- outcome-choice resolution ----------------------------------------------

def test_on_found_skip_runs_no_primary_actions(monkeypatch, tmp_path):
    _install_fake_pynput_keyboard_too(monkeypatch)
    api, live_img = _make_matching_image_api(tmp_path)
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (live_img.copy(), 0, 0))

    recorded = []
    monkeypatch.setattr(
        player_module.Player, "_run_image_recognition_action",
        lambda self, action, offset_x, offset_y, mouse, keyboard, stop_event: recorded.append(action.order))

    result = api.test_match_now(
        "image", [10, 10, 30, 30], 0.9,
        primary_actions=[_click_action()], fallback_actions=[],
        on_found="skip", on_not_found="continue", run_actions=True)

    assert result["found"] is True
    assert recorded == []
    assert len(result["actions_ran"]) == 1
    assert "no actions" in result["actions_ran"][0].lower() or "skip" in result["actions_ran"][0].lower()


def test_on_found_stop_fail_is_caught_not_raised(monkeypatch, tmp_path):
    """A _StopPlaybackSignal from _resolve_outcome_action must be
    caught inside _run_test_now_actions, not propagated out of
    test_match_now -- a single "test now" run has no larger task to
    stop the way real playback does."""
    _install_fake_pynput_keyboard_too(monkeypatch)
    api, live_img = _make_matching_image_api(tmp_path)
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (live_img.copy(), 0, 0))

    recorded = []
    monkeypatch.setattr(
        player_module.Player, "_run_image_recognition_action",
        lambda self, action, offset_x, offset_y, mouse, keyboard, stop_event: recorded.append(action.order))

    result = api.test_match_now(
        "image", [10, 10, 30, 30], 0.9,
        primary_actions=[_click_action()], fallback_actions=[],
        on_found="stop_fail", on_not_found="continue", run_actions=True)

    # The test itself still completes normally.
    assert result["ok"] is True
    assert result["found"] is True
    assert recorded == []
    assert len(result["actions_ran"]) == 1
    assert "stop" in result["actions_ran"][0].lower()


# -- cancellation -------------------------------------------------------

def test_stop_event_set_mid_sequence_stops_remaining_actions(monkeypatch, tmp_path):
    _install_fake_pynput_keyboard_too(monkeypatch)
    api, live_img = _make_matching_image_api(tmp_path)
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (live_img.copy(), 0, 0))

    stop_event = threading.Event()
    recorded = []

    def _fake_run_action(self, action, offset_x, offset_y, mouse, keyboard, stop_event_arg, scale=1.0):
        recorded.append(action.order)
        if action.order == 0:
            stop_event.set()  # simulate the first action itself triggering a cancel

    monkeypatch.setattr(player_module.Player, "_run_image_recognition_action", _fake_run_action)

    primary = [_click_action(order=0, action_id="one"), _click_action(order=1, action_id="two"),
               _click_action(order=2, action_id="three")]
    result = api.test_match_now(
        "image", [10, 10, 30, 30], 0.9,
        primary_actions=primary, fallback_actions=[],
        on_found="continue", on_not_found="continue", run_actions=True, stop_event=stop_event)

    assert recorded == [0]  # only the first action ran -- the rest were skipped
    assert result["actions_ran"] == ["click (left)", "(cancelled)"]


# -- backward compatibility --------------------------------------------------

def test_backward_compatible_call_shape_unaffected(monkeypatch, tmp_path):
    """An existing call with none of the new kwargs (the shape every
    pre-existing test/call site already uses) must return the exact
    same key set it always did -- no surprise always-present
    "actions_ran"/"actions_error" keys leaking in."""
    api, live_img = _make_matching_image_api(tmp_path)
    monkeypatch.setattr(overlay_module, "_capture_full_virtual_desktop_in_memory",
                         lambda: (live_img.copy(), 0, 0))

    result = api.test_match_now("image", [10, 10, 30, 30], 0.9)

    assert set(result.keys()) == {"ok", "found", "score", "template_crop", "live_crop", "diagnosis"}
