from memory_asst import context
from memory_asst.events import ElementContext, WindowState


def test_get_context_at_dispatches_to_linux(monkeypatch):
    monkeypatch.setattr(context, "_SYSTEM", "Linux")
    called = []
    monkeypatch.setattr(context, "_get_context_linux",
                         lambda x, y: called.append((x, y)) or None)
    context.get_context_at(10, 20)
    assert called == [(10, 20)]


def test_get_context_at_dispatches_to_windows(monkeypatch):
    monkeypatch.setattr(context, "_SYSTEM", "Windows")
    called = []
    monkeypatch.setattr(context, "_get_context_windows",
                         lambda x, y: called.append((x, y)) or None)
    context.get_context_at(10, 20)
    assert called == [(10, 20)]


def test_get_context_at_returns_none_on_unrecognized_platform(monkeypatch):
    monkeypatch.setattr(context, "_SYSTEM", "SomeOtherOS")
    assert context.get_context_at(10, 20) is None


# -- _get_context_linux ---------------------------------------------------------

def test_get_context_linux_returns_none_when_linux_input_finds_nothing(monkeypatch):
    from memory_asst import linux_input
    monkeypatch.setattr(linux_input, "get_window_info_at", lambda x, y: None)
    assert context._get_context_linux(10, 20) is None


def test_get_context_linux_builds_window_level_context(monkeypatch):
    """The core fix: Linux used to always return None here (element-
    at-point AT-SPI lookup was never implemented, and nothing else
    was ever attempted) -- now it returns real window-level context,
    reusing linux_input.get_window_info_at."""
    from memory_asst import linux_input
    ws = WindowState(x=0, y=0, width=800, height=600, window_state="normal")
    monkeypatch.setattr(linux_input, "get_window_info_at", lambda x, y: {
        "app_name": "Firefox", "window_title": "Example - Mozilla Firefox",
        "window_state": ws,
    })
    ctx = context._get_context_linux(10, 20)
    assert isinstance(ctx, ElementContext)
    assert ctx.app_name == "Firefox"
    assert ctx.window_title == "Example - Mozilla Firefox"
    assert ctx.window_state == ws
    # Element-level fields stay unset -- AT-SPI element resolution
    # remains a separate, still-unimplemented gap; this function must
    # never fabricate values for fields it can't actually determine.
    assert ctx.element_name is None
    assert ctx.element_role is None
    assert ctx.automation_id is None


def test_get_context_linux_handles_missing_app_name_gracefully():
    """A window with no WM_CLASS set (rare, but not impossible) must
    still produce a context with whatever fields ARE available, not
    fail outright."""
    from memory_asst import linux_input
    import pytest
    # Directly exercising the real function shape without monkeypatch
    # this time, using a minimal info dict a real get_window_info_at
    # could plausibly return.
    info = {"app_name": None, "window_title": "Untitled",
            "window_state": None}

    class _Stub:
        @staticmethod
        def get_window_info_at(x, y):
            return info

    orig = linux_input.get_window_info_at
    linux_input.get_window_info_at = _Stub.get_window_info_at
    try:
        ctx = context._get_context_linux(1, 1)
        assert ctx.app_name is None
        assert ctx.window_title == "Untitled"
        assert ctx.window_state is None
    finally:
        linux_input.get_window_info_at = orig


# -- _get_context_windows now attaches window_state -----------------------------

def test_get_context_windows_returns_none_without_uiautomation_installed():
    """This project's own sandbox has no uiautomation package
    installed at all (Windows-only dependency) -- confirms the
    existing ImportError-graceful-None behavior is untouched by
    adding window_state."""
    assert context._get_context_windows(10, 20) is None


# -- accessibility_available -----------------------------------------------------

def test_accessibility_available_linux_checks_real_display_connection(monkeypatch):
    """Unlike the Windows/macOS branches (where a successful import is
    the only real precondition), Linux's own check must reflect
    whether an X server is actually reachable right now -- a missing/
    misconfigured DISPLAY is a far more likely real-world reason this
    would be unavailable on Linux specifically."""
    from memory_asst import linux_input
    monkeypatch.setattr(context, "_SYSTEM", "Linux")

    monkeypatch.setattr(linux_input, "_get_display", lambda: object())
    assert context.accessibility_available() is True

    monkeypatch.setattr(linux_input, "_get_display", lambda: None)
    assert context.accessibility_available() is False


def test_accessibility_available_returns_false_for_unrecognized_platform(monkeypatch):
    monkeypatch.setattr(context, "_SYSTEM", "SomeOtherOS")
    assert context.accessibility_available() is False
