"""
Runs the global-hotkey listener in its own OS process, completely
separate from the main app.

Why: a hotkey listener that shares a process (and Python interpreter,
and GIL) with everything else the app is doing can, at least in
principle, be starved or delayed by whatever else that process is busy
with -- most notably here, the Player's tight loop of synthetic mouse/
keyboard injection while a task is playing, which is exactly the moment
Stop matters most. Running the listener in a dedicated process that
does nothing else removes that as a variable entirely: this process's
only job, every millisecond it exists, is watching for these key
combinations.

This does NOT fix interference from *other* applications' own
low-level keyboard hooks sitting in front of ours in the OS's hook
chain (a real possibility no ordinary, non-elevated process can detect
or override) -- no amount of process isolation on our side changes
what Windows delivers to us. It does eliminate our own process as a
possible cause.

Two listeners run concurrently in this same process:
  - pynput.keyboard.GlobalHotKeys for every ordinary "press this combo
    once, fire once" hotkey (Record, Play, Stop, ...).
  - A raw pynput.keyboard.Listener for Skip/Previous specifically,
    which is a fundamentally different kind of hotkey: instead of
    firing once per press, it counts how many times the final key
    (. for Skip, , for Previous) is tapped *while* Ctrl+Alt+Shift stay
    held down, and fires only once, with that count, the moment the
    modifiers are released. GlobalHotKeys has no concept of "count taps
    within a hold session" -- it can only fire once per completed
    combo -- so this needed its own listener built directly on the raw
    press/release stream instead.

IPC: a multiprocessing.Queue, one direction (child -> parent). The
child puts an (action_name, count) tuple on the queue every time
something fires -- count is always 1 for the GlobalHotKeys actions,
and whatever was actually tapped for Skip/Previous; the parent reads
it and dispatches to the real handler on the pywebview main thread.
"""

from __future__ import annotations

import sys

from .diagnostics import log_lifecycle_event


def _run_tap_counted_listener(action_queue, skip_key: str, prev_key: str,
                               skip_action: str, prev_action: str):
    """Starts (non-blocking -- pynput.keyboard.Listener runs its own
    background thread) a raw listener that adapts real OS key events
    into calls on a TapCountedHotkeyState (see hotkeys.py -- that's
    where the actual counting logic lives, kept pynput-free so it's
    unit-testable). Returns the Listener so the caller can keep a
    reference (and could stop() it later, though in practice this
    process's lifetime is the listener's lifetime -- the parent just
    terminates the whole process on shutdown/restart).
    """
    from pynput import keyboard as kb
    from . import hotkeys as _hotkeys

    state = _hotkeys.TapCountedHotkeyState(skip_key, prev_key, skip_action, prev_action)

    def modifier_name(key):
        if key in (kb.Key.ctrl_l, kb.Key.ctrl_r, kb.Key.ctrl):
            return "ctrl"
        if key in (kb.Key.alt_l, kb.Key.alt_r, kb.Key.alt, getattr(kb.Key, "alt_gr", None)):
            return "alt"
        if key in (kb.Key.shift_l, kb.Key.shift_r, kb.Key.shift):
            return "shift"
        return None

    def on_press(key):
        mod = modifier_name(key)
        if mod is not None:
            state.handle_press(modifier=mod)
            return
        # .lower(): the exact same reason pynput's own Listener.canonical()
        # lowercases letters before matching an ordinary GlobalHotKeys
        # combo -- Shift being held (which this whole scheme requires)
        # means the OS delivers the *uppercase* character for a letter
        # key, and skip_key/prev_key are always configured as their
        # lowercase form (see hotkeys.py's DEFAULT_SKIP_QUEUE/
        # DEFAULT_PREV_QUEUE and final_key_char). Without this, taps
        # never matched anything -- confirmed directly against a real
        # X11 listener, not just reasoned about.
        char = getattr(key, "char", None)
        result = state.handle_press(char=char.lower() if char else None)
        if result is not None:
            try:
                action_queue.put(result)
            except Exception:
                pass

    def on_release(key):
        mod = modifier_name(key)
        if mod is None:
            return
        result = state.handle_release(modifier=mod)
        if result is not None:
            try:
                action_queue.put(result)
            except Exception:
                pass

    listener = kb.Listener(on_press=on_press, on_release=on_release)
    listener.start()
    return listener


def run_hotkey_process(action_queue, hotkey_map: dict, tap_counted_config: dict = None) -> None:
    """Entry point for the child process. `hotkey_map` is
    {combo_string: action_name} for the ordinary press-once hotkeys.
    `tap_counted_config`, if given, is
    {"skip_key": ".", "prev_key": ",", "skip_action": "skip_queue",
    "prev_action": "prev_queue"} for the Skip/Previous tap-counting
    listener. Runs until the process is terminated by the parent
    (Process.terminate()) -- there's no clean way to ask a
    GlobalHotKeys listener to return from inside its own callback, so
    the parent owns shutdown instead of this function trying to.
    """
    log_lifecycle_event(f"run_hotkey_process: entered, hotkey_map has {len(hotkey_map)} entries, "
                         f"tap_counted_config={'present' if tap_counted_config else 'None'}")
    try:
        from pynput import keyboard as kb
    except ImportError as e:
        # No pynput in the child (shouldn't happen if the parent could
        # import it, but fail quietly rather than crash-looping) --
        # the parent's watchdog will notice this process exiting and
        # can decide whether to retry.
        log_lifecycle_event(f"run_hotkey_process: pynput import FAILED in child: {e!r} -- exiting")
        return

    def make_handler(action_name):
        def handler():
            try:
                action_queue.put((action_name, 1))
            except Exception:
                pass
        return handler

    mapping = {combo: make_handler(action) for combo, action in hotkey_map.items()}
    if not mapping:
        log_lifecycle_event("run_hotkey_process: WARNING -- mapping is EMPTY, "
                             "no ordinary hotkeys will ever fire")

    if tap_counted_config:
        try:
            _run_tap_counted_listener(
                action_queue,
                tap_counted_config["skip_key"], tap_counted_config["prev_key"],
                tap_counted_config["skip_action"], tap_counted_config["prev_action"],
            )
            log_lifecycle_event("run_hotkey_process: tap-counted listener started OK")
        except Exception as e:
            log_lifecycle_event(f"run_hotkey_process: tap-counted listener FAILED: {e!r}")
            print(f"hotkey_process: tap-counted listener failed: {e}", file=sys.stderr)

    try:
        listener = kb.GlobalHotKeys(mapping)
        listener.start()
        # Logged AFTER start() returns, not before -- start() is what
        # actually installs the low-level hook (via a background
        # thread pynput itself manages); a real, not just theoretical,
        # failure to install (e.g. the OS refusing the hook, or some
        # other process's own hook already occupying the slot in a way
        # that trips this one up) would raise from HERE, not from the
        # constructor call on the line above.
        log_lifecycle_event("run_hotkey_process: GlobalHotKeys listener.start() succeeded -- hook installed")
        listener.join()
        log_lifecycle_event("run_hotkey_process: listener.join() returned -- listener stopped, process about to exit")
    except Exception as e:
        # Surfaced to the persistent log file now, not just stderr --
        # see log_lifecycle_event's own docstring for why stderr alone
        # stopped being enough once this process started launching via
        # pythonw.exe specifically (no console, no stderr destination
        # at all for that print to even reach).
        log_lifecycle_event(f"run_hotkey_process: GlobalHotKeys listener FAILED: {e!r}")
        print(f"hotkey_process: listener failed: {e}", file=sys.stderr)

