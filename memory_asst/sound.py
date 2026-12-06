"""
Best-effort start/stop sound effects for recording sessions.

pygame's own mixer (see init_pygame_mixer below) is the PREFERRED
playback path for every sound effect this module plays -- confirmed as
a genuine reliability improvement over this module's own pre-existing
mechanism (winsound.Beep on Windows is a very basic, low-level system-
beep primitive, not built for real sound-effect playback the way a
game-audio library like pygame's own SDL2-backed mixer is), directly
motivated by a real, reported "sounds sometimes play, sometimes don't"
symptom. cli.py's own main() now REQUIRES pygame's mixer to initialize
successfully before the app is allowed to launch at all (see that
function's own docstring) -- a deliberate choice, not an oversight:
this module's own pre-pygame mechanism (a platform-native beep, or a
platform-specific sound-file player, falling back further to the
terminal bell character) is still kept intact below and still used for
every actual sound effect played once the app IS running (see
_play_tone_sequence_pygame's own docstring for how the two connect),
in case pygame's own playback fails on some individual call even after
a successful init -- but a failed init itself is now treated as fatal
at startup, not silently absorbed. The terminal bell itself is not
guaranteed to be audible either (depends on terminal settings), so
treat sound as a nice-to-have signal, not the only cue -- the CLI also
prints "Recording started"/"Recording stopped" text regardless.
"""

from __future__ import annotations

import platform
import queue
import subprocess
import sys
import threading
import time
from typing import Optional


# -- pygame mixer: the preferred playback path for every sound below --------

# Fixed so every synthesized tone (see _synthesize_tone) and the
# mixer's own init call agree on the same sample rate -- pygame WILL
# still play a buffer recorded at a different rate than the mixer's
# own, just by resampling it on the fly, but there's no reason to rely
# on that when both sides can simply already agree.
_PYGAME_SAMPLE_RATE = 44100
_pygame_mixer_ready = False
# The exception text from the most recent failed init_pygame_mixer
# call, or None -- cli.py's own main() reads this to build a specific,
# actionable error message (not just "audio failed") when deciding
# whether to launch the app at all -- see that function's own
# docstring for the full "why gate startup on this" story.
_pygame_init_error: Optional[str] = None


def init_pygame_mixer() -> bool:
    """Called ONCE, by cli.py's own main() -- and deliberately BEFORE
    the main app window ever opens, not lazily on first sound played
    -- so pygame's own mixer is already fully initialized (or has
    already failed to) by the time anything in the app could need it.

    Returns whether it actually succeeded. main() DOES gate the rest
    of startup on this return value -- a deliberate choice, made
    explicitly after weighing the alternative: sound effects
    themselves are a minor, non-essential feature, and a machine with
    no working audio device could otherwise use every other part of
    this app just fine, so refusing to launch AT ALL over a failed
    mixer init is a real, meaningful cost to accept. It's accepted
    here anyway because it was specifically asked for, with the
    tradeoff already understood -- see cli.py's own main() and
    _show_startup_error_and_exit for how that failure is actually
    surfaced to the person, with the real underlying reason (captured
    in _pygame_init_error below), not a bare failure with no
    explanation."""
    global _pygame_mixer_ready, _pygame_init_error
    try:
        import pygame
        pygame.mixer.init(frequency=_PYGAME_SAMPLE_RATE, size=-16, channels=2)
        _pygame_mixer_ready = True
        _pygame_init_error = None
    except Exception as e:
        _pygame_mixer_ready = False
        _pygame_init_error = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
    return _pygame_mixer_ready


def _synthesize_tone(freq: int, duration_ms: int, sample_rate: int = _PYGAME_SAMPLE_RATE):
    """A stereo, 16-bit PCM sine-wave buffer at `freq` Hz for
    `duration_ms` milliseconds -- numpy is already a base dependency
    here (opencv-python's own Screen IR template matching already
    requires it), so this adds no new dependency of its own for tone
    synthesis specifically. A short fade-in/out (10ms, or 1/4 of the
    whole tone for something shorter than 40ms) avoids the audible
    click/pop a raw sine wave produces when it's cut off abruptly at a
    point that isn't already a zero-crossing -- winsound.Beep's own
    underlying implementation doesn't have this problem (it drives the
    system beep generator directly, not a raw waveform buffer), so
    without this fade, pygame's own version of the same tone would
    sound audibly worse, not just different."""
    import numpy as np
    n_samples = max(1, int(sample_rate * duration_ms / 1000))
    t = np.linspace(0, duration_ms / 1000, n_samples, endpoint=False)
    wave = np.sin(2 * np.pi * freq * t)
    fade_samples = min(int(sample_rate * 0.01), n_samples // 4)
    if fade_samples > 0:
        wave[:fade_samples] *= np.linspace(0, 1, fade_samples)
        wave[-fade_samples:] *= np.linspace(1, 0, fade_samples)
    # 0.5 amplitude scale, not full-scale -- an untamed full-amplitude
    # square-ish sine at 16-bit max reads as an unpleasantly harsh,
    # overly loud beep on most speakers/headphones; this keeps the
    # same tone character at a more comfortable volume.
    pcm = (wave * 32767 * 0.5).astype(np.int16)
    stereo = np.column_stack([pcm, pcm])
    return np.ascontiguousarray(stereo)


def _play_tone_sequence_pygame(tones) -> bool:
    """Attempts to play `tones` (a list of (freq_hz, duration_ms)
    tuples, played back to back in order) via pygame's own mixer.
    Every play_*_sound function below tries this FIRST, falling
    through to its own pre-pygame, platform-specific mechanism only if
    this returns False -- never raises itself. Blocks for the tones'
    own total duration (time.sleep after starting each one) rather
    than returning the instant playback starts, so this module's own
    existing global serialization (see play_async/the worker thread
    below) still means only one sound effect is ever actually
    sounding at a time, matching how the pre-pygame mechanism (a
    blocking winsound.Beep/subprocess.run call) already worked --
    pygame's own mixer can otherwise play several sounds
    simultaneously on separate channels, which would have quietly
    broken that existing guarantee.

    Returns False if pygame's own mixer was never successfully
    initialized at all (init_pygame_mixer failed, or was never called
    -- a real, tested case: no audio device available), or if
    synthesis/playback itself fails partway through for any other
    reason -- either way, the caller already knows to fall through to
    its own legacy mechanism when this returns False, so a failure
    here is never the end of the story for whether a sound actually
    plays."""
    if not _pygame_mixer_ready:
        return False
    try:
        import pygame
        for freq, duration_ms in tones:
            buffer = _synthesize_tone(freq, duration_ms)
            snd = pygame.sndarray.make_sound(buffer)
            snd.play()
            time.sleep(duration_ms / 1000.0)
        return True
    except Exception:
        return False


def _beep_windows(freq: int, duration_ms: int) -> bool:
    """A single retry on failure -- winsound.Beep can fail for
    transient reasons (a brief moment of exclusive audio-device
    contention, for instance) that a second attempt, a beat later,
    often succeeds past. Cheap insurance against exactly the kind of
    intermittent, hard-to-reproduce "sound sometimes doesn't play"
    symptom this is meant to help with, on top of (not instead of)
    play_async's own global serialization eliminating the concurrent-
    call race that was the other, confirmed half of that symptom.

    Kept as this module's OWN fallback beneath pygame (see
    _play_tone_sequence_pygame above, tried first by every caller
    below) -- not removed just because pygame is now preferred, since
    pygame's own mixer can fail to initialize at all on some
    machines, and this is still a real, working mechanism on any
    machine where it wasn't."""
    for attempt in range(2):
        try:
            import winsound  # type: ignore
            winsound.Beep(freq, duration_ms)
            return True
        except Exception:
            if attempt == 0:
                continue
    return False


def _play_macos(sound_name: str) -> bool:
    path = f"/System/Library/Sounds/{sound_name}.aiff"
    try:
        result = subprocess.run(
            ["afplay", path], check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return result.returncode == 0
    except Exception:
        return False


def _play_linux() -> bool:
    candidates = [
        ["paplay", "/usr/share/sounds/freedesktop/stereo/bell.oga"],
        ["aplay", "-q", "/usr/share/sounds/alsa/Front_Center.wav"],
    ]
    for cmd in candidates:
        try:
            result = subprocess.run(
                cmd, check=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if result.returncode == 0:
                return True
        except Exception:
            continue
    return False


def _terminal_bell():
    sys.stdout.write("\a")
    sys.stdout.flush()


def play_start_sound():
    """Used for BOTH the start of recording and the start of playback --
    intentionally the same sound, so "something began" always sounds the
    same regardless of which. Long enough (750ms) to be unmistakable and
    clearly distinct from play_stop_sound's lower pitch."""
    if _play_tone_sequence_pygame([(880, 750)]):
        return
    system = platform.system()
    ok = False
    if system == "Windows":
        ok = _beep_windows(880, 750)
    elif system == "Darwin":
        ok = _play_macos("Blow")
    elif system == "Linux":
        ok = _play_linux()
    if not ok:
        _terminal_bell()


def play_stop_sound():
    """Used for BOTH the end of recording and the end of playback (or a
    mid-play cancel) -- same reasoning as play_start_sound. A full
    octave below the start tone so the two are unambiguous even with
    the sound half-heard, and the same longer 750ms length."""
    if _play_tone_sequence_pygame([(440, 750)]):
        return
    system = platform.system()
    ok = False
    if system == "Windows":
        ok = _beep_windows(440, 750)
    elif system == "Darwin":
        ok = _play_macos("Pop")
    elif system == "Linux":
        ok = _play_linux()
    if not ok:
        _terminal_bell()


def play_tick_sound():
    """Countdown ticks are silent by design -- every countdown (record
    pre-roll, play pre-roll/post-roll, the queue's "time remaining"
    display) now shows its progress purely visually, via the mini
    countdown window (see overlay.py's CountdownOverlay), with no
    accompanying per-second sound. This function is kept as a no-op
    (rather than deleted, and rather than deleting its call sites in
    webui_app.py/gui.py) so nothing needs special-casing at every call
    site -- every "tick" moment in the app still calls this, it just no
    longer produces any sound. Unaffected by pygame -- there's simply
    nothing here for it to play."""
    return


def play_cancel_sound():
    """A destructive/aborted action -- Cancel Recording, and reused for
    Skip/Prev's "N tasks moved past" feedback. A quick two-note
    descending buzz, deliberately unlike any of the tones above: not
    the single sustained low tone of Stop (which means "finished
    normally, possibly successfully"), not the short high tick of a
    countdown -- this should read as "that was thrown away", closer to
    a soft error/negative-acknowledgement sound."""
    if _play_tone_sequence_pygame([(500, 90), (350, 120)]):
        return
    system = platform.system()
    ok = False
    if system == "Windows":
        ok = _beep_windows(500, 90) and _beep_windows(350, 120)
    elif system == "Darwin":
        ok = _play_macos("Funk")  # macOS's own short "that didn't work" sound
    elif system == "Linux":
        ok = _play_linux()
    if not ok:
        _terminal_bell()


def play_pause_sound():
    """Pause -- a single short, mid-pitched tone, distinct from both
    the tick (higher, 70ms) and cancel (two-note descending buzz)."""
    if _play_tone_sequence_pygame([(660, 110)]):
        return
    system = platform.system()
    ok = False
    if system == "Windows":
        ok = _beep_windows(660, 110)
    elif system == "Darwin":
        ok = _play_macos("Pop")
    elif system == "Linux":
        ok = _play_linux()
    if not ok:
        _terminal_bell()


def play_resume_sound():
    """Resume -- the mirror of play_pause_sound: same short duration,
    a step higher in pitch so the two are clearly a matched pair
    (down for pause, up for resume) rather than arbitrary tones.
    Deliberately NOT the same 880Hz play_start_sound uses (a real,
    plausible reason a resume beep could go unnoticed even when it
    genuinely played: the two would sound identical in pitch, with
    only a very short duration telling them apart, giving a resume
    right after a start -- or after a start's own longer 750ms tone is
    still audibly ringing -- an easy way to blend into it rather than
    read as its own distinct event)."""
    if _play_tone_sequence_pygame([(784, 110)]):
        return
    system = platform.system()
    ok = False
    if system == "Windows":
        ok = _beep_windows(784, 110)
    elif system == "Darwin":
        ok = _play_macos("Morse")
    elif system == "Linux":
        ok = _play_linux()
    if not ok:
        _terminal_bell()


def play_skip_sound():
    """Skip/Previous (Queue section) -- a short double-tick, distinct
    from the single tick used for countdowns, reading as "stepped
    forward/back" rather than "time passing"."""
    if _play_tone_sequence_pygame([(1200, 60), (1200, 60)]):
        return
    system = platform.system()
    ok = False
    if system == "Windows":
        ok = _beep_windows(1200, 60) and _beep_windows(1200, 60)
    elif system == "Darwin":
        ok = _play_macos("Tink")
    elif system == "Linux":
        ok = _play_linux()
    if not ok:
        _terminal_bell()


# -- Global, process-wide serialization of every sound call -----------------
#
# A single, lazily-started, module-level worker thread + queue, shared
# by EVERY caller in the whole app regardless of which class or module
# it lives in -- webui_app.py's own Api, recorder.py's own Recorder,
# gui.py's own legacy Tk-based UI, anything. This is the actual, full
# fix for a real, reported bug: an EARLIER version of this
# serialization lived as a PER-Api-INSTANCE queue inside webui_app.py
# itself, which only ever covered sound calls made THROUGH that one
# Api instance -- but recorder.py's own play_start_sound/play_stop_
# sound calls (its own recording start/stop cues) ran directly, on
# whatever thread called Recorder.start()/stop(), with NO
# coordination against that separate queue at all, since Recorder is
# a completely different class with no access to it. Two winsound.Beep
# calls genuinely racing across two independently-threaded call sites
# -- one from a Recorder-triggered start/stop cue, one from an Api-
# triggered pause/resume cue -- is a real, concrete way for one to
# fail outright and fall back to an invisible terminal-bell character,
# exactly the intermittent "sound sometimes doesn't play" symptom that
# kept being reported even after the per-instance queue was in place.
# Moving the queue here, to the one module every sound-playing call
# site already imports, is what makes serialization actually total
# rather than only covering whichever caller happened to remember to
# route through it.
_sound_queue: "queue.Queue" = queue.Queue()
_sound_thread: Optional[threading.Thread] = None
_sound_thread_lock = threading.Lock()


def _sound_worker_loop():
    from . import diagnostics as _diagnostics
    _diagnostics.log_lifecycle_event("sound: _sound_worker_loop started")
    while True:
        fn = _sound_queue.get()
        try:
            fn()
        except Exception as e:
            # Confirmed as a real, previously invisible gap, not just
            # extra caution: this except clause used to swallow
            # everything silently, with zero trace anywhere -- the
            # exact same blind spot hotkey_process.py's own listener-
            # install failures had before diagnostics.py's own shared
            # log was added there. If a sound genuinely stops playing
            # (reported directly, alongside an unrelated but
            # temporally close investigation into a Python console
            # window appearing during playback), there was previously
            # no way to tell "fn() itself raised something neither it
            # nor _beep_windows already handles" apart from "the
            # queue/thread mechanism itself somehow stopped running" --
            # two very different problems that would have looked
            # identical from the outside: silence, no error, no clue.
            from . import diagnostics as _diagnostics
            _diagnostics.log_lifecycle_event(
                f"sound: _sound_worker_loop caught an exception from a queued sound function: {e!r}")


def _ensure_sound_thread_started():
    """Starts the shared worker thread on first use, not at import
    time -- this module (and this function in particular) needs to
    stay safely importable from a worker process too (e.g.
    hotkey_process.py's own separate process, which imports plenty of
    the same modules the main process does but has no business
    spinning up its own competing sound thread it will never actually
    use). Thread-safe against concurrent first callers via
    _sound_thread_lock -- the double is-None check (once before
    acquiring the lock, once again after) is a standard, deliberate
    pattern here: the first check avoids taking the lock at all on
    every call after the first (the overwhelmingly common case), the
    second confirms another thread didn't already win the race while
    this one was waiting for the lock."""
    global _sound_thread
    if _sound_thread is not None:
        return
    with _sound_thread_lock:
        if _sound_thread is not None:
            return
        _sound_thread = threading.Thread(target=_sound_worker_loop, daemon=True)
        _sound_thread.start()


def play_async(fn) -> None:
    """Queues `fn` (one of this module's own play_*_sound functions,
    passed by reference -- e.g. `sound.play_async(sound.play_pause_
    sound)`, never called with () first) to run on the single, shared,
    process-wide sound thread (see this section's own top comment for
    the full "why a global queue, not a per-caller one" reasoning).
    Every sound-playing call site in the app should route through this
    -- never call a play_*_sound function directly."""
    _ensure_sound_thread_started()
    _sound_queue.put(fn)
