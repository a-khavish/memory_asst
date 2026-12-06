"""
Optional Windows-only capture backend that reads from the compiled
native/capture.exe instead of pynput.

Why this exists: pynput's Windows mouse backend (WH_MOUSE_LL) only sees
button/wheel transitions, the same level of detail as click messages --
no intermediate movement. capture.exe uses Raw Input instead, which
delivers every movement sample between a button press and release, so a
drag can be reconstructed as a real path rather than inferred from two
points. See native/capture.cpp for the full rationale and its documented
limitation (multi-finger touchpad gestures still aren't decoded -- Windows
itself doesn't always deliver those as ordinary mouse messages).

This produces the exact same Event dataclasses recorder.py does
(ClickEvent, DragEvent, ScrollEvent, KeyEvent, TypedTextEvent), so
everything downstream -- describe.py, player.py, task.py -- works
unchanged regardless of which backend recorded the file. Scroll
capture mirrors recorder.py's own _on_scroll exactly: capture.cpp's
own wire protocol already emits a "scroll" message per RI_MOUSE_WHEEL/
RI_MOUSE_HWHEEL report, with dx/dy in the same sign convention pynput
uses (see capture.cpp's own comment on this) -- _handle_scroll below
just turns that wire message into a ScrollEvent the same way
_handle_mouse_button turns a "mouse_button" message into a ClickEvent.

This module never imports on its own if the native binary is missing;
callers should check `is_available()` first and fall back to the
pynput-based Recorder otherwise.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional

from .events import ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent, ElementContext
from .context import get_context_at, accessibility_available

NATIVE_EXE = Path(__file__).parent.parent / "native" / "capture.exe"

_DRAG_MIN_DISTANCE = 4  # drag-vs-click classification threshold, kept in sync with recorder.py
# Movement sampling: time-based, not distance-based -- see recorder.py's
# detailed comment on _PATH_MIN_INTERVAL_SECONDS for why. Note this
# module doesn't carry the SAME safety risk recorder.py's pynput path
# does (the actual OS hook here is native/capture.cpp, running outside
# Python entirely -- this class just reads its output stream on a
# background thread, which can't block the OS input pipeline the way a
# Python-side hook callback can). This cap is still worth keeping for
# recording file size and replay smoothness, just not for the same
# system-stability reason.
_PATH_MIN_INTERVAL_SECONDS = 0.015
_PATH_MAX_POINTS = 200_000  # safety cap, not a fidelity trade-off -- see recorder.py

# vk (decimal) -> human name for keys this bridge can label. Anything not
# listed here falls back to "<vk_NNN>", matching the "<N>"-style vendor
# code convention describe.py/player.py already know how to flag as
# low-confidence / unplayable (see _VENDOR_KEYCODE_RE in both files --
# this bridge's fallback format is deliberately compatible with that).
_VK_NAMES = {
    0x08: "backspace", 0x09: "tab", 0x0D: "enter", 0x1B: "esc",
    0x20: "space", 0x21: "page_up", 0x22: "page_down", 0x23: "end",
    0x24: "home", 0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down",
    0x2C: "print_screen", 0x2D: "insert", 0x2E: "delete",
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
    0x5B: "cmd", 0x5C: "cmd",  # left/right Windows key
    0x14: "caps_lock", 0x90: "num_lock", 0x91: "scroll_lock", 0x13: "pause",
    0xAD: "media_volume_mute", 0xAE: "media_volume_down", 0xAF: "media_volume_up",
    0xB0: "media_next", 0xB1: "media_previous", 0xB2: "media_stop",
    0xB3: "media_play_pause",
}
for _i in range(12):  # F1..F12
    _VK_NAMES[0x70 + _i] = f"f{_i + 1}"
for _i in range(10):  # digits 0-9
    _VK_NAMES[0x30 + _i] = chr(ord("0") + _i)
for _i in range(26):  # letters A-Z
    _VK_NAMES[0x41 + _i] = chr(ord("a") + _i)

_MODIFIER_VKS = {0x10, 0xA0, 0xA1, 0x11, 0xA2, 0xA3, 0x12, 0xA4, 0xA5}
_MODIFIER_CANONICAL = {
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
}


def is_available() -> bool:
    """Whether the compiled native binary exists. Callers should check
    this (and sys.platform == 'win32') before using NativeCaptureBridge,
    and fall back to the pynput-based Recorder otherwise."""
    return sys.platform == "win32" and NATIVE_EXE.exists()


class NativeCaptureBridge:
    """Drop-in alternative to the pynput-driven parts of Recorder. Spawns
    capture.exe, reads its JSON-line stream on a background thread, and
    builds the same Event list Recorder.start()/stop() would."""

    def __init__(self, capture_context: bool = True,
                 capture_mouse_events: bool = True, capture_keyboard_events: bool = True):
        self.capture_context = capture_context and accessibility_available()
        # Same two master on/off switches as Recorder's own
        # capture_mouse_events/capture_keyboard_events (see that
        # class's own docstring on them) -- gated once, centrally, in
        # _handle_message below, rather than in each _handle_* method
        # individually, since every wire message already funnels
        # through that one dispatch point regardless of type.
        self.capture_mouse_events = capture_mouse_events
        self.capture_keyboard_events = capture_keyboard_events
        self._proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._events: List = []
        self._lock = threading.Lock()
        self._t0: Optional[float] = None  # local time.monotonic() at native "ready"

        self._held_modifiers: set = set()
        self._held_nonprintable_key: Optional[str] = None
        self._pending_press: dict = {}
        self._drag_paths: dict = {}
        self._pending_text: List[str] = []
        self._pending_text_start_t: Optional[float] = None
        self._pending_text_times: List[float] = []
        self._pending_move_path: List[List[float]] = []

    def start(self):
        if not NATIVE_EXE.exists():
            raise FileNotFoundError(
                f"{NATIVE_EXE} not found. Build it first: see native/build.bat "
                f"(requires a Windows machine with MSVC -- this binary can't "
                f"be built or run outside Windows)."
            )
        self._events = []
        self._proc = subprocess.Popen(
            [str(NATIVE_EXE)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
        )
        ready_line = self._proc.stdout.readline()
        if not ready_line or json.loads(ready_line).get("type") != "ready":
            raise RuntimeError("capture.exe did not start correctly")
        self._t0 = time.monotonic()

        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

    def stop(self) -> List:
        if self._proc is not None:
            self._proc.terminate()
            self._proc.wait(timeout=2)
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=2)
        self._flush_pending_text()
        with self._lock:
            self._flush_pending_move_locked()
            # Any button still held when we stopped never got a matching
            # release -- log the press itself instead of dropping it
            # silently, same as Recorder.stop() does for the pynput path.
            for button, (pt, px, py, pctx) in self._pending_press.items():
                self._events.append(ClickEvent(t=pt, x=px, y=py, button=button,
                                                 pressed=True, context=pctx))
            self._pending_press = {}
            self._drag_paths = {}
            return list(self._events)

    # -- internal ------------------------------------------------------

    def _now(self) -> float:
        return time.monotonic() - self._t0

    def _read_loop(self):
        for line in self._proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            self._handle_message(msg)

    def _lookup_context(self, x: int, y: int) -> Optional[ElementContext]:
        if not self.capture_context:
            return None
        try:
            return get_context_at(x, y)
        except Exception:
            return None

    def _handle_message(self, msg: dict):
        mtype = msg.get("type")
        if mtype == "key":
            if not self.capture_keyboard_events:
                return
            self._handle_key(msg)
        elif mtype == "mouse_button":
            if not self.capture_mouse_events:
                return
            self._handle_mouse_button(msg)
        elif mtype == "mouse_move":
            if not self.capture_mouse_events:
                return
            self._handle_mouse_move(msg)
        elif mtype == "scroll":
            if not self.capture_mouse_events:
                return
            self._handle_scroll(msg)

    def _handle_scroll(self, msg: dict):
        """A "scroll" wire message from capture.cpp's own RI_MOUSE_WHEEL/
        RI_MOUSE_HWHEEL reporting -- dx/dy are already in the same sign
        convention recorder.py's own _on_scroll (pynput path) uses, so
        this is a direct translation, not a reinterpretation. Same
        chronological append-to-self._events approach as every other
        handler here -- interleaves with clicks/drags/moves/keys in
        capture order, same as the pynput backend."""
        x, y = int(msg["x"]), int(msg["y"])
        dx, dy = float(msg.get("dx", 0.0)), float(msg.get("dy", 0.0))
        t = self._now()
        with self._lock:
            self._flush_pending_move_locked()
            ctx = self._lookup_context(x, y)
            self._events.append(ScrollEvent(t=t, x=x, y=y, dx=dx, dy=dy, context=ctx))

    def _handle_mouse_move(self, msg: dict):
        x, y = int(msg["x"]), int(msg["y"])
        t = self._now()
        with self._lock:
            if self._pending_press:
                for button in self._pending_press:
                    path = self._drag_paths.setdefault(button, [])
                    if path and t - path[-1][0] < _PATH_MIN_INTERVAL_SECONDS:
                        continue
                    if len(path) < _PATH_MAX_POINTS:
                        path.append([t, float(x), float(y)])
                return

            # No button held: free movement. Same sampling as a drag
            # path; flushed into a MoveEvent whenever a click, middle-
            # click gesture, or key event interrupts it (see
            # _flush_pending_move).
            if self._pending_move_path:
                if t - self._pending_move_path[-1][0] < _PATH_MIN_INTERVAL_SECONDS:
                    return
                if len(self._pending_move_path) >= _PATH_MAX_POINTS:
                    return
            self._pending_move_path.append([t, float(x), float(y)])

    def _flush_pending_move_locked(self):
        if len(self._pending_move_path) >= 2:
            last_x, last_y = self._pending_move_path[-1][1], self._pending_move_path[-1][2]
            self._events.append(MoveEvent(
                t=self._pending_move_path[0][0],
                path=self._pending_move_path,
                context=self._lookup_context(last_x, last_y),
            ))
        self._pending_move_path = []

    def _handle_mouse_button(self, msg: dict):
        x, y, button, pressed = int(msg["x"]), int(msg["y"]), msg["button"], msg["pressed"]
        # Middle click is treated as an ordinary click/drag now, the
        # same as left/right -- it used to be intercepted here for
        # special middle-click-drag "autoscroll gesture" handling (see
        # this module's own docstring); gone now that scroll is
        # captured directly via _handle_scroll above.
        with self._lock:
            self._flush_pending_move_locked()
            if pressed:
                ctx = self._lookup_context(x, y)
                self._pending_press[button] = (self._now(), x, y, ctx)
                self._drag_paths[button] = [[self._now(), float(x), float(y)]]
                return

            press = self._pending_press.pop(button, None)
            path = self._drag_paths.pop(button, [])
            end_ctx = self._lookup_context(x, y)
            if press is None:
                self._events.append(ClickEvent(t=self._now(), x=x, y=y,
                                                 button=button, pressed=False, context=end_ctx))
                return

            press_t, press_x, press_y, press_ctx = press

            max_deviation = 0.0
            for _, px, py in path:
                max_deviation = max(max_deviation, abs(px - press_x), abs(py - press_y))
            max_deviation = max(max_deviation, abs(x - press_x), abs(y - press_y))

            if max_deviation >= _DRAG_MIN_DISTANCE:
                if not path or path[-1][1] != x or path[-1][2] != y:
                    path.append([self._now(), float(x), float(y)])
                self._events.append(DragEvent(
                    t=press_t, start_x=press_x, start_y=press_y, end_x=x, end_y=y,
                    button=button, path=path, start_context=press_ctx, end_context=end_ctx,
                ))
            else:
                self._events.append(ClickEvent(t=press_t, x=press_x, y=press_y,
                                                 button=button, pressed=True, context=press_ctx))
                self._events.append(ClickEvent(t=self._now(), x=x, y=y,
                                                 button=button, pressed=False, context=end_ctx))

    def _handle_key(self, msg: dict):
        vk = int(msg["vk"])
        pressed = bool(msg["pressed"])
        name = _VK_NAMES.get(vk, f"<vk_{vk}>")

        with self._lock:
            self._flush_pending_move_locked()
            if vk in _MODIFIER_VKS:
                canonical = _MODIFIER_CANONICAL[vk]
                if pressed:
                    self._held_modifiers.add(canonical)
                else:
                    self._held_modifiers.discard(canonical)
                self._events.append(KeyEvent(t=self._now(), key=name, pressed=pressed))
                return

            blocking_mods = self._held_modifiers - {"shift"}
            printable = _is_printable_name(name)
            is_vendor_code = name.startswith("<vk_")

            if pressed and blocking_mods:
                self._flush_pending_text_locked()
                # Suppress OS auto-repeat only for unresolvable vendor
                # codes -- a real key held down, or fast repeated taps,
                # must each still be recorded individually, or legitimate
                # repeats (e.g. holding an arrow key) get silently lost.
                if is_vendor_code and name == self._held_nonprintable_key:
                    return
                self._held_nonprintable_key = name
                self._events.append(KeyEvent(t=self._now(), key=name, pressed=True,
                                              modifiers=sorted(blocking_mods)))
                return

            if pressed and printable and not blocking_mods:
                if not self._pending_text:
                    self._pending_text_start_t = self._now()
                self._pending_text.append(_shift_adjust(name, "shift" in self._held_modifiers))
                self._pending_text_times.append(self._now())
                return

            if pressed:
                if is_vendor_code and name == self._held_nonprintable_key:
                    return
                self._held_nonprintable_key = name
                self._flush_pending_text_locked()
                self._events.append(KeyEvent(t=self._now(), key=name, pressed=True))
                return

            # release
            if name == self._held_nonprintable_key:
                self._held_nonprintable_key = None
            # A combo release (e.g. releasing "S" while Ctrl is still
            # held) must be recorded even though the key itself is
            # "printable" -- otherwise playback presses it via the combo
            # branch above but never releases it. Mirrors the fix applied
            # to recorder.py's _on_key_release for the same underlying gap.
            if blocking_mods:
                self._events.append(KeyEvent(t=self._now(), key=name, pressed=False,
                                              modifiers=sorted(blocking_mods)))
            elif not printable:
                self._events.append(KeyEvent(t=self._now(), key=name, pressed=False))

    def _flush_pending_text_locked(self):
        if self._pending_text:
            self._events.append(TypedTextEvent(
                t=self._pending_text_start_t, text="".join(self._pending_text),
                char_times=list(self._pending_text_times),
            ))
            self._pending_text = []
            self._pending_text_times = []
            self._pending_text_start_t = None

    def _flush_pending_text(self):
        with self._lock:
            self._flush_pending_text_locked()


def _is_printable_name(name: str) -> bool:
    return len(name) == 1 and name.isprintable()


def _shift_adjust(ch: str, shifted: bool) -> str:
    if not shifted:
        return ch
    if ch.isalpha():
        return ch.upper()
    shift_map = {"1": "!", "2": "@", "3": "#", "4": "$", "5": "%",
                 "6": "^", "7": "&", "8": "*", "9": "(", "0": ")"}
    return shift_map.get(ch, ch)
