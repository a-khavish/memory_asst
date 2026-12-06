# Native capture helpers (optional)

**Precompiled `capture.exe` is still included** in this folder -- no
build step needed. It was built and verified in this project's own dev
environment via a MinGW-w64 cross-compiler -- see "Verification
status" below for exactly what that checked. If you'd rather build it
yourself (or need to, on an architecture the included binary doesn't
cover), the build instructions are still below.

One small, optional native program lives in this folder: an
optional performance upgrade over the pynput-based `Recorder` for real
intermediate drag-path sampling. Nothing in `memory_asst` requires it
to be built; it has a documented, automatic fallback to plain pynput.

| File | Platform | Scope | Opt-in? |
|---|---|---|---|
| `capture.cpp` | Windows | Full mouse+keyboard capture (real drag paths via Raw Input) | Yes -- `Recorder(use_native=True)`. Not currently wired into the GUI's Record screen; reachable via the legacy CLI's `--native` flag only. |

Mouse-wheel/trackpad scroll is captured by this backend too, the same
way the default pynput-based `Recorder` captures it (see
`memory_asst/recorder.py`'s own module docstring, and
`memory_asst/events.py`'s own `ScrollEvent` docstring) -- direct wheel
capture, not a middle-click-drag gesture. `capture.cpp` already emits
a `"scroll"` wire message per `RI_MOUSE_WHEEL`/`RI_MOUSE_HWHEEL`
report, with `dx`/`dy` in the same sign convention pynput uses (see
that file's own comment on this); `native_bridge.py`'s own
`_handle_scroll` turns that message into a real `ScrollEvent`, the
same way `_handle_mouse_button` turns a `"mouse_button"` message into
a `ClickEvent`. No changes to `capture.cpp` itself were needed for
this -- the wire message was already there, just previously unused on
the Python side.


## Windows replay: SendInput-based cursor movement (`memory_asst/win32_input.py`)

A separate, related fix -- on the *replay* side this time, not
capture -- for a report that a click-and-drag in a modern Windows app
(the redesigned Windows 11 Paint specifically) drew only a single dot
instead of the actual shape, even though the exact same kind of drag
(dragging a scrollbar thumb) worked fine.

Root cause, confirmed by reading pynput's own Windows source
(`pynput/mouse/_win32.py`): button press/release already go through
`SendInput` -- a real, HID-level synthetic input event the whole
system recognizes, including modern apps built on newer input
pipelines (Windows 11's redesigned Paint, WinUI3/UWP apps, and others
using the Pointer Input APIs). But cursor *movement*
(`Controller._position_set`, backing every `mouse.position = ...` in
this project's own `player.py`) uses the older `SetCursorPos` instead
-- which warps the cursor and generates a legacy `WM_MOUSEMOVE`, but
doesn't feed the same synthetic-input pipeline `SendInput` does. A
synthetic press followed by `SetCursorPos`-driven movement can look,
to one of these apps, like the cursor teleported around while a
button happened to be down rather than a real continuous drag -- nothing
gets drawn beyond the initial press point. The same gap plausibly
affects scrolling too, since every `ScrollEvent` replay also sets
cursor position immediately before scrolling -- if the target app's
own notion of "where's the pointer" comes from the modern pipeline,
the wheel event can land on the wrong element even with an accurate
delta.

`memory_asst/win32_input.py` routes cursor movement through the exact
same `SendInput`/`MOUSEINPUT`/`INPUT` machinery pynput's own Windows
backend already uses for clicks -- imported directly from
`pynput._util.win32`, not redeclared, to avoid any risk of a subtly
different struct layout. `player.py`'s `_move_mouse` helper uses this
for every mouse position change during replay (clicks, drags, scrolls,
idle movement) automatically on Windows, falling back to pynput's own
setter everywhere else (a plain no-op on every other platform) or if
the Windows path fails for any reason.

**Verification status**: every struct field, constant, and API call
signature was cross-checked directly against pynput's own already-
proven usage in its source. The coordinate-normalization math (the
part most likely to have a subtle bug -- SendInput's absolute mode
needs pixel coordinates mapped to a 0..65535 range across the *entire*
virtual desktop, not just the primary monitor) has its own standalone
unit tests (`tests/test_win32_input.py`) covering the screen corners,
midpoint, a secondary-monitor-with-negative-origin case, adjacent-
pixel distinctness, and monotonicity across the full width. **Confirmed
fixed on real Windows 11**: the reported Paint drag now draws
correctly.

## Building

### Windows (`capture.cpp`)

1. Install the free **Build Tools for Visual Studio**
   (https://visualstudio.microsoft.com/downloads/ -> "Tools for Visual
   Studio" -> "Build Tools for Visual Studio") if you don't already have
   Visual Studio. During install, select the **"Desktop development with
   C++"** workload.
2. Open **"Developer Command Prompt for VS"** (search for it in the Start
   menu -- a plain PowerShell/cmd window won't have `cl.exe` on PATH).
3. `cd` into this `native/` folder and run `build.bat`.
4. Produces `capture.exe` in this same folder -- `memory_asst` looks for
   it at exactly that path, relative to the package.

**Verification status**: this project's own sandbox has no real Windows
machine, but the file was verified with a real MinGW-w64
cross-compiler (`g++-mingw-w64-x86-64`) rather than left as
review-only code:

- **Compiles and fully links** into a valid Windows PE32+ executable
  with zero warnings under `-Wall`.
- That cross-compile caught a real, previously-shipped bug: without
  explicit `UNICODE`/`_UNICODE` defines before `<windows.h>`, the
  Win32 API resolves to its ANSI (`A`) variants, which reject the
  `L"..."` wide-string literals already in the code -- meaning a bare
  `cl.exe` command-line build (exactly what `build.bat` does) would
  very likely have failed to compile at all. Visual Studio IDE
  *projects* define those two macros automatically via their own
  default settings, which is almost certainly why this went unnoticed
  until a bare command-line build was actually attempted. Fixed (see
  the comment right above `#include <windows.h>`).

If you build and run this for real, a report either way (worked /
didn't) would help close the remaining gap: exercising it against
real hardware on an actual Windows machine, which this project's own
sandbox has no way to do.

## Using `capture.exe` (the full Windows capture backend)

```
memory_asst record my_task --native
```

If `capture.exe` isn't found (not built yet, or you're not on
Windows), `record` prints a note and automatically falls back to
pynput -- nothing breaks, you just don't get the real-drag-path
improvement. Note this is currently reachable only through this
legacy CLI subcommand, not the GUI's Record screen.

## What this fixes vs. what it doesn't

| | pynput | native capture.exe (Windows, full) |
|---|---|---|
| Standard keys/mouse | Yes | Yes |
| Physical click-drag path (real mouse, or a touchpad's real left-click-and-move) | Correctly captured (see recorder.py's own fix for the capture_mouse_moves-gating-drags bug) | Full path from Raw Input samples |
| Mouse-wheel/trackpad scroll | Captured directly via `pynput.mouse.Listener`'s own `on_scroll` (see events.py's own `ScrollEvent`) | Captured directly from Raw Input's `RI_MOUSE_WHEEL`/`RI_MOUSE_HWHEEL` reporting -- see `native_bridge.py`'s own `_handle_scroll` |
| Multi-finger touchpad gestures (3-finger drag, pinch, tap-drag) | No | **Still no** -- see below |
| Volume/media keys, Print Screen | Yes | Yes |
| Brightness, Power, Sleep | No | **Still no** -- OS/firmware-level, not fixable in any userspace program |

`capture.cpp`'s horizontal-scroll support (`RI_MOUSE_HWHEEL`) -- the
original only ever checked `RI_MOUSE_WHEEL` (vertical), silently
dropping horizontal scroll entirely -- is used: the wire format's
`dx`/`dy` fields (see this file's own comment on the sign convention,
matching pynput's) are exactly what `native_bridge.py`'s
`_handle_scroll` reads into a `ScrollEvent`.

The multi-finger gesture case (the original bug report -- a touchpad
drag showing up as a burst of `<255>` key codes instead of a real
drag) is **not solved by any of this**. That requires subscribing to
the raw HID Digitizer usage page (0x0D, usage 0x05) on Windows (or
reimplementing libinput's own multi-touch gesture recognition from
raw evdev contacts on Linux) and decoding multi-contact touch reports
yourself -- a substantially deeper, driver/vendor-specific effort than
any of the above, and even then, replaying a captured gesture back
would need a virtual HID/driver-level component on every platform
(not achievable from ordinary userspace code in any language). See
this project's own discussion of that tradeoff for the full reasoning
on why it's intentionally out of scope. A **single-finger physical
click-and-drag** on a touchpad -- press the button, move, release --
already works correctly (via pynput on both platforms, or via
`capture.exe` on Windows), because that's ordinary mouse-shaped input
either way. It's specifically the *gesture-mode* interactions
(tap-to-drag, 3-finger drag, pinch, rotate) that a touchpad driver
synthesizes as something other than normal mouse messages, and that
synthesis happens below any of these hooks.
