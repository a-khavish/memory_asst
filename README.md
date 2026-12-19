<div align="center">

<img src="docs/images/banner.png" alt="Memory Assist" width="820" />

<h1>Memory Assist</h1>

<p><strong>Record anything you do on your PC — clicks, typing, scrolling, and the pauses in between — then replay it once, a hundred times, or on a schedule.</strong></p>

<p>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-6366f1" />
  <img alt="Platforms" src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-8b5cf6" />
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-7c3aed" />
  <img alt="Tests" src="https://img.shields.io/badge/tests-2%2C400%2B%20passing-34e39a" />
</p>

</div>

---

I kept doing the same clicking over and over — the same forms, the same file
shuffling, the same five-minute routine every morning — and I wanted something
that could just watch me do it once and then do it for me after that. So I
built Memory Assist.

You press record, do the thing normally, press stop. It saves what you did as a
**task** you can replay. It also writes out a plain-English log of every step,
which you can open up, rename, correct, or rearrange — so it's not a black box
you have to re-record every time something small changes.

The package, the pip name and the terminal command are all `memory_asst` (one
word, no vowel in "asst"). **Memory Assist** is just how it's spelled out loud.

> **A note on what this is.** It records *your own* keyboard and mouse input, on
> *your own* machine, only while *you* have started a recording, and it shows a
> countdown and a visible indicator the whole time. It is not monitoring
> software and I have no interest in it becoming any. If you want it to run
> against someone else's machine without them knowing, this is the wrong
> project.

---

<a id="wayland-note"></a>

## ⚠️ Please read this if you're on Linux

**If your desktop uses Wayland, this app cannot work. Not partially — at all.**

Wayland deliberately prevents any application from seeing input sent to
other windows. It's a core security property of the protocol, not a
permission you can grant, a setting you can change, or something I can
work around. Since recording your input across other applications is the
entire point of this tool, that's fatal:

- recording captures nothing
- global hotkeys never fire
- playback can't type into other applications

The app's own window opens and works perfectly, which is exactly what
makes this confusing — everything looks fine until you press record and
get an empty task back. The app now detects this at startup and says so
up front instead of letting you find out the hard way.

Check which session you're in:

```bash
echo $XDG_SESSION_TYPE
```

If that says `wayland`, you need an X11 session. **This affects Ubuntu
25.10 and 26.04 LTS in particular**, which ship GNOME with no X11
session at all. The X server itself is still packaged, so installing a
desktop that still offers an X11 session — XFCE, MATE, Cinnamon, or KDE
Plasma's X11 session — and selecting it at the login screen is the usual
route:

```bash
sudo apt install xubuntu-desktop   # then pick the Xfce session at login
```

I'm not going to pretend this is a small caveat. Wayland is the default
on most current distributions, and on those machines this tool is
unusable until you switch sessions. A Wayland-native capture path would
mean reading `/dev/input/event*` through evdev, bypassing the display
server entirely — technically possible, requires `input` group
membership, and pynput's non-X11 backend handles keyboard only, so mouse
clicks still wouldn't record. It's a real feature, not a patch, and it
isn't built. If you want it, say so in an issue and I'll know it's worth
doing.

X11 sessions are unaffected and everything works normally there.

---

<a id="windows-note"></a>

## ⚠️ Please read this if you're on Windows

**I develop and test this on Linux. I do not own a Windows machine.**

I want to be straight about that instead of letting you find out the hard way:

- Everything **cross-platform** — recording, playback, image recognition, OCR,
  scheduling, queues, the whole UI — is tested properly, and the test suite
  (2,400+ tests) runs real input capture and injection, not mocks.
- Everything **Windows-specific** is written carefully against Microsoft's own
  documented APIs, and its logic is unit-tested — but it has **never actually
  been executed on a real Windows machine.** That covers:
    - the Registry "run at login" entry (`autostart.py`)
    - Start Menu / desktop `.lnk` shortcut creation (`shortcut.py`)
    - `SendInput`-based input injection (`win32_input.py`)
    - WASAPI loopback audio capture for screen recording
    - closing the launching console window during uninstall
    - the WinForms window icon

So: it *should* work on Windows. I've done the work to make it work. But I
genuinely can't promise it does, because I've never watched it run there.

**If you try it on Windows, I'd really appreciate hearing how it went** — even a
one-line "worked fine" is useful, because right now I have zero data points.
[Open an issue](../../issues/new) and say what Windows version you're on and
what did or didn't work. If something's broken, a screenshot or the text from
the Logs section helps a lot. macOS is in a similar boat, though it's closer to
Linux so I'm less worried about it.

---

## Contents

- [Read this first if you're on Linux (Wayland)](#wayland-note)
- [Read this first if you're on Windows](#windows-note)
- [What it looks like](#what-it-looks-like)
- [Installing](#installing)
- [Your first task, start to finish](#your-first-task-start-to-finish)
- [The sections, one by one](#the-sections-one-by-one)
    - [Record](#record) · [Play](#play) · [Describe](#describe) · [Edit Task](#edit-task)
    - [Screen IR & OCR Text](#screen-ir--ocr-text) · [Variables & Capture Text](#variables--capture-text)
    - [Conditionals](#conditionals-if--else-if--else) · [Loops](#loops-repeat)
    - [Queue](#queue) · [Schedule](#schedule)
    - [Hotkeys](#hotkeys) · [Manage](#manage-import--export)
    - [Screen Recording](#screen-recording) · [Logs](#logs)
    - [Expose API & Public Access](#expose-api--public-access) · [Settings](#settings) · [Account](#account)
- [Uninstalling](#uninstalling)
- [Command line](#command-line)
- [When things go wrong](#when-things-go-wrong)
- [How it works under the hood](#how-it-works-under-the-hood)
- [Running the tests](#running-the-tests)
- [Contributing & feedback](#contributing--feedback)
- [License](#license)

---

## What it looks like

<div align="center">
<img src="docs/images/app-tour.gif" alt="A walkthrough of Record, Play, Manage, Logs and Schedule" width="80%" />
</div>

There's a dark theme and a light theme (toggle at the bottom of the sidebar),
and the layout reflows all the way down to a phone screen — which matters if you
turn on the network features and drive it from your phone.

<div align="center">
<img src="docs/images/screenshot-manage.png" alt="Manage tasks, dark theme" width="49%" />
<img src="docs/images/screenshot-manage-light.png" alt="Manage tasks, light theme" width="49%" />
<br/><br/>
<img src="docs/images/screenshot-play.png" alt="The Play screen" width="49%" />
<img src="docs/images/screenshot-logs.png" alt="The activity log" width="49%" />
<br/><br/>
<img src="docs/images/screenshot-mobile.png" alt="The same UI on a phone" width="24%" />
<img src="docs/images/screenshot-docs.png" alt="The built-in documentation window" width="70%" />
</div>

There's a full documentation window built into the app too — the Docs link in
the sidebar, or `memory_asst --doc` from a terminal. It covers every feature in
more depth than this README does, with its own screenshots.

---

## Installing

Two ways. Pick whichever suits you.

### Option 1 — the packaged installer (no Python needed)

Grab the file for your system from the
[Releases page](../../releases) and run it. That's the whole process — no
Python, no pip, no terminal.

| System | File | Where it goes |
|---|---|---|
| **Linux** | `memory_asst-<version>-linux-x86_64.run` | `~/.local/share/memory_asst` |
| **Windows** | `memory_asst-<version>-windows-setup.exe` | `%LOCALAPPDATA%\Programs\memory_asst` |

On Linux, run it with `sh memory_asst-<version>-linux-x86_64.run` (or mark it
executable and double-click).

Both installers are **per-user**. Neither asks for sudo or triggers a UAC
prompt, nothing lands outside your own home folder, and — the part I actually
care about — the app's own Uninstall button can then remove all of it later
without needing admin rights it has no business having.

There's also a plain `.tar.gz` / `.zip` of the same thing if you'd rather
extract it yourself. One thing to know: a hand-extracted copy is deliberately
**not** marked as an installation, so the in-app uninstall will refuse to delete
that folder and will tell you to remove it yourself. That's on purpose — see
[Uninstalling](#uninstalling).

**Linux also needs WebKit2GTK**, which is a system library and can't be bundled
into a portable archive. The installer checks and tells you if it's missing:

```bash
sudo apt install gir1.2-webkit2-4.1    # Debian / Ubuntu / Mint / Pop!_OS
sudo dnf install webkit2gtk4.1         # Fedora
sudo pacman -S webkit2gtk-4.1          # Arch
```

### Option 2 — clone and install (if you have Python)

```bash
git clone https://github.com/khavishauckaloo/memory_asst.git
cd memory_asst
python3 -m venv --system-site-packages .venv
source .venv/bin/activate        # .venv/bin/activate.fish on fish
pip install -r requirements.txt
python setup.py
```

**On Linux, `--system-site-packages` is not optional.** Most current
distros refuse a plain `pip install` into the system Python (PEP 668), so
you need a virtual environment — but the GTK bindings the window needs
(`python3-gi`) are a *system* package that pip cannot install and that a
normal venv deliberately hides. Without that flag you get an install that
looks completely successful and then dies on launch with "You must have
either QT or GTK with Python extensions installed", while apt insists
every package is already the newest version. The flag lets the venv see
the system's GTK bindings; everything else still installs into the venv.

On Windows and macOS the flag is harmless but unnecessary — pip installs
everything pywebview needs there.

`setup.py` is the installer, and it does the parts that are annoying to figure
out yourself. It checks your Python version and tells you which interpreter it's
installing into (running step 4 with a different Python than step 3 is the most
common way this goes wrong). On Linux it checks for WebKit2GTK and, if it's
missing, prints the exact command for *your* distro and offers to run it. It
installs the package, adds Memory Assist to your applications menu, and then
verifies the whole thing by importing the installed package in a fresh
subprocess — so if it says it worked, it actually worked.

```bash
python setup.py --help                                # every option
python setup.py --extras scheduling,screen_recording  # optional features
python setup.py -y                                    # don't ask me anything
python setup.py -e --extras dev                       # editable install, for hacking on it
python setup.py --no-shortcut                         # skip the menu entry
```

On Windows the `windows` extra gets added automatically, since everything in it
is Windows-only anyway.

**If you're going to change the code, install with `-e`.** A normal install
copies the package into your environment, so editing this folder afterwards —
or pulling new commits, or applying a patch — has no effect on what actually
runs, and nothing tells you that's what happened. Either re-run
`python setup.py` after every change, or install once with:

```bash
pip install -e .
```

and the folder itself becomes what runs. To check which you have:

```bash
python -c "import memory_asst, pathlib; print(pathlib.Path(memory_asst.__file__).parent)"
```

If that prints a path inside `site-packages`, it's a copy and your edits aren't
live.

Plain `pip install .` works too and installs exactly the same package — you just
don't get the shortcut or the dependency check.

### Optional extras

| Extra | What it adds |
|---|---|
| `scheduling` | Cron-style recurring schedules |
| `screen_recording` | Record your screen while a task runs, for debugging |
| `windows` | Windows-only capture features (added automatically on Windows) |
| `dev` | pytest, to run the test suite |

Two more things aren't pip-installable and are looked up on your PATH at
runtime. Neither is required, and the app tells you clearly instead of crashing
if they're missing:

- **tesseract** — the OCR engine, for reading text off the screen
- **ffmpeg** — screen recording (the Record screen can download this for you on
  Windows and Linux)

### Running it

```bash
memory_asst --launch
```

Or just click it in your applications menu. First launch asks you to create a
username and password.

---

## Your first task, start to finish

Here's the whole loop in about two minutes.

**1. Open the Record section.** Give the task a name — call it `test` for now.
Leave the delays alone.

<div align="center">
<img src="docs/images/screenshot-record.png" alt="The Record screen" width="80%" />
</div>

**2. Hit RECORD** (or press `Ctrl+Alt+Shift+R`, which works even when the window
isn't focused — you'll want that, since you need to switch to whatever app
you're automating).

**3. You get a 10-second countdown** in a small always-on-top window. Use it to
get to where you need to be.

**4. Do the thing.** Click around, type something, scroll. Behave normally.

**5. Press STOP** (or `Ctrl+Alt+Shift+R` again). It saves automatically to
`~/.memory_asst/Recorded Tasks/`.

**6. Go to Play,** pick `test` from the dropdown, and hit PLAY. It does what you
just did.

**7. Go to Edit Task** and look at `test`. Every step is listed in plain
language — "Click at (420, 310)", "Type 'hello'", "Wait 1.2s". You can rename
them, change the numbers, delete the useless ones, drag them around, or insert
new steps. This is the part I think makes it actually usable: when the task
breaks next month because a button moved, you fix one step instead of
re-recording the whole thing.

That's the core of it. Everything below is refinement on top of those seven
steps.

---

## The sections, one by one

### Record

Name the task, set how long you want before recording starts (default 10s) and
how long to pause after it ends (default 0s — note this one gets *saved into the
task* and replayed later, it isn't just a recording-time thing).

**Task priority** decides who goes first when several tasks come due at the same
moment in Queue or Schedule. Extreme beats High beats Normal beats Low.

**Allow a higher-priority scheduled item to interrupt this task mid-run** is off
by default and I'd leave it off unless you've thought about it. If it's on and
something more important comes due, this task pauses at its next clean step
(never mid-click, never mid-keystroke), lets the other one finish, then carries
on. The risk is real though: while it's paused, the interrupting task can move
windows, change focus, or close things — and your paused task resumes into
whatever that leaves behind, not what it was recorded against.

Five checkboxes control what actually gets captured. All on by default:

- **Record mouse movements** — off means it skips free pointer movement and drag
  shapes entirely. Clicks, scrolls and keys are unaffected. Turn this off for
  smaller, faster tasks when the path the mouse took doesn't matter.
- **Record delays between clicks** and **Record delays during/between keyboard
  actions** — each one collapses the pause before that kind of action down to a
  small fixed gap instead of the real recorded pause. Everything else keeps its
  real timing.
- **Include delay before/after recording in recording** — whether those two
  numbers at the top get replayed as a wait at the start/end.

**CANCEL** (available during the countdown or the recording) throws everything
away and resets the form. **STOP** saves.

### Play

Pick a task, choose how many times to run it and how long to wait between runs,
press PLAY. There's a pause/resume (`Ctrl+Alt+Shift+A`) and a stop
(`Ctrl+Alt+Shift+P`).

Playback aims to match the original timing roughly rather than exactly. Exact
reproduction isn't actually what you want most of the time — machines vary, apps
load at different speeds — so there are per-step waits you can tune in Edit
Task when something needs longer.

### Describe

The plain-English version of a task: a readable list of what it does, which is
handy before you run something you recorded a while ago and don't remember.

### Edit Task

The screen I spend the most time in. Every step in order, each one editable.

<div align="center">
<img src="docs/images/screenshot-docs.png" alt="Documentation showing the Edit Task flowchart view" width="70%" />
</div>

Step types you'll see:

| Step | What it is |
|---|---|
| **Click** | A mouse click at a position |
| **Move** / **Drag** | Pointer movement, and click-drag paths |
| **Scroll** | A scroll, with direction and amount |
| **Key** / **Typed text** | Individual key presses, and runs of typed text |
| **Wait** | A pause |
| **Screen IR** | Find something on screen by image, then act on it |
| **OCR Text** | Find text on screen by reading it, then act on it |
| **Capture Text** | Read text off the screen into a variable |
| **If / Else If / Else / End If** | Branching |
| **Repeat / End Repeat** | Loops |
| **Special action** | Screenshot, start/stop screen recording |

You can rename any step to something meaningful ("click Submit" instead of
"Click at (812, 440)"), which makes a long task readable months later. There's
undo/redo, and a flowchart view for tasks with branching that's much easier to
follow than a flat list.

### Screen IR & OCR Text

This is the feature that turns a brittle macro into something that survives the
real world.

A plain recorded click is just coordinates. Move the window, change your
resolution, let the app update its layout — the click lands on nothing.

**Screen IR** (image recognition) instead stores a *picture* of what you clicked.
On playback it searches the live screen for that picture and clicks wherever it
actually is now. It does multi-scale matching, so it still works if things are a
bit bigger or smaller than when you recorded.

**OCR Text** does the same thing with words. You tell it to find the text
"Submit" and click that, and it reads the screen to find it. Needs tesseract
installed.

Both use the same freeze-and-select flow: the screen freezes, you drag a box
around the thing you care about, and you pick what should happen when it's found
— and, importantly, what should happen when it *isn't*. You can also set it to
scroll looking for the target before giving up.

### Variables & Capture Text

**Capture Text** reads text off the screen and stores it in a named variable.
Then you can type that variable into something else later in the same task, or
branch on it.

Order confirmation number on screen → capture it → paste it into a spreadsheet.
That kind of thing.

### Conditionals (IF / ELSE IF / ELSE)

Branch on what's actually on screen or on what a variable contains. An IF block
opens with a condition, can have any number of ELSE IF branches, an optional
ELSE, and closes with END IF. They nest.

Typical use: *if the "already logged in" banner is on screen, skip the login
steps; otherwise do them.*

### Loops (REPEAT)

Repeat a block of steps — a fixed number of times, or once for each item in a
list. Also nestable. Combined with Screen IR this handles "do this for every row
in the table" without you recording the same thing forty times.

### Queue

Line several tasks up to run back to back, in priority order, with controls for
pause/resume (`Ctrl+Alt+Shift+Z`), skip forward (`Ctrl+Alt+Shift+K`) and go back
(`Ctrl+Alt+Shift+J`). Queues can be saved and reused.

### Schedule

Run tasks at a specific time, or on a repeating schedule. Recurrence patterns
(daily, weekdays, specific days) are built in; cron-style expressions need the
`scheduling` extra installed.

Schedules survive restarts — they're persisted, not held in memory.

There's also an optional "start in the background when I log in" setting, so
scheduled tasks fire without you opening the window first. It sits in the system
tray.

### Hotkeys

Two separate things here, which confused me in my own app until I split the
sections:

**Customize Hotkeys** changes the app's global shortcuts — record, play, pause,
stop, and so on. The defaults are all `Ctrl+Alt+Shift+<letter>` because
three-modifier combos almost never collide with anything else:

| Shortcut | Action |
|---|---|
| `Ctrl+Alt+Shift+R` | Start / stop recording |
| `Ctrl+Alt+Shift+C` | Cancel recording |
| `Ctrl+Alt+Shift+B` | Pause / resume recording |
| `Ctrl+Alt+Shift+P` | Start / stop playback |
| `Ctrl+Alt+Shift+A` | Pause / resume playback |
| `Ctrl+Alt+Shift+U` | Start / stop the queue |
| `Ctrl+Alt+Shift+Z` | Pause / resume the queue |
| `Ctrl+Alt+Shift+K` / `J` | Skip / previous in the queue |
| `Ctrl+Alt+Shift+I` | Screen IR capture |
| `F5` / `F6` | Start-stop / cancel a Mouse or Keyboard Events step |

**Task Hotkeys** is different — it binds a key combination directly to *one
specific task*, so you can fire that task from anywhere without opening the app.

There's one hotkey listener for the whole app, so pressing a shortcut both does
the thing and switches the sidebar to the relevant section.

### Manage (import & export)

Delete tasks and queues, and export/import them. An export bundles a task plus
any Screen IR template images into a single `.memtask.zip` — back it up, move it
to another machine, send it to someone.

You can select several tasks and export them all into one zip; importing that
zip brings them all back. If a name already exists, it asks before overwriting,
and a multi-task import collects all the collisions into one prompt instead of
nagging you per task.

If you import a task recorded at a different screen resolution it warns you:
raw coordinate clicks may be off, but Screen IR / OCR / Capture Text steps adapt
automatically since they don't depend on fixed positions.

### Screen Recording

Optional, for debugging. Records your whole desktop (and optionally audio) for
the duration of a task, and you can watch it back from Edit Task afterwards.
Enormously useful for working out why a task did something unexpected.

Needs the `screen_recording` extra and ffmpeg. Internal ("what you hear") audio
works out of the box on Windows and on Linux with PulseAudio or PipeWire; macOS
needs [BlackHole](https://existential.audio/blackhole/) because CoreAudio has no
loopback capture at all.

### Logs

Everything the app did and when — recordings started and stopped, playbacks,
schedule fires, errors. First place to look when something didn't happen.

### Expose API & Public Access

**This is off by default and I'd think carefully before turning it on.**

Memory Assist can expose a small HTTP API so you can trigger tasks from your
phone or another machine on your network. Public Access goes further and sets up
a temporary public URL through a tunnel.

What that means in plain terms: you are putting a remote control for your own
keyboard and mouse on a network. I've hardened it as much as I know how —
password auth with PBKDF2-HMAC-SHA256 at 600,000 iterations, `SameSite=Strict`
cookies, origin and CSRF checking, a strict Content-Security-Policy,
constant-time comparison, request body size caps, a deny-by-default allowlist
for what can be pushed to connected browsers — and it's all documented in
[`SECURITY.md`](SECURITY.md). It still deserves your caution.

Live updates use Server-Sent Events, so a browser session sees state changes as
they happen rather than polling.

One honest limitation shown in the screenshot earlier: when you drive a
recording remotely, the Start/Stop/Cancel buttons really do control your PC, but
you can't *see* your PC's screen from the remote device. Remote viewing
(VNC/RDP-style) isn't built yet.

### Settings

Theme toggle, playback tuning, background/autostart behaviour, and the sound
settings. Sounds play on start/stop/pause/resume/cancel/skip so you know what's
happening when you're focused on another window.

### Account

Change your username or password, reset everything, and uninstall.

---

## Uninstalling

There's an **Uninstall** button inside the app, in the Account section. It asks
for your password first — the same check every other sensitive action uses — and
then removes:

1. Your app data — recorded tasks, queues, schedules, settings, credentials
2. The "run at login" registration, if you'd turned it on
3. The applications-menu entry and desktop icon
4. The program itself
5. The source folder too, if you installed by cloning

The app closes itself partway through, deliberately. A running program can't
reliably delete itself — on Windows the OS holds the executable locked for as
long as it's running — so it hands off to a small detached helper, waits to be
fully closed, and only then does the helper start removing things. Each step
reports what happened, and you get a summary at the end listing anything it
couldn't remove and what to do about it.

**This can't be undone, and your recorded tasks go with it.** Export anything
you want to keep from Manage first — an exported `.memtask.zip` lives outside the
app's data folder and survives.

How it removes "the program itself" depends on how you installed it: a pip
install gets `pip uninstall`, a packaged install gets its directory deleted.
Those aren't interchangeable, and getting it wrong fails *silently* — in a
packaged build `sys.executable` is the bundled app rather than a Python
interpreter, so running pip there removes nothing while still looking like it
succeeded.

A packaged install is identified by a marker file the installer drops into the
folder it created. No marker, no deletion — it tells you to remove the folder
yourself instead. That's why a hand-extracted archive isn't treated as an
installation: there's no reliable way to tell "a folder that is this app's
installation" from "a folder that happens to contain this app's exe", and
deleting the second one recursively would take everything sitting next to it.
I'd rather give you a worse uninstall than risk eating your Downloads folder.

On Windows you can also uninstall from Apps & features. That removes the program
and shortcuts but **leaves your recorded tasks alone** — deleting your own work
should be a deliberate choice, not a side effect.

---

## Command line

The GUI is the main way in, but the CLI still works:

```bash
memory_asst --launch          # open the GUI (also -l)
memory_asst --doc             # open the documentation window
memory_asst --headless        # background mode, tray only
python -m memory_asst --launch   # identical, and sidesteps the .exe shim
                                 # on locked-down Windows machines
```

Older subcommands (`record`, `play`, `describe`, `schedule`) are retired from
the default entry point but kept in the code — see `cli.py` if you want them
back.

---

## When things go wrong

**Clicks land in the wrong place.** Almost always a resolution or window-position
difference between recording and playback. Convert the fragile steps to Screen
IR or OCR Text in Edit Task — those find their target rather than trusting
coordinates.

**The window doesn't open on Linux**, with `webview.errors.WebViewException:
You must have either QT or GTK with Python extensions installed`. Two
different causes:

1. The GTK packages genuinely aren't installed — see
   [Installing](#installing) for the command for your distro.
2. They *are* installed, but you're in a virtual environment that can't
   see them. This is the common one, and it's confusing because apt will
   tell you every package is already the newest version. `python3-gi` is a
   system package living in the system Python's own directory, and a venv
   hides that by default. Recreate the venv with the flag:

   ```bash
   deactivate && rm -rf .venv
   python3 -m venv --system-site-packages .venv
   source .venv/bin/activate
   pip install -r requirements.txt && python setup.py
   ```

   To tell the two apart: `/usr/bin/python3 -c "import gi"` outside the
   venv. If that works and it fails inside, it's cause 2.

**Nothing records, hotkeys don't fire, or playback types nothing — on Linux.**
Check `echo $XDG_SESSION_TYPE`. If it says `wayland`, that's the whole
answer and it affects everything, not just hotkeys — see
[the Wayland note](#wayland-note) at the top. Note that Ubuntu 25.10 and
26.04 removed the X11 session, so "just log into Xorg" isn't available
there without installing another desktop.

**Hotkeys don't work on macOS.** Grant Accessibility permission under System
Settings → Privacy & Security → Accessibility.

**OCR steps do nothing.** tesseract isn't on your PATH.

**Screen recording is greyed out.** ffmpeg isn't on your PATH. The Record screen
can fetch it for you on Windows and Linux.

**Playback is too fast for the app it's driving.** Add Wait steps, or increase
the per-step delays in Edit Task. Apps that load data between clicks often need
help here.

**Something else.** Check the Logs section first, then
[open an issue](../../issues/new).

---

## How it works under the hood

The UI is HTML/CSS/JS rendered in a native webview window (pywebview). The
automation underneath is all Python — `recorder.py` and `player.py` for capture
and injection via pynput, `hotkey_process.py` for the global listener,
`overlay.py` for the freeze-and-select flow, `events.py` for the step types.
A webview's JS sandbox has no access to OS-level input hooking, so the frontend
only ever asks the Python side to do things.

Rough layout:

```
memory_asst/
  cli.py              entry point
  webui_app.py        the API the frontend calls
  webui/              the interface itself
  recorder.py         input capture
  player.py           playback
  events.py           step types
  overlay.py          freeze-and-select for Screen IR / OCR
  ocr.py              tesseract integration
  hotkeys.py          global shortcuts
  scheduler.py        scheduling
  expose_api.py       the optional network API
  uninstall.py        self-removal
  shortcut.py         menu / Start Menu shortcuts
  linux_input.py      X11 input
  win32_input.py      Windows SendInput
packaging/            installer and build scripts
tests/                2,400+ tests
docs/                 screenshots and the audit notes
```

---

## Running the tests

```bash
pip install -e ".[dev,scheduling,screen_recording]"
xvfb-run -a python -m pytest tests/ -q
```

2,400+ tests. They're not all mocks — the suite does real input injection and
capture against a virtual X display, real file I/O, and really executes the
generated uninstall helper against throwaway directories, because testing
deletion logic with mocks tells you approximately nothing.

### What's been confirmed on real hardware

Separately from the test suite, the whole flow has been run end to end on an
actual desktop — Ubuntu 26.04, Xfce on X11, Python 3.14 — installing from a
clean clone, recording real input, replaying it, and capturing a Screen IR step
with OCR. So "it works" here means someone watched it work on a real machine,
not just that tests pass against a virtual display.

That's Linux and X11 only. Everything below is still genuinely unverified:

- **Windows** — every Windows-only code path is unit-tested with the OS calls
  mocked, because I have no Windows machine to run them on. See
  [the note at the top](#windows-note).
- **macOS** — same situation, though it shares more with Linux so I'm less
  worried about it.
- **Wayland** — confirmed *not* working, which is a limitation rather than a
  gap; see [the Wayland note](#wayland-note).

---

## Contributing & feedback

Issues and pull requests are welcome.

The single most useful thing you can give me right now is **a report from a
Windows machine** — see [the note at the top](#windows-note).
I'd rather know it's broken than assume it works.

Also genuinely useful: tasks you couldn't automate and why, places where the
interface made you guess, and any step type you wished existed.

---

## License

MIT — see [`LICENSE`](LICENSE). Do what you like with it.

Security policy: [`SECURITY.md`](SECURITY.md) ·
Contributing notes: [`CONTRIBUTING.md`](CONTRIBUTING.md)
