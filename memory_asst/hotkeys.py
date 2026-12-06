"""
User-configurable start/stop hotkeys.

Defaults live in code (DEFAULT_START / DEFAULT_STOP). A user override, if
any, is persisted to a small JSON config file in the user's home directory
and takes precedence. `get_start_hotkey()` / `get_stop_hotkey()` are what
recorder.py actually calls -- they always resolve to "override if set,
else default", so the rest of the app never has to know whether a hotkey
is custom or default.

CANDIDATES is a curated, numbered list of combos chosen to avoid common
application shortcuts (see the comment above the list for the reasoning).
The CLI (`memory_asst hkstart -u` / `hkstop -u`) lets the user pick one by
number rather than typing a raw pynput hotkey string.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

# Full renumber, in section order (Record -> Play -> Queue), each time
# a new action was added -- rather than just appending new numbers
# forever, which would eventually scatter related actions across
# unrelated digits. Three-modifier (Ctrl+Alt+Shift) combos are almost
# never claimed by ordinary apps; F-keys (an earlier scheme) are
# heavily overloaded by laptop Fn-lock behavior, game-capture overlays
# (NVIDIA/AMD, Discord, Steam), and various IDEs/browsers, any of which
# can install its own keyboard hook ahead of ours with no way for an
# ordinary process to detect or override that -- which is why Shift+N
# combos replaced them in the first place.
#
# Every default below is a LETTER, not a digit or punctuation mark --
# confirmed directly (real X11 key synthesis against a real
# pynput.keyboard.GlobalHotKeys listener, not just read from pynput's
# docs) that holding Shift while pressing a digit or punctuation key
# produces a *different* character than the unshifted one (e.g. Shift+1
# sends '!', not '1'), and pynput's own combo-matching in GlobalHotKeys
# compares against the literal character the hotkey string names --
# it never fires, on any platform, for any digit- or punctuation-based
# Ctrl+Alt+Shift+X combo, which is exactly what every default in this
# scheme used to be. Letters don't have this problem: pynput's Listener
# already canonicalizes letter case before matching (Shift+q still
# matches a 'q' binding), which was already true for Save Queue's own
# original 'q' default -- the only one of the original eleven that
# ever actually worked. See hotkey_process.py's own matching code for
# the equivalent fix on Skip/Previous's separate tap-counting listener,
# which had the exact same bug for the same underlying reason.
DEFAULT_RECORD_TOGGLE = "<ctrl>+<alt>+<shift>+r"         # Record -- start/stop (same key, see _hotkey_record_toggle)
DEFAULT_CANCEL_RECORD = "<ctrl>+<alt>+<shift>+c"        # Cancel (recording)
# "b" for [B]reak -- a standalone pause, usable at any point during any
# live Recording for any reason (not specific to Screen IR, which now
# just uses this same toggle itself -- see webui_app.py's
# _hotkey_screen_ir_toggle -- to pause automatically before opening its
# own window, same one key either way).
DEFAULT_RECORD_PAUSE_RESUME = "<ctrl>+<alt>+<shift>+b"  # Pause/Resume (Record section) -- same key, see _hotkey_record_pause_resume
DEFAULT_PLAY_TOGGLE = "<ctrl>+<alt>+<shift>+p"           # Play -- start/stop (same key, see _hotkey_play_toggle)
DEFAULT_PAUSE_RESUME_PLAY = "<ctrl>+<alt>+<shift>+a"    # Pause/Resume (Play section)
DEFAULT_SAVE_TO_QUEUE = "<ctrl>+<alt>+<shift>+v"        # Save to Queue
DEFAULT_QUEUE_TOGGLE = "<ctrl>+<alt>+<shift>+u"          # Play Tasks -- start/stop (same key, see _hotkey_queue_toggle)
DEFAULT_PAUSE_RESUME_QUEUE = "<ctrl>+<alt>+<shift>+z"   # Pause/Resume (Queue section)
DEFAULT_SAVE_QUEUE = "<ctrl>+<alt>+<shift>+q"           # Save Queue

# Legacy defaults -- no longer bound to anything in ACTIONS below, kept
# only as fallback values for anyone whose saved hotkeys.json still has
# a customized "stop_hotkey"/"stop_play_hotkey"/"stop_queue_hotkey"
# from before Start and Stop merged into one toggle each (see
# get_hotkey's own legacy-fallback handling). Never shown in the
# Customize Hotkeys UI, never itself assignable to a new action.
_LEGACY_DEFAULT_STOP = "<ctrl>+<alt>+<shift>+t"
_LEGACY_DEFAULT_STOP_PLAY = "<ctrl>+<alt>+<shift>+o"
_LEGACY_DEFAULT_STOP_QUEUE = "<ctrl>+<alt>+<shift>+x"

# NOT part of the press-once scheme above -- these are counted by how
# many times the final key is *tapped while Ctrl+Alt+Shift stays held*
# (1 tap = skip/go back 1 task, 2 taps = 2 tasks, ...), a fundamentally
# different listening mechanism (see hotkey_process.py) built directly
# on the raw press/release stream rather than GlobalHotKeys, which has
# no concept of "count taps within a hold session" at all. "." and ","
# were originally picked to mirror the next/previous-track convention
# most media players and OSes already use (>/< being Shift+./Shift+,)
# -- but that convention *relies on* the Shift-remapping this scheme
# otherwise has to avoid (">"/"<" only exist as Shift+"."/Shift+","),
# so it was never actually reachable through this tap-counting
# listener's own char-matching either, for the same root reason as
# every digit default above. Letters again, mnemonic where reasonable
# (K for sKip, J sitting next to K on a QWERTY row for Previous, the
# same left/right-hand pairing "," and "." originally had).
DEFAULT_SKIP_QUEUE = "<ctrl>+<alt>+<shift>+k"           # Skip (Queue section) -- tap-counted
DEFAULT_PREV_QUEUE = "<ctrl>+<alt>+<shift>+j"           # Previous (Queue section) -- tap-counted

# NOT part of either scheme above -- these drive Edit Task's own
# "record a real mouse/keyboard action" flow (see webui_app.py's
# begin_special_action_recording and friends), a fundamentally
# different kind of hotkey than every other one in this file: the
# other 13 each map directly to one button/action that either fires
# immediately or (Skip/Previous) counts taps, but this pair's target
# only exists for the brief window Edit Task is actually waiting on
# it -- outside that window, both are simply no-ops (see
# _hotkey_special_action_toggle/_cancel's own "idle -> do nothing"
# guard), never conflicting with anything else in the app.
#
# Bare F5/F6, deliberately with no modifiers at all -- the one
# exception to every other default in this file being a three-
# modifier combo specifically to avoid colliding with ordinary
# software. That tradeoff doesn't apply the same way here: this pair
# is only ever "armed" for the short, deliberate window between
# choosing "Insert Mouse/Keyboard Events" and actually pressing it,
# with the person's full attention already on this app (having just
# read a confirmation dialog explaining exactly what to press) --
# not something held in the background indefinitely the way Record's
# own hotkey is. F5 in particular is also just the more natural,
# expected key for a start/stop *recording* action; both are still
# fully customizable via Customize Hotkeys, same as every other entry
# in ACTIONS below, for anyone who does hit a real conflict.
DEFAULT_SPECIAL_ACTION_TOGGLE = "<f5>"   # Start/stop recording a Mouse/Keyboard Events step
DEFAULT_SPECIAL_ACTION_CANCEL = "<f6>"   # Cancel that same recording

# "Screen IR" -- the single toggle that starts/stops/cancels the freeze-
# screen Image Recognition capture flow (see overlay.py's screen_ir_*
# functions and events.py's ImageRecognitionEvent), armed only while a
# normal Recording session is already in progress -- same overall shape
# as DEFAULT_SPECIAL_ACTION_TOGGLE above (a toggle that's a no-op
# outside its one valid window), but this one lives inside live
# Recording rather than Edit Task, so it gets an ordinary three-modifier
# letter combo like every other Recording/Play/Queue action, not a bare
# F-key. "i" for [I]mage recognition is the next unclaimed letter in
# this scheme (see CANDIDATES below for which letters are already
# spoken for).
DEFAULT_SCREEN_IR_TOGGLE = "<ctrl>+<alt>+<shift>+i"   # Screen IR -- start/stop/cancel
# Deliberately NOT "t" for [T]ext -- confirmed as a real, not just
# theoretical, collision risk: "t" is _LEGACY_DEFAULT_STOP's own value
# (the retired stop_hotkey action, before it merged into
# record_toggle -- see that mapping's own comment below). If someone's
# saved config still has an explicit old stop_hotkey value from before
# that merge, get_hotkey's own legacy-fallback lookup would apply it to
# record_toggle TODAY, meaning "t" could still be live for a different
# action than this one for such a person. "g" has no such history
# anywhere in this file (active or legacy) -- see CANDIDATES below.
DEFAULT_OCR_TEXT_TOGGLE = "<ctrl>+<alt>+<shift>+g"   # OCR Text -- start/stop/cancel

# Cancels an in-flight Screen IR "Test now" run (both the ordinary
# near-instant static match test and the scroll-search variant) via a
# GLOBAL hotkey rather than requiring a mouse click on the wizard's own
# in-window Cancel button -- deliberately global because the
# scroll-search variant moves the real mouse to scroll_point once and
# then blindly scrolls whatever is under the cursor on every tick, so
# clicking a Cancel button risks the very next scroll tick firing
# against the wizard window itself instead of the intended target app;
# a keyboard press doesn't move the mouse and has no such problem. "s"
# for [S]top -- deliberately NOT "t" for [T]est, which would have been
# the more obvious mnemonic pick: "t" is _LEGACY_DEFAULT_STOP's own
# value (see that constant's own comment), and
# test_all_action_defaults_are_mutually_distinct (test_hotkeys.py)
# already, deliberately, enforces every CURRENT action's default being
# disjoint from every RETIRED/legacy default too, precisely so a
# dormant legacy config value can never silently resurrect itself onto
# an unrelated action via get_hotkey's own legacy-fallback lookup --
# same reasoning DEFAULT_OCR_TEXT_TOGGLE's own comment already
# documents for why IT also avoided "t".
DEFAULT_CANCEL_TEST_NOW = "<ctrl>+<alt>+<shift>+s"   # Screen IR -- cancel Test Now

CONFIG_PATH = Path.home() / ".memory_asst" / "config.json"


@dataclass
class Candidate:
    hotkey: str    # pynput GlobalHotKeys format, e.g. "<ctrl>+<alt>+<shift>+r"
    label: str     # human-readable, e.g. "Ctrl+Alt+Shift+R"


# Chosen to be unlikely to collide with mainstream software:
#   - Ctrl+Alt+Shift+<letter>: three-modifier combos are almost never
#     claimed by ordinary apps.
#   - Ctrl+Alt+Scroll Lock / Pause: essentially unused keys on modern
#     keyboards, confirmed to actually fire via real X11 key synthesis
#     against a real pynput.keyboard.GlobalHotKeys listener.
# Avoided on purpose: anything using a bare letter with one modifier
# (Ctrl+S, Ctrl+Q, Ctrl+A/C/V/Z/etc, Alt+F4-adjacent keys) -- those are
# exactly the kind of thing that collides with real app shortcuts, which
# is what caused the original Ctrl+S bug this tool used to have.
#
# Deliberately LETTERS, not digits or punctuation, for every
# Ctrl+Alt+Shift+X entry here -- see DEFAULT_START's own comment above
# for why: holding Shift changes which character a digit or
# punctuation key actually sends (Shift+1 sends '!', not '1'), so a
# hotkey string naming the unshifted character never matches what
# pynput's GlobalHotKeys actually receives, on any platform. Every
# digit/punctuation candidate this list used to offer was, in
# practice, silently unusable -- picking one from this list did
# nothing when pressed, with no error anywhere to explain why.
#
# Ctrl+Alt+F9..F12 (an earlier version of this list) were removed --
# also directly tested against a real listener, and unlike every combo
# below, Ctrl+Alt+<any F-key> never actually fired (bare <f9> alone,
# and Alt+<f9> alone, both worked fine in the same test; specifically
# adding a *second* modifier on top of Ctrl+Alt+F-key is what broke).
# Since that couldn't be confirmed reliable and every letter-based
# combo below could be, offering F-keys as an option here was removed
# rather than left in unverified.
CANDIDATES: List[Candidate] = [
    Candidate("<ctrl>+<alt>+<shift>+r", "Ctrl+Alt+Shift+R"),
    Candidate("<ctrl>+<alt>+<shift>+t", "Ctrl+Alt+Shift+T"),
    Candidate("<ctrl>+<alt>+<shift>+c", "Ctrl+Alt+Shift+C"),
    Candidate("<ctrl>+<alt>+<shift>+p", "Ctrl+Alt+Shift+P"),
    Candidate("<ctrl>+<alt>+<shift>+o", "Ctrl+Alt+Shift+O"),
    Candidate("<ctrl>+<alt>+<shift>+a", "Ctrl+Alt+Shift+A"),
    Candidate("<ctrl>+<alt>+<shift>+v", "Ctrl+Alt+Shift+V"),
    Candidate("<ctrl>+<alt>+<shift>+u", "Ctrl+Alt+Shift+U"),
    Candidate("<ctrl>+<alt>+<shift>+x", "Ctrl+Alt+Shift+X"),
    Candidate("<ctrl>+<alt>+<shift>+z", "Ctrl+Alt+Shift+Z"),
    Candidate("<ctrl>+<alt>+<shift>+q", "Ctrl+Alt+Shift+Q"),
    Candidate("<ctrl>+<alt>+<shift>+k", "Ctrl+Alt+Shift+K"),
    Candidate("<ctrl>+<alt>+<shift>+j", "Ctrl+Alt+Shift+J"),
    Candidate("<ctrl>+<alt>+<shift>+m", "Ctrl+Alt+Shift+M"),
    Candidate("<ctrl>+<alt>+<shift>+n", "Ctrl+Alt+Shift+N"),
    Candidate("<ctrl>+<alt>+<shift>+b", "Ctrl+Alt+Shift+B"),
    Candidate("<ctrl>+<alt>+<shift>+g", "Ctrl+Alt+Shift+G"),
    Candidate("<ctrl>+<alt>+<shift>+i", "Ctrl+Alt+Shift+I"),
    Candidate("<ctrl>+<alt>+<scroll_lock>", "Ctrl+Alt+Scroll Lock"),
    Candidate("<ctrl>+<alt>+<pause>", "Ctrl+Alt+Pause"),
]


def _load_raw() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(CONFIG_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def _save_raw(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))


def get_start_hotkey() -> str:
    return _load_raw().get("start_hotkey", DEFAULT_RECORD_TOGGLE)


def get_stop_hotkey() -> str:
    return _load_raw().get("stop_hotkey", _LEGACY_DEFAULT_STOP)


def get_cancel_record_hotkey() -> str:
    return _load_raw().get("cancel_record_hotkey", DEFAULT_CANCEL_RECORD)


def get_play_hotkey() -> str:
    return _load_raw().get("play_hotkey", DEFAULT_PLAY_TOGGLE)


def get_stop_play_hotkey() -> str:
    return _load_raw().get("stop_play_hotkey", _LEGACY_DEFAULT_STOP_PLAY)


def get_pause_resume_play_hotkey() -> str:
    return _load_raw().get("pause_resume_play_hotkey", DEFAULT_PAUSE_RESUME_PLAY)


def get_save_to_queue_hotkey() -> str:
    return _load_raw().get("save_to_queue_hotkey", DEFAULT_SAVE_TO_QUEUE)


def get_play_queue_hotkey() -> str:
    return _load_raw().get("play_queue_hotkey", DEFAULT_QUEUE_TOGGLE)


def get_stop_queue_hotkey() -> str:
    return _load_raw().get("stop_queue_hotkey", _LEGACY_DEFAULT_STOP_QUEUE)


def get_pause_resume_queue_hotkey() -> str:
    return _load_raw().get("pause_resume_queue_hotkey", DEFAULT_PAUSE_RESUME_QUEUE)


def get_save_queue_hotkey() -> str:
    return _load_raw().get("save_queue_hotkey", DEFAULT_SAVE_QUEUE)


def get_skip_queue_hotkey() -> str:
    return _load_raw().get("skip_queue_hotkey", DEFAULT_SKIP_QUEUE)


def get_prev_queue_hotkey() -> str:
    return _load_raw().get("prev_queue_hotkey", DEFAULT_PREV_QUEUE)


def label_for(hotkey: str) -> str:
    for c in CANDIDATES:
        if c.hotkey == hotkey:
            return c.label
    return hotkey  # fall back to raw pynput string if it's not a known candidate


def final_key_char(hotkey: str) -> str:
    """Extracts the plain character a pynput combo string ends in --
    "<ctrl>+<alt>+<shift>+k" -> "k". Used to configure the Skip/Previous
    tap-counting listener (see hotkey_process.py), which needs to know
    which literal character to watch taps of, separately from the
    fixed Ctrl+Alt+Shift hold requirement."""
    return hotkey.rsplit("+", 1)[-1]


def parse_hotkey_combo(hotkey: str):
    """Splits a pynput combo string ("<ctrl>+<alt>+<shift>+i", or a
    modifier-less one like "<f5>") into (modifier_names, final_key) --
    modifier_names a set of plain names ("ctrl"/"alt"/"shift"/"cmd",
    already stripped of the "<>" wrapping and lowercased) and
    final_key the plain trailing character/name (same normalization
    final_key_char already applies, just also lowercased here since
    recorder.py's own hotkey-scrubbing matches case-insensitively
    against recorded KeyEvent.key). Used by recorder.py's own
    Recorder._strip_all_configured_hotkeys to know exactly which keys
    make up each of this app's own configured hotkeys, so it can
    recognize -- and only remove -- a genuine, complete occurrence of
    one in a raw recording, never a bare modifier press by itself."""
    parts = hotkey.split("+")
    final_key = parts[-1].strip("<>").lower()
    modifiers = {p.strip("<>").lower() for p in parts[:-1]}
    return modifiers, final_key


def set_start_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["start_hotkey"] = hotkey
    _save_raw(cfg)


def set_stop_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["stop_hotkey"] = hotkey
    _save_raw(cfg)


def set_cancel_record_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["cancel_record_hotkey"] = hotkey
    _save_raw(cfg)


def set_play_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["play_hotkey"] = hotkey
    _save_raw(cfg)


def set_stop_play_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["stop_play_hotkey"] = hotkey
    _save_raw(cfg)


def set_pause_resume_play_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["pause_resume_play_hotkey"] = hotkey
    _save_raw(cfg)


def set_save_to_queue_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["save_to_queue_hotkey"] = hotkey
    _save_raw(cfg)


def set_play_queue_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["play_queue_hotkey"] = hotkey
    _save_raw(cfg)


def set_stop_queue_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["stop_queue_hotkey"] = hotkey
    _save_raw(cfg)


def set_pause_resume_queue_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["pause_resume_queue_hotkey"] = hotkey
    _save_raw(cfg)


def set_save_queue_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["save_queue_hotkey"] = hotkey
    _save_raw(cfg)


def set_skip_queue_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["skip_queue_hotkey"] = hotkey
    _save_raw(cfg)


def set_prev_queue_hotkey(hotkey: str) -> None:
    cfg = _load_raw()
    cfg["prev_queue_hotkey"] = hotkey
    _save_raw(cfg)


def reset_start_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("start_hotkey", None)
    _save_raw(cfg)


def reset_stop_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("stop_hotkey", None)
    _save_raw(cfg)


def reset_cancel_record_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("cancel_record_hotkey", None)
    _save_raw(cfg)


def reset_play_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("play_hotkey", None)
    _save_raw(cfg)


def reset_stop_play_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("stop_play_hotkey", None)
    _save_raw(cfg)


def reset_pause_resume_play_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("pause_resume_play_hotkey", None)
    _save_raw(cfg)


def reset_save_to_queue_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("save_to_queue_hotkey", None)
    _save_raw(cfg)


def reset_play_queue_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("play_queue_hotkey", None)
    _save_raw(cfg)


def reset_stop_queue_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("stop_queue_hotkey", None)
    _save_raw(cfg)


def reset_pause_resume_queue_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("pause_resume_queue_hotkey", None)
    _save_raw(cfg)


def reset_save_queue_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("save_queue_hotkey", None)
    _save_raw(cfg)


def reset_skip_queue_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("skip_queue_hotkey", None)
    _save_raw(cfg)


def reset_prev_queue_hotkey() -> None:
    cfg = _load_raw()
    cfg.pop("prev_queue_hotkey", None)
    _save_raw(cfg)


def is_start_customized() -> bool:
    return "start_hotkey" in _load_raw()


def is_stop_customized() -> bool:
    return "stop_hotkey" in _load_raw()


def is_cancel_record_customized() -> bool:
    return "cancel_record_hotkey" in _load_raw()


def is_play_customized() -> bool:
    return "play_hotkey" in _load_raw()


def is_stop_play_customized() -> bool:
    return "stop_play_hotkey" in _load_raw()


def is_pause_resume_play_customized() -> bool:
    return "pause_resume_play_hotkey" in _load_raw()


def is_save_to_queue_customized() -> bool:
    return "save_to_queue_hotkey" in _load_raw()


def is_play_queue_customized() -> bool:
    return "play_queue_hotkey" in _load_raw()


def is_stop_queue_customized() -> bool:
    return "stop_queue_hotkey" in _load_raw()


def is_pause_resume_queue_customized() -> bool:
    return "pause_resume_queue_hotkey" in _load_raw()


def is_save_queue_customized() -> bool:
    return "save_queue_hotkey" in _load_raw()


def is_skip_queue_customized() -> bool:
    return "skip_queue_hotkey" in _load_raw()


def is_prev_queue_customized() -> bool:
    return "prev_queue_hotkey" in _load_raw()


def candidate_by_number(n: int) -> Optional[Candidate]:
    idx = n - 1
    if 0 <= idx < len(CANDIDATES):
        return CANDIDATES[idx]
    return None


class TapCountedHotkeyState:
    """Pure state machine for the Skip/Previous tap-counting scheme --
    deliberately has no pynput dependency at all, so its logic is
    testable without a real display or actual OS key events. Ordinary
    hotkeys (everything else in this module) fire once per completed
    press; this is different -- while Ctrl+Alt+Shift are all held, each
    tap of the final key (skip_key or prev_key) increments a count, and
    the accumulated count only fires once, the moment any of the three
    modifiers is released (ending the "hold session").

    handle_press/handle_release take an abstract description of what
    happened -- a modifier name ("ctrl"/"alt"/"shift") xor a character
    -- rather than real pynput Key objects, so hotkey_process.py's raw
    listener is just a thin adapter translating actual OS key events
    into these calls. Returns (action, count) exactly when a hold
    session completes with at least one tap; None otherwise (including
    every ordinary keypress that isn't part of this scheme at all --
    it's purely observational and never needs to suppress or interfere
    with normal typing)."""

    def __init__(self, skip_key: str, prev_key: str, skip_action: str, prev_action: str):
        self.skip_key = skip_key
        self.prev_key = prev_key
        self.skip_action = skip_action
        self.prev_action = prev_action
        self.modifiers_held = {"ctrl": False, "alt": False, "shift": False}
        self.active_key: Optional[str] = None
        self.count = 0

    def _all_modifiers_held(self) -> bool:
        return all(self.modifiers_held.values())

    def handle_press(self, modifier: Optional[str] = None, char: Optional[str] = None):
        if modifier is not None:
            self.modifiers_held[modifier] = True
            return None
        if not self._all_modifiers_held():
            return None
        if char not in (self.skip_key, self.prev_key):
            return None
        if self.active_key is not None and self.active_key != char:
            # Switched from tapping one to the other mid-session --
            # restart the count for whichever one is being tapped now
            # rather than mixing the two into one ambiguous total.
            self.count = 0
        self.active_key = char
        self.count += 1
        return None

    def handle_release(self, modifier: Optional[str] = None):
        if modifier is None:
            return None
        was_all_held = self._all_modifiers_held()
        self.modifiers_held[modifier] = False
        if was_all_held and not self._all_modifiers_held():
            return self._finalize()
        return None

    def _finalize(self):
        result = None
        if self.count > 0 and self.active_key is not None:
            action = self.skip_action if self.active_key == self.skip_key else self.prev_action
            result = (action, self.count)
        self.active_key = None
        self.count = 0
        return result


# -- Full customization (webui's own Customize Hotkeys section) -------------
#
# Everything above (CANDIDATES, the per-action get_X/set_X pairs) backs
# the original CLI-only "pick one of a curated list by number" flow.
# The webui's own Customize Hotkeys section goes further -- typing an
# arbitrary combo, not just picking from a fixed list -- which needs
# its own parsing (turn what someone typed into pynput's own
# "<ctrl>+<alt>+<shift>+r" format) and display formatting (the reverse,
# for showing a currently-set combo back to them, including a custom
# one that was never one of CANDIDATES to begin with -- label_for()
# above only recognizes an exact CANDIDATES match, which a value typed
# in wouldn't be).
#
# ACTIONS is the single source of truth for "which 13 hotkeys exist,
# what are they called, what's their default" -- both the webui's
# Customize Hotkeys section and get_initial_state's own hotkeys dict
# (see webui_app.py) iterate this rather than hand-listing all 13
# twice over.

@dataclass
class HotkeyAction:
    key: str            # e.g. "record" -- matches _HOTKEY_ACTION_HANDLERS in webui_app.py
    label: str           # e.g. "Record"
    default: str          # pynput format, e.g. "<ctrl>+<alt>+<shift>+r"
    tap_counted: bool = False  # Skip/Previous -- see TapCountedHotkeyState
    # False only for special_action_toggle/_cancel -- see
    # DEFAULT_SPECIAL_ACTION_TOGGLE's own comment for why a bare F5/F6
    # (no modifier at all) is an acceptable, deliberate exception for
    # that one pair specifically, unlike every other action here.
    # parse_user_combo's own "must include a modifier" check (the
    # thing that would otherwise reject saving either of these two
    # back with their own actual default) reads this per-action,
    # rather than that check being an unconditional rule with no way
    # to say "except for these two" at all.
    requires_modifier: bool = True


ACTIONS: List[HotkeyAction] = [
    HotkeyAction("record_toggle", "Record -- start/stop", DEFAULT_RECORD_TOGGLE),
    HotkeyAction("cancel_record", "Cancel (recording)", DEFAULT_CANCEL_RECORD),
    HotkeyAction("record_pause_resume", "Pause/Resume (recording)", DEFAULT_RECORD_PAUSE_RESUME),
    HotkeyAction("play_toggle", "Play -- start/stop", DEFAULT_PLAY_TOGGLE),
    HotkeyAction("pause_resume_play", "Pause/Resume (Play section)", DEFAULT_PAUSE_RESUME_PLAY),
    HotkeyAction("save_to_queue", "Save to Queue", DEFAULT_SAVE_TO_QUEUE),
    HotkeyAction("queue_toggle", "Play Tasks (Queue section) -- start/stop", DEFAULT_QUEUE_TOGGLE),
    HotkeyAction("pause_resume_queue", "Pause/Resume (Queue section)", DEFAULT_PAUSE_RESUME_QUEUE),
    HotkeyAction("save_queue", "Save Queue", DEFAULT_SAVE_QUEUE),
    HotkeyAction("skip_queue", "Skip (Queue section) -- tap-counted", DEFAULT_SKIP_QUEUE, tap_counted=True),
    HotkeyAction("prev_queue", "Previous (Queue section) -- tap-counted", DEFAULT_PREV_QUEUE, tap_counted=True),
    HotkeyAction("special_action_toggle", "Record Mouse/Keyboard Events -- start/stop",
                 DEFAULT_SPECIAL_ACTION_TOGGLE, requires_modifier=False),
    HotkeyAction("special_action_cancel", "Record Mouse/Keyboard Events -- cancel",
                 DEFAULT_SPECIAL_ACTION_CANCEL, requires_modifier=False),
    HotkeyAction("screen_ir_toggle", "Screen IR -- start/stop/cancel",
                 DEFAULT_SCREEN_IR_TOGGLE),
    HotkeyAction("cancel_test_now", "Screen IR -- cancel Test Now",
                 DEFAULT_CANCEL_TEST_NOW),
]

# ocr_text_toggle retired from here (Option A -- see this session's
# own design discussion): match type (appearance vs. text) is now
# chosen INSIDE the Screen IR wizard itself, per step, once a region
# is actually selected, rather than by which of two separate hotkeys
# was pressed to start it. _hotkey_ocr_text_toggle in webui_app.py is
# now a permanent no-op regardless of this hotkey being pressed
# directly; removing the action here (rather than just leaving a
# dead, rebindable entry) is what actually stops it from showing in
# the Customize Hotkeys UI at all -- see the comment on
# _LEGACY_START_STOP_CONFIG_KEYS just below for the same "never shown
# in the UI, but the config key itself is still recognized" pattern
# already established for exactly this kind of retirement, which
# ocr_text_toggle_hotkey below now also follows: anyone who'd already
# customized it keeps that saved value sitting harmlessly unused,
# rather than it being silently discarded.

# Actions retired in favor of a single toggle each (see ACTIONS above:
# record_toggle replaces record+stop_record, play_toggle replaces
# play+stop_play, queue_toggle replaces play_queue+stop_queue) -- kept
# here, mapped to their still-recognized legacy config keys, purely so
# get_hotkey's own legacy-fallback lookup (see that function) can find
# a value someone customized before this merge shipped. Never shown in
# the Customize Hotkeys UI (that only ever iterates ACTIONS above) and
# never written to again -- once a toggle action is explicitly
# saved/reset, its own real config key takes over and these are never
# consulted again for it.
_LEGACY_START_STOP_CONFIG_KEYS = {
    "record_toggle": ("start_hotkey", "stop_hotkey"),
    "play_toggle": ("play_hotkey", "stop_play_hotkey"),
    "queue_toggle": ("play_queue_hotkey", "stop_queue_hotkey"),
}

_CONFIG_KEY_FOR_ACTION = {
    "record_toggle": "record_toggle_hotkey",
    "cancel_record": "cancel_record_hotkey",
    "record_pause_resume": "record_pause_resume_hotkey",
    "play_toggle": "play_toggle_hotkey",
    "pause_resume_play": "pause_resume_play_hotkey",
    "save_to_queue": "save_to_queue_hotkey",
    "queue_toggle": "queue_toggle_hotkey",
    "pause_resume_queue": "pause_resume_queue_hotkey",
    "save_queue": "save_queue_hotkey",
    "skip_queue": "skip_queue_hotkey",
    "prev_queue": "prev_queue_hotkey",
    "special_action_toggle": "special_action_toggle_hotkey",
    "special_action_cancel": "special_action_cancel_hotkey",
    "screen_ir_toggle": "screen_ir_toggle_hotkey",
    "ocr_text_toggle": "ocr_text_toggle_hotkey",
    "cancel_test_now": "cancel_test_now_hotkey",
}


def get_hotkey(action_key: str) -> str:
    """Generic getter, dispatching by action key rather than one
    hand-written function per action -- see ACTIONS above. The
    per-action get_X_hotkey() functions above still exist (recorder.py
    and the CLI call them directly, by name, which reads better at
    each of those specific call sites than a generic lookup would);
    this is the one the webui's Customize Hotkeys section actually
    uses, since it needs to loop over all these generically.

    For a merged toggle action (record_toggle/play_toggle/queue_toggle
    -- see ACTIONS's own comment on why these used to be two separate
    actions), falls back to whatever was customized for the OLD
    "start"-side action before the merge if the new toggle's own key
    was never explicitly set -- so someone who'd customized, say,
    their Record hotkey to something other than the default keeps
    using that same key for the new combined toggle, rather than
    silently reverting to the default the moment this merge ships.
    Only the "start"-side legacy key is consulted (never the "stop"-
    side one, even if only stop was customized): the two could
    disagree, and there's no principled way to pick a winner other
    than treating start as the more likely one to have been
    deliberately customized -- the stop hotkey is more often left at
    its default in practice."""
    action = next((a for a in ACTIONS if a.key == action_key), None)
    if action is None:
        raise KeyError(f"Unknown hotkey action: {action_key!r}")
    config_key = _CONFIG_KEY_FOR_ACTION[action_key]
    raw = _load_raw()
    if config_key in raw:
        return raw[config_key]
    legacy = _LEGACY_START_STOP_CONFIG_KEYS.get(action_key)
    if legacy is not None:
        legacy_start_key, _legacy_stop_key = legacy
        if legacy_start_key in raw:
            return raw[legacy_start_key]
    return action.default


def set_hotkey(action_key: str, hotkey: str) -> None:
    """Generic setter -- see get_hotkey's own docstring for why this
    exists alongside (not instead of) the per-action set_X_hotkey()
    functions above."""
    if action_key not in _CONFIG_KEY_FOR_ACTION:
        raise KeyError(f"Unknown hotkey action: {action_key!r}")
    cfg = _load_raw()
    cfg[_CONFIG_KEY_FOR_ACTION[action_key]] = hotkey
    _save_raw(cfg)


def reset_hotkey(action_key: str) -> None:
    """Removes any override for this one action, falling back to its
    default again -- deliberately just deletes the key rather than
    writing the default's own value back in, so a later default change
    (a new app version choosing a better one) still takes effect for
    anyone who never customized this specific action.

    For a merged toggle action, also clears its legacy "start"-side
    config key (see get_hotkey's own docstring on that fallback) --
    without this, resetting a toggle whose key was never explicitly
    re-saved since the merge would fall right back through to that old
    pre-merge customization instead of the actual current default,
    which isn't what "reset to default" means."""
    if action_key not in _CONFIG_KEY_FOR_ACTION:
        raise KeyError(f"Unknown hotkey action: {action_key!r}")
    cfg = _load_raw()
    cfg.pop(_CONFIG_KEY_FOR_ACTION[action_key], None)
    legacy = _LEGACY_START_STOP_CONFIG_KEYS.get(action_key)
    if legacy is not None:
        legacy_start_key, _legacy_stop_key = legacy
        cfg.pop(legacy_start_key, None)
    _save_raw(cfg)


def is_default(action_key: str) -> bool:
    raw = _load_raw()
    config_key = _CONFIG_KEY_FOR_ACTION[action_key]
    if config_key in raw:
        return False
    legacy = _LEGACY_START_STOP_CONFIG_KEYS.get(action_key)
    if legacy is not None:
        legacy_start_key, _legacy_stop_key = legacy
        if legacy_start_key in raw:
            return False
    return True


# Recognized modifier names a typed combo can use -- "cmd" covers both
# the Windows key and macOS Command, matching pynput's own naming for
# it (there's no separate "win"/"super" name in pynput; it's the same
# <cmd> key on every platform pynput runs on).
VALID_MODIFIERS = ("ctrl", "alt", "shift", "cmd")

# Recognized *named* final keys (anything not a single plain letter) a
# typed combo can end in -- deliberately excludes bare digits (0-9) and
# punctuation entirely, not just discouraging them: seeDEFAULT_START's
# own comment above for why Shift+<those> never actually fires, and
# since this scheme requires at least one modifier (almost always
# including Shift, to stay a rare-enough combo -- see CANDIDATES'
# own comment on collision avoidance), allowing someone to type a
# combo that's silently unusable would just reintroduce the exact bug
# this whole scheme was redesigned to get away from. A letter (a-z) is
# always allowed as the final key and isn't listed here explicitly.
VALID_NAMED_KEYS = (
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "f13", "f14", "f15", "f16", "f17", "f18", "f19", "f20",
    "space", "tab", "enter", "esc", "backspace", "delete", "insert",
    "home", "end", "page_up", "page_down", "up", "down", "left", "right",
    "scroll_lock", "pause", "caps_lock", "print_screen",
)

_MODIFIER_ORDER = {"ctrl": 0, "alt": 1, "shift": 2, "cmd": 3}
_MODIFIER_DISPLAY = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Cmd"}
_NAMED_KEY_DISPLAY = {
    "f1": "F1", "f2": "F2", "f3": "F3", "f4": "F4", "f5": "F5", "f6": "F6",
    "f7": "F7", "f8": "F8", "f9": "F9", "f10": "F10", "f11": "F11", "f12": "F12",
    "f13": "F13", "f14": "F14", "f15": "F15", "f16": "F16", "f17": "F17",
    "f18": "F18", "f19": "F19", "f20": "F20",
    "space": "Space", "tab": "Tab", "enter": "Enter", "esc": "Esc",
    "backspace": "Backspace", "delete": "Delete", "insert": "Insert",
    "home": "Home", "end": "End", "page_up": "Page Up", "page_down": "Page Down",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "scroll_lock": "Scroll Lock", "pause": "Pause",
    "caps_lock": "Caps Lock", "print_screen": "Print Screen",
}


def parse_user_combo(raw: str, require_modifier: bool = True) -> "tuple[str, str]":
    """Turns what someone actually typed (e.g. "Ctrl + Alt + Shift + R",
    any case, extra spaces, whatever) into pynput's own
    "<ctrl>+<alt>+<shift>+r" format. Returns (pynput_format, error) --
    exactly one of the two is ever non-empty: a successfully parsed
    combo with an empty error, or an empty string with a human-readable
    reason it wasn't accepted. Deliberately rejects, rather than just
    warning about, every combination already confirmed unusable (see
    VALID_NAMED_KEYS's own comment) -- there's no reason to let someone
    save a hotkey that can never actually fire.

    require_modifier=False for the one deliberate exception in this
    whole scheme -- special_action_toggle/_cancel's own bare F5/F6
    defaults (see HotkeyAction.requires_modifier) -- callers pass this
    through from that per-action flag rather than it being hardcoded
    here by action name, which this function has no notion of at all.
    """
    parts = [p.strip().lower() for p in raw.split("+") if p.strip()]
    if not parts:
        return "", "Enter a key combination."

    modifiers = []
    final_key = None
    for part in parts:
        if part in VALID_MODIFIERS:
            if part in modifiers:
                return "", f'"{_MODIFIER_DISPLAY[part]}" is repeated -- each modifier can only appear once.'
            modifiers.append(part)
        elif final_key is not None:
            return "", (f'Only one final (non-modifier) key is allowed -- already have '
                        f'"{final_key}", then got "{part}" too.')
        elif len(part) == 1 and part.isalpha():
            final_key = part
        elif part in VALID_NAMED_KEYS:
            final_key = part
        elif part.isdigit() or (len(part) == 1 and not part.isalnum()):
            return "", (f'"{part}" can\'t be used as the final key: holding Shift changes '
                        f"which character a digit or punctuation key sends (Shift+1 sends "
                        f'"!", not "1"), so a combo naming one directly can never actually '
                        f"fire. Use a letter instead.")
        else:
            return "", f'"{part}" isn\'t a recognized key name -- see the list above.'

    if final_key is None:
        return "", "A combination needs one final key, not just modifiers on their own."
    if not modifiers and require_modifier:
        return "", ("Include at least one modifier (Ctrl/Alt/Shift/Cmd) -- a bare key with "
                    "no modifier would fire on every ordinary keystroke.")

    modifiers.sort(key=lambda m: _MODIFIER_ORDER[m])
    final_token = final_key if (len(final_key) == 1) else f"<{final_key}>"
    combo = "".join(f"<{m}>+" for m in modifiers) + final_token
    return combo, ""


def format_hotkey_for_display(hotkey: str) -> str:
    """The reverse of parse_user_combo -- "<ctrl>+<alt>+<shift>+r" ->
    "Ctrl+Alt+Shift+R". Works for *any* valid pynput combo string, not
    just an exact CANDIDATES match (unlike label_for above, which was
    only ever built for the curated-list CLI flow and falls back to
    showing the raw pynput string verbatim for anything else) -- a
    custom-typed combo needs to display just as cleanly as a default
    one does.
    """
    parts = [p for p in hotkey.split("+") if p]
    display_parts = []
    for part in parts:
        bare = part.strip("<>").lower()
        if bare in _MODIFIER_DISPLAY:
            display_parts.append(_MODIFIER_DISPLAY[bare])
        elif bare in _NAMED_KEY_DISPLAY:
            display_parts.append(_NAMED_KEY_DISPLAY[bare])
        elif len(bare) == 1:
            display_parts.append(bare.upper())
        else:
            display_parts.append(bare)  # unrecognized -- show as-is rather than hide it
    return "+".join(display_parts)
