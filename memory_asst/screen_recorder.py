"""
Optional debug screen recording for a recorded task -- captures the
whole desktop, at the user's chosen framerate/quality, for the entire
span from the pre-record countdown through Stop, so a task that didn't
do what was expected can be watched back rather than debugged blind
from the step list alone.

# Why ffmpeg, and why two separate capture processes muxed at the end

Video capture uses ffmpeg (a real system dependency the user installs
separately -- see find_ffmpeg()) via its built-in screen-grabbing
input devices, one per platform:
  - Windows: gdigrab (`-f gdigrab -i desktop`)
  - macOS:   avfoundation (`-f avfoundation -i "<index>:none"`)
  - Linux:   x11grab (`-f x11grab -i $DISPLAY`)
All three capture the full desktop at its native resolution automatically
-- no manual resolution/DPI handling needed, unlike the window-centering
work elsewhere in this app.

Audio is captured as a *separate* process/stream writing its own WAV
file in parallel, not piped live into ffmpeg alongside the video. This
is deliberate: feeding two independently-timed live sources into one
ffmpeg process reliably in sync is a much harder problem (buffering,
backpressure, clock drift) than it looks, and it's not necessary here --
recording each to its own file and running one quick `ffmpeg -i video
-i audio -c copy` mux pass at Stop time gets the same result with far
less that can go subtly wrong mid-recording. The two files are removed
once the mux succeeds.

# Why internal (system) audio needs three different approaches

There is no cross-platform "give me what the speakers are playing"
API -- this is the single messiest part of this feature, so it's worth
spelling out why each platform does something different:

  - Windows: WASAPI loopback, captured via PyAudioWPatch. Plain
    PortAudio/sounddevice cannot do this on any platform -- it's a real
    open feature request against sounddevice itself
    (https://github.com/spatialaudio/python-sounddevice/issues/281).
    PyAudioWPatch is a patched PortAudio build that adds exactly this
    one capability on Windows, exposing every output device's loopback
    equivalent as a selectable input device. No extra driver install
    needed by the user.
  - Linux: most modern desktops run PulseAudio or PipeWire, both of
    which expose a ".monitor" source for every output sink as an
    ordinary capturable input device -- and PortAudio's Pulse host API
    (what `sounddevice` uses under the hood on a typical distro)
    surfaces that monitor source in its normal device list. No extra
    driver install needed here either, *if* the system uses Pulse/
    PipeWire (true for effectively every mainstream distro's default
    desktop audio stack) -- see find_internal_audio_device()'s Linux
    branch for what happens if it's genuinely absent.
  - macOS: Apple has never shipped a built-in loopback input, for any
    API, sanctioned or not -- CoreAudio just doesn't have one. The
    standard, well-established workaround is BlackHole
    (https://existential.audio/blackhole/), a free virtual audio
    driver the user installs once; once installed it shows up as a
    normal input device, and the same sounddevice-based capture path
    used for Linux/microphone audio works for it unmodified. A native
    ScreenCaptureKit-based capture (macOS 13+, no extra install) would
    remove this dependency, but is real additional native-code work
    deliberately out of scope for this version -- see
    find_internal_audio_device()'s docstring for what happens when
    BlackHole isn't installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

from . import ffmpeg_installer as _ffmpeg_installer


# -- orphaned-recording recovery (see the module docstring's "power loss
# mid-recording" gap, and the long docstring on scan_and_repair_orphaned_
# recordings below for the full story) --------------------------------------

# The marker's own filename suffix, appended to the *final* path's own
# filename (not swapped in via with_suffix -- final_path already ends in
# ".mp4", and this needs to sit ALONGSIDE that name, not replace part of
# it) -- e.g. "recording.mp4.recording-in-progress.json" next to where
# "recording.mp4" itself will eventually land. Kept as a distinct constant
# (not inlined at each of the two call sites that need it) so start()'s
# writer and scan_and_repair_orphaned_recordings()'s reader can never
# drift out of sync with each other.
IN_PROGRESS_MARKER_SUFFIX = ".recording-in-progress.json"

# What a broken, unrepairable recording gets renamed to, so a person
# looking at the recordings folder sees an obviously-flagged filename
# instead of what looks like an ordinary, good recording.mp4. Inserted
# before the file's own extension -- see _mark_unrepairable.
CORRUPT_FILENAME_TAG = "_recording-may-be-corrupt"


# -- ffmpeg discovery -------------------------------------------------------

def find_ffmpeg() -> Optional[str]:
    """Path to the ffmpeg binary. Checks a previously self-downloaded
    copy under FFMPEG_DIR first (see ffmpeg_installer.py's
    find_bundled_ffmpeg -- what the Record screen's "Download ffmpeg"
    button populates), then falls back to whatever's on PATH. Returns
    None if neither has one -- at which point the Record screen offers
    the download button rather than just an error, on the two
    platforms it's available for (see ffmpeg_installer.py's
    is_supported_platform)."""
    bundled = _ffmpeg_installer.find_bundled_ffmpeg()
    if bundled is not None:
        return str(bundled)
    return shutil.which("ffmpeg")


# -- quality presets ----------------------------------------------------

@dataclass(frozen=True)
class QualityPreset:
    label: str
    crf: int


# A slider over labeled presets instead of a raw CRF number in the UI --
# "CRF 23" means nothing to most users, "Balanced" does. CRF is libx264's
# own quality scale: lower = higher quality + bigger file, roughly
# 18-28 is the sane range for screen-recording content (anything lower
# is wasted bytes for debugging footage, anything higher starts looking
# genuinely blocky on text-heavy desktop content).
QUALITY_PRESETS: List[QualityPreset] = [
    QualityPreset("Smallest file", 30),
    QualityPreset("Small file", 26),
    QualityPreset("Balanced", 23),
    QualityPreset("High quality", 20),
    QualityPreset("Highest quality", 17),
]
DEFAULT_QUALITY_INDEX = 2  # "Balanced"

MIN_FRAMERATE = 5
MAX_FRAMERATE = 60
DEFAULT_FRAMERATE = 15


def crf_for_quality_index(index: int) -> int:
    index = max(0, min(len(QUALITY_PRESETS) - 1, int(index)))
    return QUALITY_PRESETS[index].crf


# -- microphone / internal-audio device discovery ---------------------------

def _sd():
    """Imports sounddevice lazily -- it (and the numpy it depends on)
    are only needed at all if the user actually turns screen recording
    on, so importing it at module load time would mean every launch of
    this app pays for it, on top of making it a hard dependency instead
    of the optional [screen_recording] extra it's meant to be."""
    import sounddevice  # noqa: PLC0415
    return sounddevice


def list_microphones() -> List[dict]:
    """Every input-capable device sounddevice/PortAudio can see, for
    the "record microphone audio" device picker. Returns
    [{"index": int, "name": str, "is_default": bool}, ...] -- empty
    list (not an exception) if sounddevice/PortAudio itself isn't
    available or errors out querying devices, since the caller's job
    (disabling/hiding the picker) is the same either way."""
    try:
        sd = _sd()
        devices = sd.query_devices()
        try:
            default_index = sd.default.device[0]
        except Exception:
            default_index = None
        out = []
        for i, d in enumerate(devices):
            if d.get("max_input_channels", 0) > 0:
                out.append({
                    "index": i,
                    "name": d.get("name", f"Device {i}"),
                    "is_default": i == default_index,
                })
        return out
    except Exception:
        return []


def find_internal_audio_device() -> Optional[dict]:
    """The device to use for "record with internal audio", or None if
    none is available on this platform/setup (see the module docstring
    for exactly why this differs by platform). Windows returns a
    PyAudioWPatch loopback device description; macOS/Linux return a
    sounddevice device index (found by name -- there's no
    platform-reported "this is the loopback/monitor device" flag to
    key off instead, so this is a best-effort name match, which is
    what every tool in this space does)."""
    if sys.platform == "win32":
        try:
            import pyaudiowpatch as pyaudio  # noqa: PLC0415
        except ImportError:
            return None
        try:
            pa = pyaudio.PyAudio()
            try:
                info = pa.get_default_wasapi_loopback()
            finally:
                pa.terminate()
            return {"backend": "wasapi_loopback", "name": info.get("name"),
                     "pyaudio_device_index": info.get("index")}
        except Exception:
            return None

    # macOS (BlackHole) / Linux (PulseAudio "monitor" source): both
    # show up as ordinary named input devices once present, so the
    # same sounddevice-based lookup-by-name works for either.
    name_markers = ("blackhole",) if sys.platform == "darwin" else ("monitor",)
    for dev in list_microphones():
        lowered = dev["name"].lower()
        if any(marker in lowered for marker in name_markers):
            return {"backend": "sounddevice", "name": dev["name"], "index": dev["index"]}
    return None


# -- audio capture ------------------------------------------------------

class _SoundDeviceAudioRecorder:
    """Streams from a sounddevice input device straight to a WAV file
    via a callback -- not accumulated in memory first -- so an
    "unlimited" duration recording (per this app's own design: no
    length cap) doesn't grow a multi-gigabyte list in RAM before ever
    touching disk. Used for both microphone recording and
    macOS/Linux internal-audio recording (see module docstring for why
    those two share this path but Windows internal-audio doesn't)."""

    def __init__(self, device_index: Optional[int], wav_path: Path,
                 samplerate: int = 44100, channels: int = 2):
        self._device_index = device_index
        self._wav_path = wav_path
        self._samplerate = samplerate
        self._channels = channels
        self._stream = None
        self._wav_file: Optional[wave.Wave_write] = None
        self._error: Optional[str] = None

    def start(self):
        sd = _sd()
        self._wav_file = wave.open(str(self._wav_path), "wb")
        self._wav_file.setnchannels(self._channels)
        self._wav_file.setsampwidth(2)  # int16
        self._wav_file.setframerate(self._samplerate)

        def _callback(indata, frames, time_info, status):
            # status carries overflow/underflow flags, not fatal --
            # dropped samples are an acceptable cost for "keep
            # recording", not a reason to abort a debug recording.
            try:
                self._wav_file.writeframes(indata.tobytes())
            except Exception as e:
                self._error = str(e)

        self._stream = sd.InputStream(
            device=self._device_index, channels=self._channels,
            samplerate=self._samplerate, dtype="int16", callback=_callback,
        )
        self._stream.start()

    def stop(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._wav_file is not None:
            try:
                self._wav_file.close()
            except Exception:
                pass
            self._wav_file = None


class _WasapiLoopbackAudioRecorder:
    """Windows-only: records a PyAudioWPatch WASAPI loopback device to
    a WAV file. Blocking read()-in-a-loop on a background thread
    rather than PyAudio's own callback mode -- simpler to reason about
    and stop cleanly alongside _SoundDeviceAudioRecorder's callback
    style, and loopback capture isn't latency-sensitive here (it's
    being written straight to a file, never played back live)."""

    def __init__(self, pyaudio_device_index: int, wav_path: Path):
        self._device_index = pyaudio_device_index
        self._wav_path = wav_path
        self._pa = None
        self._stream = None
        self._wav_file: Optional[wave.Wave_write] = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._error: Optional[str] = None

    def start(self):
        import pyaudiowpatch as pyaudio  # noqa: PLC0415
        self._pa = pyaudio.PyAudio()
        dev_info = self._pa.get_device_info_by_index(self._device_index)
        channels = max(1, int(dev_info.get("maxInputChannels", 2)))
        samplerate = int(dev_info.get("defaultSampleRate", 44100))

        self._wav_file = wave.open(str(self._wav_path), "wb")
        self._wav_file.setnchannels(channels)
        self._wav_file.setsampwidth(2)  # int16
        self._wav_file.setframerate(samplerate)

        self._stream = self._pa.open(
            format=pyaudio.paInt16, channels=channels, rate=samplerate,
            input=True, input_device_index=self._device_index, frames_per_buffer=1024,
        )
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop_event.is_set():
            try:
                data = self._stream.read(1024, exception_on_overflow=False)
                self._wav_file.writeframes(data)
            except Exception as e:
                self._error = str(e)
                break

    def stop(self):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        for closer in (
            lambda: self._stream.stop_stream(),
            lambda: self._stream.close(),
            lambda: self._pa.terminate(),
        ):
            try:
                closer()
            except Exception:
                pass
        if self._wav_file is not None:
            try:
                self._wav_file.close()
            except Exception:
                pass
            self._wav_file = None


# -- video capture (ffmpeg) --------------------------------------------

def _macos_avfoundation_screen_index(ffmpeg_path: str) -> Optional[str]:
    """avfoundation device indices aren't fixed -- they depend on what
    cameras/capture devices are attached -- so the screen has to be
    found by name each time rather than assumed to be a constant
    index. ffmpeg lists devices (to stderr) when given
    `-list_devices true` with a dummy input."""
    try:
        proc = subprocess.run(
            [ffmpeg_path, "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True, text=True, timeout=10,
        )
        text = proc.stderr or ""
        in_video_section = False
        for line in text.splitlines():
            if "AVFoundation video devices" in line:
                in_video_section = True
                continue
            if "AVFoundation audio devices" in line:
                break
            if in_video_section and "Capture screen" in line:
                # Line looks like: "[0] Capture screen 0"
                start = line.find("[")
                end = line.find("]", start)
                if start != -1 and end != -1:
                    return line[start + 1:end]
    except Exception:
        pass
    return None


def _build_video_command(ffmpeg_path: str, output_path: Path, framerate: int,
                          crf: int) -> Optional[List[str]]:
    """Platform-specific ffmpeg invocation for full-desktop capture.
    Returns None if this platform's screen device couldn't be
    determined (currently only possible on macOS, if avfoundation's
    device list couldn't be parsed)."""
    common_tail = [
        "-vcodec", "libx264", "-preset", "medium", "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        # One keyframe per second of capture (libx264's own default
        # GOP is far longer -- ~250 frames -- which is fine for a file
        # that gets to finish normally, but means a recording cut off
        # by a crash within its first several seconds would never
        # complete even ONE fragment under the frag_keyframe scheme
        # just below, leaving nothing for scan_and_repair_orphaned_
        # recordings to recover -- verified directly in this sandbox:
        # without this, a 4-second killed capture produced a 0-frame,
        # unrepairable fragment file for exactly that reason.
        "-g", str(max(1, framerate)),
        # -- crash resilience: fragmented MP4, flushed to disk as it's
        # written --------------------------------------------------
        #
        # Plain (non-fragmented) MP4 -- what this used to write --
        # keeps its ENTIRE sample index (the moov atom) buffered in
        # memory the whole time, and only writes it out right at the
        # very end, once ffmpeg is told to finish gracefully (see
        # _stop_ffmpeg_gracefully). That's exactly what makes a killed-
        # outright recording (a power loss, a forced shutdown, an OS
        # crash -- anything that doesn't give ffmpeg the chance to
        # finish) come out with literally NO index at all: not
        # "corrupted", but missing entirely, which is why a plain
        # `-c copy` remux of such a file genuinely cannot recover it --
        # there's nothing describing where the frames even are. This
        # was verified directly in this project's own dev sandbox: a
        # plain-mp4 recording, killed with SIGKILL mid-capture, could
        # NOT be remuxed back into anything ffprobe would open, no
        # matter the remux flags tried.
        #
        # `-movflags frag_keyframe+empty_moov+default_base_moof` asks
        # ffmpeg to write the file as a sequence of self-contained
        # fragments instead (a moof+mdat pair per keyframe interval,
        # each with its own sample table), the same on-disk shape
        # streaming formats like DASH/HLS-fragmented-MP4 use -- so ANY
        # fragment that made it to disk before a crash is independently
        # parseable, with no dependency on a final index that was never
        # written. `-flush_packets 1` turns off ffmpeg's own internal
        # I/O buffering so a fragment that's been written is actually
        # ON DISK, not just sitting in a libavformat buffer that a
        # SIGKILL would lose along with everything else -- also
        # verified directly here: without this flag, a killed capture
        # could show 40+ encoded frames in ffmpeg's own progress output
        # while the file on disk still only held a handful of bytes.
        # Together, these two flags are what make the post-crash
        # repair in scan_and_repair_orphaned_recordings actually work
        # in practice, not just in theory -- confirmed against a real
        # SIGKILL-during-capture file in this sandbox, not assumed.
        "-flush_packets", "1",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        str(output_path),
    ]
    if sys.platform == "win32":
        return [
            ffmpeg_path, "-y", "-f", "gdigrab", "-framerate", str(framerate),
            "-i", "desktop", *common_tail,
        ]
    elif sys.platform == "darwin":
        screen_index = _macos_avfoundation_screen_index(ffmpeg_path)
        if screen_index is None:
            return None
        return [
            ffmpeg_path, "-y", "-f", "avfoundation", "-framerate", str(framerate),
            "-i", f"{screen_index}:none", *common_tail,
        ]
    else:
        import os
        display = os.environ.get("DISPLAY", ":0.0")
        return [
            ffmpeg_path, "-y", "-f", "x11grab", "-framerate", str(framerate),
            "-i", display, *common_tail,
        ]


class ScreenRecorder:
    """Orchestrates one debug screen recording: full-desktop video via
    ffmpeg, plus an optional parallel audio capture (or two, for
    audio_mode="both"), muxed together into a single recording.mp4 on
    stop(). See the module docstring for the full rationale behind
    every design choice here.

    Usage:
        rec = ScreenRecorder(video_tmp_path, audio_tmp_path, final_path,
                              framerate=15, crf=23, audio_mode="internal",
                              mic_device_index=None)
        ok, error = rec.start()
        ...
        ok, error = rec.stop()   # blocks briefly for graceful ffmpeg
                                  # shutdown + the mux pass
    """

    def __init__(self, video_tmp_path: Path, audio_tmp_path: Path, final_path: Path,
                 framerate: int = DEFAULT_FRAMERATE, crf: int = 23,
                 audio_mode: str = "none", mic_device_index: Optional[int] = None):
        self.video_tmp_path = video_tmp_path
        self.audio_tmp_path = audio_tmp_path
        self.final_path = final_path
        self.framerate = framerate
        self.crf = crf
        self.audio_mode = audio_mode  # "internal" | "microphone" | "both" | "none"
        self.mic_device_index = mic_device_index
        self._ffmpeg_proc: Optional[subprocess.Popen] = None
        # Each entry is (recorder_object, its_wav_path) -- one for
        # "internal" or "microphone", two for "both" (one per source,
        # captured to separate files and mixed together at stop(),
        # same "don't try to combine live sources mid-capture"
        # reasoning as video+audio generally -- see the module
        # docstring).
        self._audio_recorders: List[tuple] = []
        # Set the moment ffmpeg actually starts writing video_tmp_path
        # (see start()) and removed once stop() has actually run (see
        # stop()'s own finally: block) -- NOT once stop() succeeds,
        # since even a stop() that fails partway (a failed mux, say)
        # still means a person's own Stop click (or _abort_screen_
        # recording) genuinely reached this recording, which is a
        # completely different situation from the process just
        # vanishing (power loss, a forced shutdown, an OS crash) with
        # no Python code ever running again to clean anything up. THAT
        # second case -- this marker still present the next time the
        # app launches -- is exactly what
        # scan_and_repair_orphaned_recordings() below looks for.
        self._marker_path: Optional[Path] = None

    def _internal_audio_path(self) -> Path:
        return self.audio_tmp_path.with_name(
            self.audio_tmp_path.stem + "_internal" + self.audio_tmp_path.suffix)

    def _mic_audio_path(self) -> Path:
        return self.audio_tmp_path.with_name(
            self.audio_tmp_path.stem + "_mic" + self.audio_tmp_path.suffix)

    def start(self) -> "tuple[bool, Optional[str]]":
        ffmpeg_path = find_ffmpeg()
        if ffmpeg_path is None:
            return False, "ffmpeg was not found on PATH."

        cmd = _build_video_command(ffmpeg_path, self.video_tmp_path, self.framerate, self.crf)
        if cmd is None:
            return False, "Could not determine the screen capture device for this platform."

        try:
            self._ffmpeg_proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            return False, f"Could not start ffmpeg: {e}"

        # Written the instant ffmpeg is actually running and writing
        # video_tmp_path -- deliberately BEFORE the audio-capture
        # attempts just below, since those are allowed to fail/degrade
        # (see the try/except right after) while the video capture
        # this marker is tracking keeps going regardless. See
        # scan_and_repair_orphaned_recordings()'s own docstring for
        # what happens if this is still here on next launch, and this
        # class's own _marker_path docstring (in __init__) for why
        # stop() -- not stop() *succeeding* -- is what removes it.
        self._marker_path = self.final_path.with_name(
            self.final_path.name + IN_PROGRESS_MARKER_SUFFIX)
        try:
            self._marker_path.write_text(json.dumps({
                "video_tmp_path": str(self.video_tmp_path),
                "final_path": str(self.final_path),
                "pid": self._ffmpeg_proc.pid,
                "started_at": datetime.now().isoformat(),
            }))
        except OSError:
            # Same "a nice-to-have, never blocks the actual recording"
            # tolerance as the Player._start_play_recording metadata
            # sidecar this mirrors -- a recording nobody can mark as
            # in-progress is exactly as good as one that was never
            # tracked at all (today's pre-fix behavior), never worse.
            self._marker_path = None

        warning = None
        try:
            if self.audio_mode == "microphone":
                self._start_mic_recorder(self.audio_tmp_path)
            elif self.audio_mode == "internal":
                warning = self._start_internal_recorder(self.audio_tmp_path)
            elif self.audio_mode == "both":
                # Internal audio degrading to unavailable doesn't take
                # the mic capture down with it, and vice versa --
                # "both" means "capture whichever of these two actually
                # work", not "fail unless both do".
                internal_warning = self._start_internal_recorder(self._internal_audio_path())
                try:
                    self._start_mic_recorder(self._mic_audio_path())
                except Exception as e:
                    internal_warning = (
                        (internal_warning + " " if internal_warning else "")
                        + f"Microphone capture couldn't start ({e})."
                    )
                warning = internal_warning
        except Exception as e:
            # Audio failing to start shouldn't take the video down with
            # it -- recording video only is a reasonable degrade.
            self._audio_recorders = []
            return True, f"Audio capture couldn't start ({e}) -- recording video only."

        return True, warning

    def _start_internal_recorder(self, wav_path: Path) -> Optional[str]:
        """Starts internal-audio capture to wav_path if a suitable
        device is available. Returns a warning string (not an
        exception) if none was found -- "no internal audio device"
        is an expected, common outcome (see the module docstring),
        not a genuine error."""
        device = find_internal_audio_device()
        if device is None:
            return ("Internal audio wasn't available on this system "
                     "(see the Record screen for setup help).")
        if device["backend"] == "wasapi_loopback":
            recorder = _WasapiLoopbackAudioRecorder(device["pyaudio_device_index"], wav_path)
        else:
            recorder = _SoundDeviceAudioRecorder(device["index"], wav_path)
        recorder.start()
        self._audio_recorders.append((recorder, wav_path))
        return None

    def _start_mic_recorder(self, wav_path: Path):
        recorder = _SoundDeviceAudioRecorder(self.mic_device_index, wav_path)
        recorder.start()
        self._audio_recorders.append((recorder, wav_path))

    def stop(self) -> "tuple[bool, Optional[str]]":
        try:
            return self._stop_inner()
        finally:
            # Removed regardless of whether _stop_inner() above actually
            # succeeded -- see this class's own _marker_path docstring
            # (in __init__) for why "stop() was reached at all" is the
            # right condition here, not "stop() succeeded". A failed
            # mux/finalize still gets reported to the caller via the
            # (ok, error) this method returns, same as before this
            # marker existed at all -- this finally: only ever removes
            # the on-disk trace of "still in progress", never changes
            # what's returned.
            self._remove_marker()

    def _remove_marker(self) -> None:
        if self._marker_path is not None:
            try:
                self._marker_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._marker_path = None

    def _stop_inner(self) -> "tuple[bool, Optional[str]]":
        for recorder, _wav_path in self._audio_recorders:
            recorder.stop()

        if self._ffmpeg_proc is not None:
            self._stop_ffmpeg_gracefully()

        if not self.video_tmp_path.exists():
            return False, "Screen recording produced no video file."

        audio_paths = [
            wav_path for _recorder, wav_path in self._audio_recorders
            if wav_path.exists() and wav_path.stat().st_size > 44  # > bare WAV header = has audio
        ]

        if not audio_paths:
            try:
                self.video_tmp_path.replace(self.final_path)
            except OSError as e:
                return False, f"Could not finalize recording: {e}"
            return True, None

        ffmpeg_path = find_ffmpeg()
        if len(audio_paths) == 1:
            ok, error = self._mux_single(ffmpeg_path, audio_paths[0])
        else:
            ok, error = self._mux_mixed(ffmpeg_path, audio_paths)

        for p in (self.video_tmp_path, *audio_paths):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        return ok, error

    def _stop_ffmpeg_gracefully(self):
        """Sends 'q' on stdin -- ffmpeg's own documented way to end a
        capture and let it finalize the output file's container
        properly -- rather than terminate()/kill(), which can leave an
        MP4 with no moov atom written (a file that looks complete but
        won't open in most players). Falls back to a hard kill only if
        graceful shutdown doesn't finish in a reasonable time, so a
        stuck ffmpeg process can't hang Stop forever."""
        try:
            self._ffmpeg_proc.stdin.write(b"q")
            self._ffmpeg_proc.stdin.flush()
        except Exception:
            pass
        try:
            self._ffmpeg_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._ffmpeg_proc.kill()
            try:
                self._ffmpeg_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    def _mux_single(self, ffmpeg_path: Optional[str], audio_path: Path) -> "tuple[bool, Optional[str]]":
        if ffmpeg_path is None:
            return False, "ffmpeg was not found on PATH for the audio/video mux step."
        cmd = [
            ffmpeg_path, "-y",
            "-i", str(self.video_tmp_path), "-i", str(audio_path),
            "-c:v", "copy", "-c:a", "aac", "-shortest", str(self.final_path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120)
        except Exception as e:
            return False, f"Could not mux audio and video: {e}"
        if proc.returncode != 0 or not self.final_path.exists():
            return False, "Muxing audio and video failed."
        return True, None

    def _mux_mixed(self, ffmpeg_path: Optional[str],
                    audio_paths: List[Path]) -> "tuple[bool, Optional[str]]":
        """Combines two separately-recorded audio tracks (internal +
        microphone, for audio_mode="both") down into the single audio
        track an MP4 needs, via ffmpeg's own `amix` filter -- rather
        than, say, picking one and discarding the other. `duration=
        longest` keeps the mix running for as long as the longer of
        the two inputs (the two capture streams essentially never stop
        at the exact same instant); `dropout_transition=0` turns off
        amix's default volume fade-out as an input ends, since here
        that's just capture ending, not a real audio dropout worth
        fading for."""
        if ffmpeg_path is None:
            return False, "ffmpeg was not found on PATH for the audio/video mux step."
        cmd = [
            ffmpeg_path, "-y",
            "-i", str(self.video_tmp_path),
            "-i", str(audio_paths[0]), "-i", str(audio_paths[1]),
            "-filter_complex",
            "[1:a][2:a]amix=inputs=2:duration=longest:dropout_transition=0[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", str(self.final_path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120)
        except Exception as e:
            return False, f"Could not mix and mux audio and video: {e}"
        if proc.returncode != 0 or not self.final_path.exists():
            return False, "Mixing and muxing audio and video failed."
        return True, None


# -- orphaned-recording repair, run once at app launch -----------------

def _ffprobe_for(ffmpeg_path: str) -> str:
    """ffprobe ships right alongside ffmpeg in every distribution this
    app already supports (the same bundled-download-or-PATH story
    find_ffmpeg() itself follows) -- so this swaps the binary name in
    ffmpeg's own already-resolved path rather than standing up a whole
    second find_ffprobe()/ffmpeg_installer-style discovery dance for
    what both of them will always agree on anyway. Falls back to
    plain PATH lookup, and finally the bare name (letting subprocess
    itself raise/fail if truly absent), so a layout this guess doesn't
    match still gets a real attempt rather than silently giving up."""
    p = Path(ffmpeg_path)
    name = "ffprobe.exe" if p.suffix.lower() == ".exe" else "ffprobe"
    candidate = p.with_name(name)
    if candidate.is_file():
        return str(candidate)
    return shutil.which("ffprobe") or name


def _is_valid_playable_video(path: Path, ffmpeg_path: str) -> bool:
    """True only if ffprobe can both parse `path` as a container AND
    report a real, nonzero duration for it -- the two things that
    together mean "this actually has a moov atom and a decodable
    stream", not just "some bytes ffprobe didn't immediately choke on".
    A remux that technically exits 0 but produced a zero-length or
    unparseable result is not a successful repair -- see
    _attempt_repair_one's own use of this."""
    try:
        proc = subprocess.run(
            [_ffprobe_for(ffmpeg_path), "-v", "error",
             "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=30,
        )
    except Exception:
        return False
    if proc.returncode != 0:
        return False
    try:
        duration = float(proc.stdout.strip())
    except (ValueError, TypeError):
        return False
    return duration > 0.0


def _mark_unrepairable(video_tmp_path: Path, final_path: Path) -> Optional[Path]:
    """The broken-footage half of an unrepairable outcome: the file
    that WOULD have become a real recording.mp4 (but never finished
    being one) is renamed, in place, to make that unmistakable at a
    glance in a file listing -- never deleted (this is still the only
    footage that exists of whatever was being recorded when the crash
    happened, however unplayable it turned out to be; deleting a
    user's data on a best-effort repair failure is not this feature's
    call to make). Returns the renamed path, or None if there was
    nothing to rename (video_tmp_path already gone somehow)."""
    if not video_tmp_path.is_file():
        return None
    corrupt_path = final_path.with_name(
        final_path.stem + CORRUPT_FILENAME_TAG + (final_path.suffix or ".mp4"))
    try:
        video_tmp_path.replace(corrupt_path)
        return corrupt_path
    except OSError:
        return None


def _display_name_for(final_path: Path) -> str:
    """The name a person actually recognizes their recording by, for
    the Logs entries scan_and_repair_orphaned_recordings() produces.
    Most recordings (both the Record screen's own manual recordings,
    and every screen_recording_start/stop step recorded during Play --
    see player.py's _start_play_recording) land at a file literally
    named "recording.mp4", one per task folder -- in that (common)
    case the folder name is what a person actually recognizes ("my
    login flow", not "recording.mp4"); anything else already has its
    own distinctive filename, used as-is (minus the extension)."""
    if final_path.name.lower() == "recording.mp4":
        return final_path.parent.name
    return final_path.stem


def _attempt_repair_one(marker_path: Path) -> dict:
    """The whole repair attempt for one orphaned marker: parse it,
    re-remux the broken video via ffmpeg (the well-established fix for
    "MP4 missing its moov atom" -- see scan_and_repair_orphaned_
    recordings's own docstring, just below, for the full "why" --
    copying every existing stream unchanged and asking ffmpeg to write
    a fresh, complete container around it), verify the result is
    genuinely playable, and
    either way remove the marker itself so the NEXT launch doesn't
    re-attempt an already-resolved (repaired or flagged-corrupt) case
    forever. Always returns a result dict -- {"outcome": "repaired" |
    "unrepairable", "display_name": str, "path": str} -- never raises;
    every failure mode this can hit (an unreadable/corrupt marker
    itself, a missing video file, no ffmpeg, ffmpeg erroring, an
    invalid result) is handled inline and folded into "unrepairable"
    rather than propagating."""
    try:
        info = json.loads(marker_path.read_text())
        video_tmp_path = Path(info["video_tmp_path"])
        final_path = Path(info["final_path"])
    except (OSError, ValueError, KeyError, TypeError):
        # The marker itself is unreadable -- there's no final_path to
        # even report a display name for. This is rare enough (the
        # marker is written by this same module's own start(), in one
        # single write_text call) that "drop the marker and move on"
        # is the right call -- nothing else can be done with it.
        try:
            marker_path.unlink(missing_ok=True)
        except OSError:
            pass
        return {"outcome": "unrepairable", "display_name": marker_path.name,
                "path": str(marker_path)}

    try:
        marker_path.unlink(missing_ok=True)
    except OSError:
        pass

    display_name = _display_name_for(final_path)
    ffmpeg_path = find_ffmpeg()
    size = video_tmp_path.stat().st_size if video_tmp_path.is_file() else 0

    def _fail() -> dict:
        _mark_unrepairable(video_tmp_path, final_path)
        return {"outcome": "unrepairable", "display_name": display_name, "path": str(final_path)}

    # A zero-byte (or missing) source file has nothing for ffmpeg to
    # even attempt to remux -- e.g. the crash happened the instant
    # after ffmpeg was launched, before it ever wrote a single frame.
    # Skipping straight to "unrepairable" here also matches this
    # feature's own test coverage for "genuinely unrecoverable": a
    # zero-byte stand-in never reaches (or needs) a real ffmpeg call.
    if size == 0 or ffmpeg_path is None:
        return _fail()

    try:
        proc = subprocess.run(
            [ffmpeg_path, "-y", "-i", str(video_tmp_path),
             "-c", "copy", "-movflags", "faststart", str(final_path)],
            capture_output=True, timeout=180,
        )
    except Exception:
        return _fail()

    if proc.returncode != 0 or not final_path.is_file():
        try:
            final_path.unlink(missing_ok=True)  # discard any partial output
        except OSError:
            pass
        return _fail()

    if not _is_valid_playable_video(final_path, ffmpeg_path):
        try:
            final_path.unlink(missing_ok=True)
        except OSError:
            pass
        return _fail()

    # Repaired successfully -- the temp file's own job is done (its
    # content now lives, finalized, at final_path).
    try:
        video_tmp_path.unlink(missing_ok=True)
    except OSError:
        pass
    return {"outcome": "repaired", "display_name": display_name, "path": str(final_path)}


def scan_and_repair_orphaned_recordings(search_dirs: List[Path]) -> List[dict]:
    """Run ONCE, at app launch (see webui_app.py's Api.__init__, right
    alongside schedule_persistence.load_scheduled_items()'s own reboot
    catch-up, which this deliberately mirrors) -- looks for any
    IN_PROGRESS_MARKER_SUFFIX marker files left behind under
    `search_dirs` (typically RECORDINGS_DIR and the effective Play
    Recordings dir) by a recording whose stop() never ran: the process
    was killed outright by a power loss, a forced shutdown, or an OS
    crash, with no chance for _stop_ffmpeg_gracefully's own graceful
    'q'-on-stdin to ask ffmpeg to finalize its own container. The
    result: a video_tmp_path file sitting on disk that LOOKS like a
    real, playable file (it has real bytes, a real duration's worth of
    frames) but is actually missing its own moov atom -- the index
    ffmpeg only writes once, right at the very end of a graceful
    shutdown -- and so won't open in most players despite otherwise
    being intact.

    The fix applied here is the well-established, standard one for
    exactly this situation: ask ffmpeg to re-remux the file (`-c copy`
    -- every existing audio/video stream copied through byte-for-byte,
    no re-encoding, so this is fast and lossless) while asking it to
    write a fresh, complete container (`-movflags faststart`) around
    that same stream data. This works whenever ffmpeg can still parse
    the existing stream data at all (true for the vast majority of
    "killed mid-recording" cases -- the frames already written are
    still valid H.264 data, only the container's own end-of-file index
    is what's missing) -- NOT a hand-rolled binary patch of the file's
    own bytes, which would be far more fragile and much harder to
    trust. The repaired output is then verified for real (not just
    "did ffmpeg exit 0") via ffprobe, confirming it reports a genuine,
    nonzero duration -- see _is_valid_playable_video.

    Each marker found produces exactly one outcome, logged by the
    caller via ActivityLog:
      - "repaired": the remux succeeded and ffprobe confirms a
        playable result at final_path. The marker is removed; nothing
        else is left behind.
      - "unrepairable": ffmpeg genuinely couldn't produce a playable
        result (missing/empty source, no ffmpeg available, ffmpeg
        itself erroring, or a remux that "succeeded" but still isn't
        actually playable) -- the broken footage is kept (renamed, via
        _mark_unrepairable, never deleted -- it's still the only
        record of whatever was captured) and the marker is removed
        either way, so this same doomed repair isn't re-attempted
        forever on every subsequent launch.

    Returns the list of per-marker outcome dicts (see
    _attempt_repair_one's own docstring for the exact shape) -- never
    raises; a `search_dirs` entry that doesn't exist, or that ffmpeg
    itself is entirely unavailable, is handled the same way every
    individual repair failure already is (folded into "unrepairable"
    for whichever marker was affected), never a reason to abort the
    whole scan."""
    results: List[dict] = []
    seen: set = set()
    for base in search_dirs:
        if base is None:
            continue
        base = Path(base)
        if not base.is_dir():
            continue
        for marker_path in base.rglob(f"*{IN_PROGRESS_MARKER_SUFFIX}"):
            resolved = marker_path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            results.append(_attempt_repair_one(marker_path))
    return results

