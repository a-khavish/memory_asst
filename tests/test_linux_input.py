import sys

from memory_asst import linux_input


def test_is_available_reflects_platform(monkeypatch):
    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux")
    assert linux_input.is_available() is True

    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "win32")
    assert linux_input.is_available() is False

    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert linux_input.is_available() is False


def test_is_available_true_for_linux_variants(monkeypatch):
    """sys.platform is 'linux' on modern Python, but this should be
    robust to any 'linux*'-prefixed value, matching the same
    startswith() convention used elsewhere in this codebase (see
    autostart.py's own is_available())."""
    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux2")  # old Python 2 convention
    assert linux_input.is_available() is True


def test_focus_window_at_returns_none_on_non_linux(monkeypatch):
    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "win32")
    assert linux_input.focus_window_at(100, 200) is None


def test_focus_window_at_returns_none_when_no_display(monkeypatch):
    """No X server reachable (e.g. a headless CI box with no Xvfb at
    all) must fail soft, never raise."""
    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(linux_input, "_display", None)
    monkeypatch.setattr(linux_input, "_get_display", lambda: None)
    assert linux_input.focus_window_at(100, 200) is None


def test_window_at_point_returns_none_without_ewmh_properties():
    """A window manager with no EWMH support at all (or no window
    manager running) means neither _NET_CLIENT_LIST_STACKING nor
    _NET_CLIENT_LIST exists -- must return None, not raise."""
    class _FakeProp:
        value = None

    class _FakeRoot:
        def get_full_property(self, atom, prop_type):
            return _FakeProp()

    class _FakeScreen:
        root = _FakeRoot()

    class _FakeDisplay:
        def screen(self):
            return _FakeScreen()

        def intern_atom(self, name):
            return name

    result = linux_input._window_at_point(_FakeDisplay(), 100, 100)
    assert result is None


# -- window state: get_window_state_at / set_window_state ----------------------

def test_get_window_state_at_returns_none_on_non_linux(monkeypatch):
    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "win32")
    assert linux_input.get_window_state_at(100, 100) is None


def test_set_window_state_returns_none_on_non_linux(monkeypatch):
    from memory_asst.events import WindowState
    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "win32")
    assert linux_input.set_window_state(100, 100, WindowState()) is None


def test_get_window_state_at_returns_none_when_no_display(monkeypatch):
    monkeypatch.setattr(linux_input, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(linux_input, "_get_display", lambda: None)
    assert linux_input.get_window_state_at(100, 100) is None


def test_monitor_signature_matches_containing_monitor():
    """A window centered inside the second of two side-by-side
    monitors must get THAT monitor's own signature, not the first
    one's -- the whole point of identifying by geometry."""
    class _FakeDisplay:
        pass

    def fake_get_monitors(display):
        return [(0, 0, 1920, 1080), (1920, 0, 1280, 1024)]

    import memory_asst.linux_input as li
    orig = li._get_monitors
    li._get_monitors = fake_get_monitors
    try:
        # Window centered at (1920+100, 500) -- squarely inside the
        # second monitor.
        sig = li._monitor_signature_for_window(_FakeDisplay(), x=1920 + 50, y=450, width=100, height=100)
        assert sig == [1280, 1024, 1920, 0]
    finally:
        li._get_monitors = orig


def test_monitor_signature_falls_back_to_first_monitor_when_off_screen():
    class _FakeDisplay:
        pass

    def fake_get_monitors(display):
        return [(0, 0, 1920, 1080)]

    import memory_asst.linux_input as li
    orig = li._get_monitors
    li._get_monitors = fake_get_monitors
    try:
        sig = li._monitor_signature_for_window(_FakeDisplay(), x=-5000, y=-5000, width=100, height=100)
        assert sig == [1920, 1080, 0, 0]
    finally:
        li._get_monitors = orig


def test_get_monitors_falls_back_to_whole_screen_without_randr():
    """Confirmed real behavior in this project's own Xvfb sandbox
    (no RandR monitor list available there) -- this test locks that
    fallback path in directly, independent of whether a real X server
    happens to be reachable when tests run."""
    class _FakeScreen:
        width_in_pixels = 1920
        height_in_pixels = 1080

    class _FakeRoot:
        def xrandr_get_monitors(self, is_active=True):
            raise Exception("RandR not available")

    class _FakeScreenWrapper:
        def __init__(self):
            self.root = _FakeRoot()
        def __call__(self):
            return self

    class _FakeDisplay:
        def screen(self):
            return type("S", (), {"root": _FakeRoot(),
                                    "width_in_pixels": 1920, "height_in_pixels": 1080})()

    monitors = linux_input._get_monitors(_FakeDisplay())
    assert monitors == [(0, 0, 1920, 1080)]


def test_set_window_state_uses_net_moveresize_not_raw_configure():
    """Regression test for a real bug found via end-to-end testing: a
    plain ConfigureWindow request left window position consistently
    off by roughly a title-bar's height, because window managers
    don't agree on whether raw ConfigureRequest coordinates describe
    the client area or the decorated frame. _NET_MOVERESIZE_WINDOW
    with StaticGravity removes that ambiguity -- this locks in that
    the fix is actually still in place, not just present in a stale
    end-to-end run's memory."""
    import inspect
    source = inspect.getsource(linux_input.set_window_state)
    assert "_NET_MOVERESIZE_WINDOW" in source
    assert "window.configure(" not in source
    # StaticGravity's own numeric value, per X11 -- confirms the
    # gravity used is specifically the one that makes positioning
    # decoration-independent, not left as whatever the window's
    # default gravity happens to be.
    assert "STATIC_GRAVITY = 10" in source
