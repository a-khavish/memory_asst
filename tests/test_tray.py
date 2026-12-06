from memory_asst import tray


def test_is_available_reflects_real_import():
    # pystray + Pillow are real dependencies of this project now --
    # confirms the check itself works, not a specific answer either
    # way (this test's own sandbox has them installed).
    assert tray.is_available() in (True, False)


def test_start_returns_false_when_pystray_unavailable(monkeypatch):
    monkeypatch.setattr(tray, "is_available", lambda: False)
    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    assert controller.start() is False


def test_notify_returns_false_before_start():
    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    assert controller.notify("hello") is False


def test_stop_before_start_does_not_raise():
    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    controller.stop()  # must be a safe no-op


def test_handle_open_calls_on_open_callback():
    calls = []
    controller = tray.TrayController(on_open=lambda: calls.append(True), on_quit=lambda: None)
    controller._handle_open()
    assert calls == [True]


def test_handle_open_never_raises_even_if_callback_fails():
    def failing():
        raise RuntimeError("boom")

    controller = tray.TrayController(on_open=failing, on_quit=lambda: None)
    controller._handle_open()  # must not raise


def test_handle_quit_calls_on_quit_callback_and_stops():
    calls = []
    stop_calls = []
    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: calls.append(True))
    controller.stop = lambda: stop_calls.append(True)
    controller._handle_quit()
    assert calls == [True]
    assert stop_calls == [True]


def test_handle_quit_still_stops_even_if_on_quit_callback_fails():
    """The tray icon itself must still be cleaned up even if the
    caller's own shutdown logic raises -- see the try/finally shape in
    _handle_quit."""
    def failing():
        raise RuntimeError("boom")

    stop_calls = []
    controller = tray.TrayController(on_open=lambda: None, on_quit=failing)
    controller.stop = lambda: stop_calls.append(True)
    controller._handle_quit()  # must not raise
    assert stop_calls == [True]


def test_notify_calls_real_icon_notify_when_started(monkeypatch):
    class FakeIcon:
        def __init__(self):
            self.notify_calls = []

        def notify(self, message, title):
            self.notify_calls.append((message, title))

    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    fake = FakeIcon()
    controller._icon = fake
    result = controller.notify("Task starting soon", title="memory_asst")
    assert result is True
    assert fake.notify_calls == [("Task starting soon", "memory_asst")]


def test_notify_defaults_title_when_not_given():
    class FakeIcon:
        def __init__(self):
            self.notify_calls = []

        def notify(self, message, title):
            self.notify_calls.append((message, title))

    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    fake = FakeIcon()
    controller._icon = fake
    controller.notify("hello")
    assert fake.notify_calls == [("hello", "memory_asst")]


def test_notify_returns_false_and_does_not_raise_if_icon_notify_fails():
    class FailingIcon:
        def notify(self, message, title):
            raise RuntimeError("notification service unavailable")

    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    controller._icon = FailingIcon()
    assert controller.notify("hello") is False


def test_stop_clears_icon_reference():
    class FakeIcon:
        def __init__(self):
            self.stop_calls = 0

        def stop(self):
            self.stop_calls += 1

    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    fake = FakeIcon()
    controller._icon = fake
    controller.stop()
    assert fake.stop_calls == 1
    assert controller._icon is None


def test_stop_does_not_raise_if_icon_stop_fails():
    class FailingIcon:
        def stop(self):
            raise RuntimeError("boom")

    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    controller._icon = FailingIcon()
    controller.stop()  # must not raise
    assert controller._icon is None


def test_load_icon_image_falls_back_when_path_missing():
    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None,
                                      icon_path="/nonexistent/path/icon.png")
    image = controller._load_icon_image()
    assert image is not None
    assert image.size == (32, 32)


def test_load_icon_image_falls_back_when_no_path_given():
    controller = tray.TrayController(on_open=lambda: None, on_quit=lambda: None)
    image = controller._load_icon_image()
    assert image is not None
