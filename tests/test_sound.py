import time
from unittest.mock import patch, MagicMock

from memory_asst import sound


def test_start_sound_falls_back_to_bell_when_platform_unknown():
    with patch("memory_asst.sound.platform.system", return_value="PlanNine"), \
         patch("memory_asst.sound._terminal_bell") as bell:
        sound.play_start_sound()
        bell.assert_called_once()


def test_start_sound_uses_windows_beep_and_skips_bell_on_success():
    with patch("memory_asst.sound.platform.system", return_value="Windows"), \
         patch("memory_asst.sound._beep_windows", return_value=True) as beep, \
         patch("memory_asst.sound._terminal_bell") as bell:
        sound.play_start_sound()
        beep.assert_called_once()
        bell.assert_not_called()


def test_start_sound_falls_back_to_bell_when_windows_beep_fails():
    with patch("memory_asst.sound.platform.system", return_value="Windows"), \
         patch("memory_asst.sound._beep_windows", return_value=False), \
         patch("memory_asst.sound._terminal_bell") as bell:
        sound.play_start_sound()
        bell.assert_called_once()


def test_stop_sound_uses_macos_afplay():
    with patch("memory_asst.sound.platform.system", return_value="Darwin"), \
         patch("memory_asst.sound._play_macos", return_value=True) as play, \
         patch("memory_asst.sound._terminal_bell") as bell:
        sound.play_stop_sound()
        play.assert_called_once()
        bell.assert_not_called()


def test_stop_sound_falls_back_on_linux_failure():
    with patch("memory_asst.sound.platform.system", return_value="Linux"), \
         patch("memory_asst.sound._play_linux", return_value=False), \
         patch("memory_asst.sound._terminal_bell") as bell:
        sound.play_stop_sound()
        bell.assert_called_once()


def test_beep_windows_handles_missing_winsound_gracefully():
    # winsound doesn't exist on non-Windows -- must return False, not raise
    result = sound._beep_windows(880, 100)
    assert result in (True, False)  # never raises regardless of platform


# -- Global sound queue: diagnostic logging for silent failures -------------
# Confirmed as a real, previously invisible gap: _sound_worker_loop's own
# except clause used to swallow every exception with zero trace anywhere --
# the exact same blind spot hotkey_process.py's own hook-install failures
# had before diagnostics.py's shared log was added there.

def test_sound_worker_loop_logs_when_a_queued_function_raises(monkeypatch):
    logged = []
    from memory_asst import diagnostics as _diagnostics
    monkeypatch.setattr(_diagnostics, "log_lifecycle_event", lambda msg: logged.append(msg))

    def _raises():
        raise RuntimeError("simulated sound failure")

    sound.play_async(_raises)
    for _ in range(50):
        if any("simulated sound failure" in m for m in logged):
            break
        time.sleep(0.02)

    assert any("simulated sound failure" in m for m in logged)
    assert any(m.startswith("sound:") for m in logged)


def test_sound_worker_loop_survives_and_keeps_working_after_a_logged_failure(monkeypatch):
    """The actual point of this whole mechanism: logging a failure is
    only useful if the worker thread ITSELF survives it -- confirms a
    sound queued right after a failing one still plays, i.e. this
    isn't accidentally trading "silent failure" for "silent failure
    AND the thread dies too"."""
    from memory_asst import diagnostics as _diagnostics
    monkeypatch.setattr(_diagnostics, "log_lifecycle_event", lambda msg: None)

    def _raises():
        raise RuntimeError("simulated sound failure")

    calls = []
    sound.play_async(_raises)
    sound.play_async(lambda: calls.append("still works"))
    for _ in range(50):
        if calls:
            break
        time.sleep(0.02)

    assert calls == ["still works"]
    assert sound._sound_thread.is_alive()


def test_sound_worker_loop_logs_its_own_startup(monkeypatch, tmp_path):
    """Confirms the thread itself logs that it actually began running --
    the same "did the target function's own body ever start executing
    at all" question hotkey_process.py's own "entered" logging exists
    to answer, applied here to the sound thread specifically."""
    from pathlib import Path
    from memory_asst import sound as sound_mod

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    # Force a fresh thread to actually start (rather than reusing
    # whatever singleton earlier tests in this same process may have
    # already spun up) by resetting the module-level state directly.
    monkeypatch.setattr(sound_mod, "_sound_thread", None)

    sound.play_async(lambda: None)
    for _ in range(50):
        log_path = tmp_path / ".memory_asst" / "hotkey_debug.log"
        if log_path.is_file() and "_sound_worker_loop started" in log_path.read_text(encoding="utf-8"):
            break
        time.sleep(0.02)

    log_content = (tmp_path / ".memory_asst" / "hotkey_debug.log").read_text(encoding="utf-8")
    assert "sound: _sound_worker_loop started" in log_content


# -- pygame mixer integration ------------------------------------------------

def test_init_pygame_mixer_success_sets_ready_flag(monkeypatch):
    import types
    from memory_asst import sound as sound_mod

    fake_mixer = types.SimpleNamespace(init=lambda **kw: None)
    fake_pygame = types.SimpleNamespace(mixer=fake_mixer)
    monkeypatch.setitem(__import__("sys").modules, "pygame", fake_pygame)
    monkeypatch.setattr(sound_mod, "_pygame_mixer_ready", False)

    result = sound_mod.init_pygame_mixer()

    assert result is True
    assert sound_mod._pygame_mixer_ready is True


def test_init_pygame_mixer_failure_returns_false_and_does_not_raise(monkeypatch):
    """The actual, tested case this whole fallback design exists for:
    no audio device available at all."""
    import types
    from memory_asst import sound as sound_mod

    def _raise_init(**kw):
        raise RuntimeError("ALSA: Couldn't open audio device")

    fake_mixer = types.SimpleNamespace(init=_raise_init)
    fake_pygame = types.SimpleNamespace(mixer=fake_mixer)
    monkeypatch.setitem(__import__("sys").modules, "pygame", fake_pygame)
    monkeypatch.setattr(sound_mod, "_pygame_mixer_ready", True)  # deliberately wrong, to confirm it gets corrected

    result = sound_mod.init_pygame_mixer()

    assert result is False
    assert sound_mod._pygame_mixer_ready is False


def test_init_pygame_mixer_missing_pygame_import_returns_false(monkeypatch):
    """pygame itself not being installed at all must degrade the same
    way as any other init failure -- never an ImportError escaping to
    the caller (cli.py's own main(), which does not itself handle any
    exception from this call)."""
    import sys
    from memory_asst import sound as sound_mod

    monkeypatch.setitem(sys.modules, "pygame", None)  # forces ImportError on `import pygame`
    monkeypatch.setattr(sound_mod, "_pygame_mixer_ready", True)

    result = sound_mod.init_pygame_mixer()

    assert result is False
    assert sound_mod._pygame_mixer_ready is False


def test_synthesize_tone_produces_correctly_shaped_stereo_buffer():
    from memory_asst import sound as sound_mod

    buf = sound_mod._synthesize_tone(880, 750, sample_rate=44100)

    assert buf.shape == (33075, 2)  # 44100 * 750 / 1000 = 33075 samples, stereo
    assert buf.dtype.name == "int16"
    # Both channels identical (mono tone duplicated across stereo,
    # not two independently-generated/out-of-phase channels).
    assert (buf[:, 0] == buf[:, 1]).all()


def test_synthesize_tone_has_no_abrupt_discontinuity_at_the_very_start():
    """The fade-in exists specifically to avoid an audible click --
    confirms the buffer's own first sample is at (or very near) zero,
    not jumping straight to a large amplitude."""
    from memory_asst import sound as sound_mod

    buf = sound_mod._synthesize_tone(440, 200, sample_rate=44100)

    assert abs(int(buf[0, 0])) < 1000  # near-zero, not a harsh instant jump


def test_play_tone_sequence_pygame_returns_false_when_mixer_not_ready(monkeypatch):
    from memory_asst import sound as sound_mod

    monkeypatch.setattr(sound_mod, "_pygame_mixer_ready", False)
    called = []
    monkeypatch.setattr(sound_mod.time, "sleep", lambda s: called.append(s))

    result = sound_mod._play_tone_sequence_pygame([(880, 750)])

    assert result is False
    assert called == []  # never even attempted to play/sleep


def test_play_tone_sequence_pygame_plays_every_tone_in_order(monkeypatch):
    import types
    from memory_asst import sound as sound_mod

    played = []

    class _FakeSound:
        def __init__(self, buffer):
            self.buffer = buffer
        def play(self):
            played.append(self.buffer.shape[0])  # record sample count -- proxy for which tone

    fake_sndarray = types.SimpleNamespace(make_sound=lambda buf: _FakeSound(buf))
    fake_pygame = types.SimpleNamespace(sndarray=fake_sndarray)
    monkeypatch.setitem(__import__("sys").modules, "pygame", fake_pygame)
    monkeypatch.setattr(sound_mod, "_pygame_mixer_ready", True)
    sleeps = []
    monkeypatch.setattr(sound_mod.time, "sleep", lambda s: sleeps.append(s))

    result = sound_mod._play_tone_sequence_pygame([(500, 90), (350, 120)])

    assert result is True
    assert len(played) == 2
    assert sleeps == [0.09, 0.12]  # blocked for each tone's own duration, in order


def test_play_tone_sequence_pygame_returns_false_on_playback_exception(monkeypatch):
    """A device that was working at init time but fails on an actual
    play() call (disconnected mid-session, for instance) must still
    degrade to the legacy fallback, not raise out of this function."""
    import types
    from memory_asst import sound as sound_mod

    def _raise_make_sound(buf):
        raise RuntimeError("mixer not initialized")

    fake_sndarray = types.SimpleNamespace(make_sound=_raise_make_sound)
    fake_pygame = types.SimpleNamespace(sndarray=fake_sndarray)
    monkeypatch.setitem(__import__("sys").modules, "pygame", fake_pygame)
    monkeypatch.setattr(sound_mod, "_pygame_mixer_ready", True)

    result = sound_mod._play_tone_sequence_pygame([(880, 750)])

    assert result is False


def test_play_start_sound_uses_pygame_and_skips_legacy_when_available(monkeypatch):
    from memory_asst import sound as sound_mod

    monkeypatch.setattr(sound_mod, "_play_tone_sequence_pygame", lambda tones: True)
    with patch("memory_asst.sound._beep_windows") as beep, \
         patch("memory_asst.sound._terminal_bell") as bell:
        sound_mod.play_start_sound()
        beep.assert_not_called()
        bell.assert_not_called()


def test_play_start_sound_falls_through_to_legacy_when_pygame_unavailable(monkeypatch):
    from memory_asst import sound as sound_mod

    monkeypatch.setattr(sound_mod, "_play_tone_sequence_pygame", lambda tones: False)
    with patch("memory_asst.sound.platform.system", return_value="Windows"), \
         patch("memory_asst.sound._beep_windows", return_value=True) as beep, \
         patch("memory_asst.sound._terminal_bell") as bell:
        sound_mod.play_start_sound()
        beep.assert_called_once()
        bell.assert_not_called()


def test_play_cancel_sound_passes_both_tones_to_pygame_in_order(monkeypatch):
    from memory_asst import sound as sound_mod

    captured = []
    monkeypatch.setattr(sound_mod, "_play_tone_sequence_pygame",
                         lambda tones: captured.append(tones) or True)

    sound_mod.play_cancel_sound()

    assert captured == [[(500, 90), (350, 120)]]


def test_play_skip_sound_passes_both_tones_to_pygame_in_order(monkeypatch):
    from memory_asst import sound as sound_mod

    captured = []
    monkeypatch.setattr(sound_mod, "_play_tone_sequence_pygame",
                         lambda tones: captured.append(tones) or True)

    sound_mod.play_skip_sound()

    assert captured == [[(1200, 60), (1200, 60)]]


def test_play_tick_sound_still_a_pure_noop_regardless_of_pygame(monkeypatch):
    """Confirmed unaffected by this whole feature -- there's nothing
    for pygame to play here, by design (see that function's own
    docstring)."""
    from memory_asst import sound as sound_mod

    monkeypatch.setattr(sound_mod, "_pygame_mixer_ready", True)
    called = []
    monkeypatch.setattr(sound_mod, "_play_tone_sequence_pygame", lambda tones: called.append(tones))

    sound_mod.play_tick_sound()

    assert called == []
