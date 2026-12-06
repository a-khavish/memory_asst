import sys

from memory_asst import win32_input


def test_is_available_reflects_platform(monkeypatch):
    monkeypatch.setattr(win32_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "win32")
    assert win32_input.is_available() is True

    monkeypatch.setattr(win32_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux")
    assert win32_input.is_available() is False

    monkeypatch.setattr(win32_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert win32_input.is_available() is False


def test_is_available_caches_after_first_call(monkeypatch):
    monkeypatch.setattr(win32_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "win32")
    assert win32_input.is_available() is True
    # Changing sys.platform now must NOT change the answer -- it's
    # cached after the first real check (see is_available's own body).
    monkeypatch.setattr(sys, "platform", "linux")
    assert win32_input.is_available() is True


def test_set_mouse_position_returns_false_on_non_windows(monkeypatch):
    monkeypatch.setattr(win32_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux")
    assert win32_input.set_mouse_position(100, 200) is False


def test_set_mouse_position_returns_false_when_virtual_screen_unavailable(monkeypatch):
    """Even claiming to be Windows, this must fail soft (return False,
    never raise) if the virtual-screen lookup can't be done -- exactly
    what happens on every non-Windows platform today, since
    ctypes.windll doesn't exist there at all."""
    monkeypatch.setattr(win32_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(win32_input, "_virtual_screen_cache", None)
    monkeypatch.setattr(win32_input, "_get_virtual_screen", lambda: None)
    assert win32_input.set_mouse_position(100, 200) is False


# -- _normalize_absolute_coordinates -------------------------------------------
# The actual coordinate math -- tested directly, independent of any real
# Win32/ctypes call, since none of that exists to safely exercise outside
# real Windows.

def test_normalize_top_left_corner_maps_to_zero():
    # The virtual screen's own top-left corner (x == left, y == top)
    # gets no +1 nudge (see the function's own docstring: the nudge
    # only applies once the coordinate has actually moved past the
    # origin), so it normalizes to exactly (0, 0).
    nx, ny = win32_input._normalize_absolute_coordinates(
        x=0, y=0, left=0, top=0, width=1920, height=1080)
    assert (nx, ny) == (0, 0)


def test_normalize_bottom_right_corner_maps_near_max():
    nx, ny = win32_input._normalize_absolute_coordinates(
        x=1919, y=1079, left=0, top=0, width=1920, height=1080)
    # Within a hair of the full 0..65535 range, not clipped/wrapped.
    assert 65000 < nx <= 65535
    assert 65000 < ny <= 65535


def test_normalize_midpoint_maps_to_roughly_half():
    nx, ny = win32_input._normalize_absolute_coordinates(
        x=960, y=540, left=0, top=0, width=1920, height=1080)
    assert abs(nx - 32768) < 100
    assert abs(ny - 32768) < 100


def test_normalize_handles_negative_left_top_for_secondary_monitor():
    """A monitor positioned to the left of/above the primary one has
    negative coordinates in the virtual-screen space -- this must
    normalize correctly relative to the *virtual* origin, not assume
    (0, 0) is always the top-left of everything."""
    # A secondary monitor at x in [-1920, 0), with the virtual screen
    # spanning both it and a 1920x1080 primary monitor (total width
    # 3840).
    nx, ny = win32_input._normalize_absolute_coordinates(
        x=-960, y=540, left=-1920, top=0, width=3840, height=1080)
    # -960 is a quarter of the way across the 3840-wide virtual screen.
    assert abs(nx - 16384) < 100


def test_normalize_two_adjacent_pixels_produce_two_distinct_values():
    """Precision sanity check: two neighboring real pixels shouldn't
    collapse onto the exact same normalized coordinate on an ordinary
    screen size -- that would mean losing addressable pixels, which
    defeats the entire point of using absolute coordinates."""
    nx1, _ = win32_input._normalize_absolute_coordinates(
        x=500, y=500, left=0, top=0, width=1920, height=1080)
    nx2, _ = win32_input._normalize_absolute_coordinates(
        x=501, y=500, left=0, top=0, width=1920, height=1080)
    assert nx1 != nx2


def test_normalize_monotonic_across_the_full_width():
    """Normalized x must never decrease as real x increases -- a
    single inversion anywhere would mean the cursor could jump
    backwards for a forward-moving replay path."""
    prev = -1
    for x in range(0, 1920, 37):  # sampled, not exhaustive, for speed
        nx, _ = win32_input._normalize_absolute_coordinates(
            x=x, y=0, left=0, top=0, width=1920, height=1080)
        assert nx >= prev
        prev = nx


# -- window state: get_window_state_at / set_window_state ----------------------

def test_get_window_state_at_returns_none_on_non_windows(monkeypatch):
    monkeypatch.setattr(win32_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux")
    assert win32_input.get_window_state_at(100, 100) is None


def test_set_window_state_returns_none_on_non_windows(monkeypatch):
    monkeypatch.setattr(win32_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux")
    assert win32_input.set_window_state(100, 100, object()) is None


def test_get_window_state_at_never_raises_on_non_windows():
    for x, y in [(0, 0), (-100, -100), (99999, 99999)]:
        assert win32_input.get_window_state_at(x, y) is None


def test_set_window_state_never_raises_on_non_windows():
    for x, y in [(0, 0), (-100, -100), (99999, 99999)]:
        assert win32_input.set_window_state(x, y, object()) is None


def test_visual_state_name_maps_show_cmd_correctly():
    assert win32_input._visual_state_name(1) == "normal"    # SW_SHOWNORMAL
    assert win32_input._visual_state_name(2) == "minimized"  # SW_SHOWMINIMIZED
    assert win32_input._visual_state_name(3) == "maximized"  # SW_SHOWMAXIMIZED


def test_visual_state_name_defaults_to_normal_for_unknown_show_cmd():
    """Any other SW_* value (SW_SHOW, SW_SHOWNA, etc. -- visibility/
    activation nuances this project doesn't track as a distinct
    state) must fall back to "normal" rather than raising or
    returning something the rest of the system doesn't recognize."""
    assert win32_input._visual_state_name(0) == "normal"
    assert win32_input._visual_state_name(5) == "normal"
    assert win32_input._visual_state_name(99) == "normal"


def test_window_placement_structures_have_the_documented_win32_field_names():
    """Locks in the exact field names/order this code depends on --
    see Microsoft's own WINDOWPLACEMENT/MONITORINFO struct docs. A
    typo or renamed field here would silently produce a struct
    GetWindowPlacement/GetMonitorInfoW can't correctly fill (they'd
    just fail cleanly, per this module's own try/except -- but this
    test exists to catch the mistake immediately rather than only
    ever discover it via a real Windows run failing silently)."""
    import ctypes
    from ctypes import wintypes
    WINDOWPLACEMENT, MONITORINFO = win32_input._make_window_state_structures(ctypes, wintypes)

    wp_fields = [f[0] for f in WINDOWPLACEMENT._fields_]
    assert wp_fields == ["length", "flags", "showCmd",
                          "ptMinPosition", "ptMaxPosition", "rcNormalPosition"]

    mi_fields = [f[0] for f in MONITORINFO._fields_]
    assert mi_fields == ["cbSize", "rcMonitor", "rcWork", "dwFlags"]


def test_window_placement_structure_is_instantiable_and_assignable():
    """A basic sanity check independent of any real Windows call --
    confirms the struct definitions themselves are well-formed ctypes
    structures (correct field types, no layout errors) that can
    actually hold values, which is the one thing about them safely
    verifiable without a real Windows machine."""
    import ctypes
    from ctypes import wintypes
    WINDOWPLACEMENT, _MONITORINFO = win32_input._make_window_state_structures(ctypes, wintypes)
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    wp.showCmd = 3
    wp.rcNormalPosition.left = 10
    wp.rcNormalPosition.top = 20
    wp.rcNormalPosition.right = 810
    wp.rcNormalPosition.bottom = 620
    assert wp.showCmd == 3
    assert wp.rcNormalPosition.right - wp.rcNormalPosition.left == 800
