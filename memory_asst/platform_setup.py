"""
Platform setup fixes applied once per process.

The most common cause of "clicking the wrong coordinates" in pynput-based
tools on Windows is DPI virtualization: if the process isn't marked
DPI-aware, Windows silently scales coordinates (at 125%/150%/etc. display
scaling) between what pynput reports during recording and what actually
gets clicked during replay -- the two ends of the tool see different
coordinate spaces. Marking the process DPI-aware makes pynput report and
set *physical* pixel coordinates consistently in both directions.

This must be called before any mouse capture or playback happens, and
ideally as early as possible in the process lifetime (Windows ignores
DPI-awareness changes after the first window/monitor query happens).
"""

from __future__ import annotations

import platform
import sys

_applied = False


def ensure_dpi_awareness():
    global _applied
    if _applied or platform.system() != "Windows":
        return
    _applied = True
    try:
        import ctypes
        try:
            # PROCESS_PER_MONITOR_DPI_AWARE -- correct on multi-monitor
            # setups with different scaling per display.
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                # Fallback for older Windows without shcore (Windows 7).
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                print(
                    "Warning: could not set DPI awareness. If clicks land "
                    "at the wrong coordinates, check your display scaling "
                    "(Settings > Display > Scale) -- 100% avoids the issue "
                    "entirely.",
                    file=sys.stderr,
                )
    except Exception:
        pass
