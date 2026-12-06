"""
A small, dependency-free, persistent diagnostic log shared across
otherwise-unrelated parts of this app (currently: hotkey_process.py's
own child process, webui_app.py's own Api class, and sound.py's own
global sound-playing thread).

Why this exists as its own module rather than living inside
hotkey_process.py (where log_lifecycle_event was originally added):
sound.py has nothing conceptually to do with hotkeys, and importing
hotkey_process.py from sound.py just to reuse one small logging
function would be a strange, backwards dependency -- sound.py would
end up pulling in pynput-related code paths it has no actual use for.
A separate, genuinely generic module both can import from instead
keeps each of those two modules only depending on what they actually
need.

The actual motivation for writing to a FILE at all, rather than just
stderr: stderr is invisible in an ordinary windowed launch of this app
(no attached console), and became even less reachable once this app
started experimenting with pointing subprocess/multiprocessing spawns
at pythonw.exe specifically (no console, no stderr destination at all)
for other reasons. A real, reported bug -- a Python console window
appearing unexpectedly during playback -- was investigated for several
turns based on reasoning about the code alone, and it was only this
persistent log, shared by everything that might be involved, that
finally produced concrete, timestamped evidence able to rule theories
in or out with real confidence instead of more guessing.
"""

from __future__ import annotations


def log_lifecycle_event(message: str) -> None:
    """Best-effort, append-only diagnostic log at
    ~/.memory_asst/hotkey_debug.log (the filename predates this
    module -- kept as-is rather than renamed, so existing
    instructions/reports pointing someone at that specific filename
    stay valid; this log's own scope has simply grown beyond hotkeys
    specifically since). Every line is timestamped and (by convention,
    not enforced here) prefixed by its own caller with a short source
    tag (e.g. "sound:", "hotkey_process:") so multiple different
    subsystems logging into the same shared file stay distinguishable
    from each other.

    Never allowed to raise -- a logging failure must never be why a
    *different*, real bug goes unreported, and several of this
    function's own callers run on threads/processes whose entire job
    is something else (watching for keypresses, playing a sound) where
    an unhandled exception here would be a needless way to lose that
    job entirely."""
    try:
        import time
        from pathlib import Path
        log_path = Path.home() / ".memory_asst" / "hotkey_debug.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
    except Exception:
        pass
