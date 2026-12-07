"""
memory_asst -- launch the GUI:

    memory_asst --launch

The terminal subcommands below are currently retired from the default
entry point in favor of the GUI, but their implementations are kept
intact (see _legacy_main()) in case command-line access is wanted again.

    memory_asst -d 20 record my_task
    memory_asst -o ./recordings record my_task
    memory_asst describe my_task.json
    memory_asst play my_task.json --times 3 --delay 5
    memory_asst schedule my_task.json --cron "0 9 * * MON-FRI" --times 1

Notes:
  -d/--delay and -o/--output-dir are global options -- they go BEFORE
  the subcommand, e.g. `memory_asst -d 20 -o ./out record my_task`.
  -d only affects `record` (default 10s countdown before the tool starts
  listening for the Ctrl+Alt+Shift+R hotkey). -o only affects where `record` saves
  its output file (default: current directory).

  The filename passed to `record` never needs a .json extension --
  it's added automatically if missing. `describe`/`play`/`schedule` also
  accept a bare name without the extension for convenience.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Optional

from .recorder import Recorder
from .task import Task
from . import hotkeys as _hotkeys


def _resolve_task_path(filename: str, output_dir: str = ".") -> Path:
    if not filename.lower().endswith(".json"):
        filename += ".json"
    return Path(output_dir) / filename


def cmd_record(args):
    out_path = _resolve_task_path(args.filename, args.output_dir)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    r = Recorder(use_native=args.native)
    try:
        events = r.record_session(delay=args.delay, play_sounds=not args.no_sound)
    except KeyboardInterrupt:
        # Recorder.record_session() guarantees the mouse/keyboard hooks
        # are released before this exception reaches here (see its
        # try/finally) -- so it's already safe to stop; nothing further
        # to clean up, the capture just didn't produce a saved recording.
        print("\nRecording cancelled. Nothing was saved.")
        return

    if not events:
        # See display_server.py: on Wayland this could not have
        # captured anything, so the generic question is misleading.
        from . import display_server as _display_server
        if _display_server.is_wayland():
            print("\n" + _display_server.wayland_message("record"))
        else:
            print("No events were captured (did you actually interact with anything "
                  "between Ctrl+Alt+Shift+R and Ctrl+Alt+Shift+T?). Nothing was saved.")
        return

    task = Task(events, name=args.filename, record_delay=args.delay)
    task.generate_description()

    do_rename = args.rename and not args.no_review
    if do_rename:
        print()
        task.review_interactively()

    task.save(out_path)
    print()
    print(f"Saved to {out_path}")
    print()
    print(task.describe())


def _str2bool(value: str) -> bool:
    if value.lower() in ("true", "1", "yes", "y"):
        return True
    if value.lower() in ("false", "0", "no", "n"):
        return False
    raise argparse.ArgumentTypeError(f"expected true/false, got '{value}'")


def cmd_describe(args):
    path = _resolve_task_path(args.path)
    task = Task.load(path)
    if args.update:
        task.review_interactively()
        task.save(path)
        print()
        print(f"Saved changes to {path}")
        print()
    print(task.describe())


def _parse_var_args(var_list) -> dict:
    """Parses a list of "name=value" strings (from --var, repeatable --
    see the play subcommand's own argparse help text) into a plain
    dict. A malformed entry (no "=" at all) is a clear, actionable
    error printed to stderr with a non-zero exit -- not a raw
    traceback -- since this is exactly the kind of mistake an external
    caller's own script is likely to make while it's still being
    written."""
    result = {}
    for item in var_list or []:
        if "=" not in item:
            print(f"Error: --var value '{item}' must be in the form name=value", file=sys.stderr)
            sys.exit(1)
        name, _, value = item.partition("=")
        result[name] = value
    return result


def _parse_var_list_args(var_list_list) -> dict:
    """Parses a list of "name=item1,item2,..." strings (from
    --var-list, repeatable -- see the play subcommand's own argparse
    help text) into a plain dict of {name: [items]}. Same "clear
    error, not a raw traceback" treatment as _parse_var_args above for
    a malformed entry. An item value can't itself contain a literal
    comma in this simple form -- see that flag's own help text."""
    result = {}
    for item in var_list_list or []:
        if "=" not in item:
            print(f"Error: --var-list value '{item}' must be in the form "
                  f"name=item1,item2,...", file=sys.stderr)
            sys.exit(1)
        name, _, values = item.partition("=")
        result[name] = values.split(",") if values else []
    return result


def cmd_play(args):
    task_path = _resolve_task_path(args.path)
    task = Task.load(task_path)

    initial_variables = _parse_var_args(args.var)
    initial_list_variables = _parse_var_list_args(args.var_list)
    # Checked BEFORE playback starts -- see Task.required_variables'
    # own docstring for the full feature -- rather than silently
    # running with a real, needed value missing (substituting to "" at
    # every {{name}} that referenced it -- see player.py's own
    # _substitute_variables), which would be a much more confusing
    # failure for an external caller to diagnose than a clear, up-front
    # refusal naming exactly what's missing.
    missing = task.missing_required_variables(initial_variables)
    if missing:
        print(f"Error: missing required variable(s): {', '.join(missing)}", file=sys.stderr)
        print(f"This task expects: {', '.join(task.required_variables)}", file=sys.stderr)
        sys.exit(1)

    outcomes = task.play(times=args.times, delay_between=args.delay, speed=args.speed,
                          initial_variables=initial_variables or None,
                          initial_list_variables=initial_list_variables or None,
                          # Always passed -- see Task.play's own
                          # persist_learned_locations_to docstring:
                          # harmless, and costs nothing, on every run
                          # that doesn't actually have a
                          # persist_location=True step whose position
                          # genuinely changed.
                          persist_learned_locations_to=task_path)
    for o in outcomes:
        if not o.ran:
            print(f"Run {o.run_index + 1}: skipped ({o.skipped_reason})")
        else:
            r = o.result
            print(f"Run {o.run_index + 1}: {r.matched_by_element} matched by element, "
                  f"{r.matched_by_coordinates} by coordinates, {r.failed} failed"
                  + (f", {r.position_mismatches} position mismatch(es)"
                     if r.position_mismatches else "")
                  + (f", {r.skipped_unplayable} skipped (unplayable device key code(s))"
                     if r.skipped_unplayable else ""))
            for e in r.errors:
                print(f"    {e}")
            if r.force_released:
                print(f"    Note: the recording had {len(r.force_released)} "
                      f"key/button press(es) with no matching release "
                      f"({', '.join(r.force_released)}) -- released them "
                      f"automatically so nothing was left stuck down. This "
                      f"usually means the recording itself is missing a "
                      f"release event; re-recording the task may avoid it.")

    if args.output_json:
        import json as _json
        # The LAST repetition's own final variables -- see the
        # --output-json flag's own help text. An outcome that was
        # SKIPPED (condition not met -- not applicable to a plain CLI
        # play, which never passes a condition, but kept correct
        # regardless) has result=None; fall back to the originally
        # seeded values in that edge case rather than crash trying to
        # read .variables off of None.
        last_ran = next((o for o in reversed(outcomes) if o.ran and o.result is not None), None)
        final_variables = last_ran.result.variables if last_ran else initial_variables
        print(_json.dumps(final_variables))


def _print_defaults():
    print(f"Default start hotkey: {_hotkeys.label_for(_hotkeys.DEFAULT_RECORD_TOGGLE)}")
    print(f"Default stop hotkey:  {_hotkeys.label_for(_hotkeys._LEGACY_DEFAULT_STOP)}")


def _print_candidates(exclude_hotkey: str = None):
    print("\nAvailable hotkeys:")
    for i, c in enumerate(_hotkeys.CANDIDATES, start=1):
        note = ""
        if c.hotkey == exclude_hotkey:
            note = "  (already in use by the other action)"
        print(f"  {i}. {c.label}{note}")


def _prompt_choice(exclude_hotkey: str = None) -> Optional[str]:
    raw = input("\nSelect a number (or press Enter to cancel): ").strip()
    if not raw:
        print("Cancelled -- no change made.")
        return None
    if not raw.isdigit():
        print(f"'{raw}' isn't a number. No change made.")
        return None
    choice = _hotkeys.candidate_by_number(int(raw))
    if choice is None:
        print("That number isn't in the list. No change made.")
        return None
    if choice.hotkey == exclude_hotkey:
        print(f"{choice.label} is already used by the other action -- pick a different one. No change made.")
        return None
    return choice.hotkey


def cmd_hkstart(args):
    _print_defaults()
    current = _hotkeys.get_start_hotkey()
    tag = "default" if not _hotkeys.is_start_customized() else "custom"
    print(f"Current start hotkey: {_hotkeys.label_for(current)} ({tag})")

    if args.reset:
        _hotkeys.reset_start_hotkey()
        print(f"Start hotkey reset to default: {_hotkeys.label_for(_hotkeys.DEFAULT_RECORD_TOGGLE)}")
    elif args.update:
        _print_candidates(exclude_hotkey=_hotkeys.get_stop_hotkey())
        chosen = _prompt_choice(exclude_hotkey=_hotkeys.get_stop_hotkey())
        if chosen:
            _hotkeys.set_start_hotkey(chosen)
            print(f"Start hotkey set to {_hotkeys.label_for(chosen)}.")
    else:
        print("\nUse `memory_asst hkstart -u` to change it, or `-d` to reset to default.")


def cmd_hkstop(args):
    _print_defaults()
    current = _hotkeys.get_stop_hotkey()
    tag = "default" if not _hotkeys.is_stop_customized() else "custom"
    print(f"Current stop hotkey: {_hotkeys.label_for(current)} ({tag})")

    if args.reset:
        _hotkeys.reset_stop_hotkey()
        print(f"Stop hotkey reset to default: {_hotkeys.label_for(_hotkeys._LEGACY_DEFAULT_STOP)}")
    elif args.update:
        _print_candidates(exclude_hotkey=_hotkeys.get_start_hotkey())
        chosen = _prompt_choice(exclude_hotkey=_hotkeys.get_start_hotkey())
        if chosen:
            _hotkeys.set_stop_hotkey(chosen)
            print(f"Stop hotkey set to {_hotkeys.label_for(chosen)}.")
    else:
        print("\nUse `memory_asst hkstop -u` to change it, or `-d` to reset to default.")


def cmd_schedule(args):
    task = Task.load(_resolve_task_path(args.path))
    if args.cron:
        task.schedule_cron(args.cron, times=args.times, delay_between=args.delay)
        print(f"Scheduled '{task.name}' with cron '{args.cron}', {args.times} run(s) per trigger.")
    else:
        print("Provide --cron for recurring schedules.")
        return
    print("Scheduler running in background. Press Ctrl+C to exit.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        task.stop_schedule()


def _legacy_main():
    parser = argparse.ArgumentParser(
        prog="memory_asst",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
examples:
  Recording:
    memory_asst record my_task                      record, ask to rename steps after (default)
    memory_asst -d 20 record my_task                 wait 20s before arming the start hotkey (default: 10)
    memory_asst -o ./recordings record my_task       save the .json into a specific folder
    memory_asst record my_task -r false               skip the rename prompts after recording
    memory_asst record my_task --no-sound             no start/stop sound effects
    memory_asst record my_task --native               Windows only: use native/capture.exe for real drag paths

  Viewing / renaming steps:
    memory_asst describe my_task                     print the human-readable step list
    memory_asst describe my_task -u                  re-run the rename prompts and save changes

  Replaying:
    memory_asst play my_task                         replay once, same timing as recorded
    memory_asst play my_task --times 3                replay 3 times
    memory_asst play my_task --times 3 --delay 5      replay 3 times, 5s between each run
    memory_asst play my_task --speed 2                replay at 2x speed
    memory_asst play my_task --speed 0.5              replay at half speed

  Scheduling recurring playback:
    memory_asst schedule my_task --cron "0 9 * * MON-FRI"          every weekday at 9am
    memory_asst schedule my_task --cron "*/30 * * * *" --times 2   every 30 min, 2 runs per trigger

  Hotkeys (default: Ctrl+Alt+Shift+R to start, Ctrl+Alt+Shift+T to stop):
    memory_asst hkstart                               show current/default start hotkey
    memory_asst hkstart -u                            pick a different start hotkey from a numbered list
    memory_asst hkstart -d                            reset the start hotkey to default
    memory_asst hkstop -u                             same, for the stop hotkey

notes:
  -d/--delay and -o/--output-dir go BEFORE the subcommand (they're global
  options, e.g. `memory_asst -d 20 -o ./out record my_task`) -- every
  other flag goes AFTER the subcommand.
  Filenames never need a .json extension typed out -- it's added/assumed
  automatically everywhere a task path is expected.
""",
    )
    parser.add_argument(
        "-d", "--delay", type=int, default=10,
        help="Seconds to wait before arming the Ctrl+Alt+Shift+R start hotkey "
             "(record only, default: 10)",
    )
    parser.add_argument(
        "-o", "--output-dir", default=".",
        help="Directory to save the recording into (record only, default: "
             "current directory)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_record = sub.add_parser(
        "record",
        help="Record a new task (Ctrl+Alt+Shift+R to start, Ctrl+Alt+Shift+T to stop)",
    )
    p_record.add_argument("filename", help="Output name, .json added automatically")
    p_record.add_argument("-r", "--rename", type=_str2bool, default=True,
                           metavar="true|false",
                           help="Whether to interactively review/rename steps "
                                "after recording (default: true)")
    p_record.add_argument("--no-review", action="store_true",
                           help="Deprecated alias for -r false")
    p_record.add_argument("--no-sound", action="store_true",
                           help="Disable start/stop sound effects")
    p_record.add_argument("--native", action="store_true",
                           help="Windows only: use native/capture.exe (Raw Input) "
                                "instead of pynput for real drag-path capture. "
                                "Falls back to pynput if it hasn't been built.")
    p_record.set_defaults(func=cmd_record)

    p_describe = sub.add_parser("describe", help="Print the human-readable steps")
    p_describe.add_argument("path", help="Task .json file (extension optional)")
    p_describe.add_argument("-u", "--update", action="store_true",
                             help="Interactively review/rename steps (same "
                                  "prompts as after recording) and save the changes")
    p_describe.set_defaults(func=cmd_describe)

    p_play = sub.add_parser("play", help="Replay a recorded task")
    p_play.add_argument("path", help="Task .json file (extension optional)")
    p_play.add_argument("--times", type=int, default=1,
                         help="Number of times to replay (default: 1)")
    p_play.add_argument("--delay", type=float, default=0.0,
                         help="Seconds to wait between repeats (default: 0)")
    p_play.add_argument("--speed", type=float, default=1.0,
                         help="Playback speed multiplier, e.g. 2 = twice as "
                              "fast, 0.5 = half speed (default: 1.0)")
    p_play.add_argument(
        "--var", action="append", default=[], metavar="NAME=VALUE",
        help="Seed a {{name}} variable before playback starts, e.g. "
             "--var search_term=cats (see events.py's own CaptureTextEvent "
             "docstring for the {{name}} placeholder feature this feeds). "
             "Repeatable for multiple variables. The SAME seeded values are "
             "used for every repetition when --times > 1, not carried over "
             "from one repetition's own end state into the next.")
    p_play.add_argument(
        "--var-list", action="append", default=[], metavar="NAME=ITEM1,ITEM2,...",
        help="Seed a LIST variable for a \"for_each\" loop (see events.py's "
             "own LoopStartEvent docstring), e.g. "
             "--var-list files=a.txt,b.txt,c.txt -- comma-separated, so an "
             "item value can't itself contain a literal comma in this simple "
             "form. Repeatable for multiple list variables. Separate from "
             "--var above -- a list variable and a plain {{name}} variable "
             "are different types and never share a name's own value.")
    p_play.add_argument(
        "--output-json", action="store_true",
        help="After playback, print the run's own final variables (seeded "
             "values plus anything captured via a CaptureTextEvent step "
             "along the way) as one JSON object on stdout -- lets an "
             "external caller get a value BACK out of a task run, not just "
             "feed one in. With --times > 1, this is the LAST repetition's "
             "own final variables, printed once, after every run's own "
             "normal per-run summary lines.")
    p_play.set_defaults(func=cmd_play)

    p_schedule = sub.add_parser("schedule", help="Schedule recurring playback")
    p_schedule.add_argument("path", help="Task .json file (extension optional)")
    p_schedule.add_argument("--cron", help='Cron expression, e.g. "0 9 * * MON-FRI" (required)')
    p_schedule.add_argument("--times", type=int, default=1,
                             help="Number of replays per trigger (default: 1)")
    p_schedule.add_argument("--delay", type=float, default=0.0,
                             help="Seconds between repeats within one trigger (default: 0)")
    p_schedule.set_defaults(func=cmd_schedule)

    p_hkstart = sub.add_parser("hkstart", help="View or change the start-recording hotkey")
    p_hkstart.add_argument("-u", "--update", action="store_true",
                            help="Show available hotkeys and choose a new one")
    p_hkstart.add_argument("-d", "--reset", action="store_true",
                            help="Reset the start hotkey to its default")
    p_hkstart.set_defaults(func=cmd_hkstart)

    p_hkstop = sub.add_parser("hkstop", help="View or change the stop-recording hotkey")
    p_hkstop.add_argument("-u", "--update", action="store_true",
                           help="Show available hotkeys and choose a new one")
    p_hkstop.add_argument("-d", "--reset", action="store_true",
                           help="Reset the stop hotkey to its default")
    p_hkstop.set_defaults(func=cmd_hkstop)

    args = parser.parse_args()
    args.func(args)


def _show_startup_error_and_exit(title: str, message: str) -> None:
    """Shows a native, BLOCKING error dialog -- unlike uninstall.py's
    own _show_completion_message (a similar, existing pattern this
    mirrors), which deliberately auto-dismisses on a timeout, this one
    does not: there's nobody/nothing else running yet to notice if
    this goes unseen, since main() is refusing to launch the app at
    all right after this returns, so the person must actually get a
    chance to read it, not risk it vanishing before they do. Then
    exits the process with a non-zero status.

    Same "best native option per platform" approach as that existing
    pattern: ctypes' MessageBoxW directly on Windows (no tkinter
    dependency needed there at all), tkinter's own messagebox
    elsewhere. print() to stderr is also always attempted, cheap and
    harmless, for anyone who happens to have a visible console (a
    double-clicked GUI launch on Windows typically won't)."""
    print(f"{title}: {message}", file=sys.stderr)
    shown = False
    if sys.platform == "win32":
        try:
            import ctypes
            MB_OK = 0x0
            MB_ICONERROR = 0x10
            ctypes.windll.user32.MessageBoxW(0, message, title, MB_OK | MB_ICONERROR)
            shown = True
        except Exception:
            pass
    if not shown:
        try:
            import tkinter
            from tkinter import messagebox
            root = tkinter.Tk()
            root.withdraw()
            messagebox.showerror(title, message)
            try:
                root.destroy()
            except tkinter.TclError:
                pass
            shown = True
        except Exception:
            pass
    sys.exit(1)


_LEGACY_SUBCOMMANDS = ("record", "describe", "play", "schedule", "hkstart", "hkstop")


# -- Colored top-level help (`memory_asst --help`/`-h`, or no arguments --
# at all) -- a hand-written overview screen, deliberately NOT argparse's
# own default help text: this is the very first thing an external caller
# (or a person trying the CLI for the first time) sees, so it's worth
# being a genuinely useful map of every command, not just an
# alphabetized flag dump. Per-subcommand detail (`memory_asst play
# --help`) is untouched -- that still goes through argparse's own real
# parser, inside _legacy_main() below, unrelated to this.

_ANSI_RESET = "\033[0m"
_ANSI_BOLD = "\033[1m"
_ANSI_DIM = "\033[2m"
_ANSI_CYAN = "\033[36m"
_ANSI_GREEN = "\033[32m"
_ANSI_BRIGHT_GREEN = "\033[92m"
_ANSI_YELLOW = "\033[33m"


def _help_supports_color() -> bool:
    """False for anything that isn't a real, color-capable terminal --
    a piped/redirected stdout, or the widely-respected NO_COLOR
    convention (see https://no-color.org) -- so raw escape codes never
    end up dumped into a log file or a non-color terminal looking like
    garbage. Checked fresh each call (not cached at import time) so a
    test can freely monkeypatch sys.stdout without needing to reload
    this module."""
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _c(text: str, *codes: str) -> str:
    """Wraps `text` in the given ANSI code(s), or returns it
    unchanged when _help_supports_color() is False -- the single
    place every other function in this section goes through, so
    color-support detection only ever needs implementing once."""
    if not codes or not _help_supports_color():
        return text
    return "".join(codes) + text + _ANSI_RESET


def _print_top_level_help() -> None:
    """The colored overview screen -- see this section's own header
    comment above for why this exists instead of argparse's own
    default help text."""
    bold = _ANSI_BOLD
    dim = _ANSI_DIM
    cyan = _ANSI_CYAN
    green = _ANSI_GREEN
    bgreen = _ANSI_BRIGHT_GREEN
    yellow = _ANSI_YELLOW

    def section(title: str) -> str:
        return _c(title, bold, yellow)

    def cmd(text: str) -> str:
        return _c(text, bgreen)

    def flag(text: str) -> str:
        return _c(text, cyan)

    def muted(text: str) -> str:
        return _c(text, dim)

    lines = [
        "",
        _c("memory_asst", bold, cyan) + _c(" -- desktop automation you build by demonstrating it", dim),
        "",
        section("USAGE"),
        f"  {cmd('memory_asst')} [{flag('--launch')} | {flag('-l')}]        Open the main GUI "
        + muted("(default way to use this app)"),
        f"  {cmd('memory_asst')} {flag('--doc')}                 Open the documentation window",
        f"  {cmd('memory_asst')} {cmd('<command>')} [arguments]   Run one command headless, no GUI "
        + muted("(see COMMANDS below)"),
        "",
        section("COMMANDS"),
        f"  {cmd('play')} {flag('<task>')} [flags]        Replay a saved task",
        f"  {cmd('record')} {flag('<name>')} [flags]      Record a new task, no GUI",
        f"  {cmd('describe')} {flag('<task>')}            Print a task's own human-readable steps",
        f"  {cmd('schedule')} {flag('<task>')} {flag('--cron')} \"...\"   Schedule recurring playback via cron",
        f"  {cmd('hkstart')} / {cmd('hkstop')}            View or change the record hotkeys",
        "",
        section("COMMON EXAMPLES"),
        f"  {muted('$')} memory_asst play my_task",
        f"  {muted('$')} memory_asst play my_task {flag('--times')} 3 {flag('--speed')} 2",
        f"  {muted('$')} memory_asst play my_task {flag('--var')} search_term=cats",
        f"  {muted('$')} memory_asst play my_task {flag('--var-list')} files=a.txt,b.txt {flag('--output-json')}",
        f"  {muted('$')} memory_asst schedule my_task {flag('--cron')} \"0 9 * * MON-FRI\"",
        "",
        section("GLOBAL FLAGS"),
        f"  {flag('-h')}, {flag('--help')}          Show this screen "
        + muted("(or run any command with --help for its own full detail)"),
        f"  {flag('--launch')}, {flag('-l')}      Open the main GUI",
        f"  {flag('--doc')}             Open the documentation window "
        + muted("(every feature, in depth, with screenshots)"),
        "",
        muted("Every command above runs headless -- none of them need a display, a working"),
        muted("audio device, or the main app already open."),
        "",
        muted("Run 'memory_asst <command> --help' for that command's own full flag reference."),
        muted("Full documentation, in depth: memory_asst --doc"),
        "",
    ]
    print("\n".join(lines))


def main():
    """The terminal subcommands (record/describe/play/schedule/hkstart/
    hkstop) are reconnected here -- see _legacy_main() for their own
    full argparse setup -- primarily so an EXTERNAL caller (another
    script or app) can run one specific task by name without launching
    the whole GUI: `memory_asst play some_task --var search_term=cats`
    (see cli.py's own --var/--output-json flags on `play`, and
    Task.required_variables for declaring what a task expects). The
    GUI itself remains the primary, default way to use this app --
    `memory_asst --launch` (or its short alias `-l`) -- these
    subcommands are for headless/scripted invocation specifically."""
    # Required for multiprocessing (used by webui_app.hotkey_process) to
    # work correctly if this is ever run from a frozen executable
    # (PyInstaller/cx_Freeze) on Windows -- a no-op otherwise, so safe
    # to call unconditionally.
    import multiprocessing
    multiprocessing.freeze_support()

    argv = sys.argv[1:]

    # Checked BEFORE the audio-engine startup gate below, deliberately:
    # these are plain, headless task operations (load a file, play/
    # describe/schedule it) with no reason to ever touch pygame's own
    # mixer at all, and requiring a working audio device just to run
    # `memory_asst play some_task` from a script or another program
    # would be a real, unnecessary barrier on a headless/audio-less
    # machine -- exactly the kind of environment an external caller is
    # likely to be running in.
    if argv and argv[0] in _LEGACY_SUBCOMMANDS:
        _legacy_main()
        return

    # `memory_asst --help`/`-h`, or no arguments at all -- the
    # colored overview screen (see this module's own
    # _print_top_level_help and its section's own header comment for
    # the full "why a hand-written screen, not argparse's own default"
    # reasoning). Deliberately checked as argv[0] specifically, not
    # "anywhere in argv" the way --doc/--launch are just below --
    # `memory_asst play --help` must NOT reach here at all (it's
    # already handled above, by _LEGACY_SUBCOMMANDS, which routes it
    # into _legacy_main()'s own real argparse parser for that
    # subcommand's own full detail) -- this is only for bare
    # top-level help, or the app being run with nothing else to do.
    if not argv or argv[0] in ("-h", "--help"):
        _print_top_level_help()
        return

    # `memory_asst --doc` -- opens the documentation window (see
    # webui_app.py's own launch_doc_window docstring). Checked here,
    # also before the audio-engine gate below, for the same reason as
    # the legacy subcommands just above: a plain, static reference
    # page has no more business requiring a working audio device to
    # open than a headless task run does.
    if "--doc" in argv:
        from . import webui_app
        webui_app.launch_doc_window()
        return

    # Loaded here, before webui_app.launch below ever opens the main
    # window -- see sound.py's own init_pygame_mixer docstring for the
    # full "why load pygame's own mixer up front, rather than lazily
    # on the first sound played" reasoning. DELIBERATELY gates the
    # rest of startup on success: requested explicitly, with the
    # tradeoff (a machine with no working audio device can't run this
    # app AT ALL, even though every other part of it has nothing to do
    # with sound) already discussed and accepted. A failed init gets a
    # specific, actionable error message (the real underlying reason,
    # not a bare failure) via _show_startup_error_and_exit above,
    # applied uniformly to every launch mode this entry point has,
    # headless/autostart included -- worth knowing if this app is ever
    # set to autostart at login on a machine where the audio device
    # isn't always ready that early: a launch failure right then would
    # look identical to this same deliberate refusal.
    from . import sound as _sound
    if not _sound.init_pygame_mixer():
        _show_startup_error_and_exit(
            "memory_asst can't start",
            "memory_asst requires a working audio engine (pygame) to start, and it "
            "could not be initialized on this device.\n\n"
            f"Reason: {_sound._pygame_init_error or 'unknown error'}\n\n"
            "This usually means no audio output device is available, or your audio "
            "drivers aren't set up correctly. Connect/enable an audio device (or "
            "check your sound settings), then try launching memory_asst again.",
        )
        # _show_startup_error_and_exit always calls sys.exit() itself
        # (so THIS line is unreachable in real, non-mocked use) --
        # this return is still here so main()'s own control flow is
        # explicit and correct even if that function is ever mocked
        # out (as a test reasonably might, to avoid a real blocking
        # dialog) or its own implementation ever changes not to exit
        # unconditionally in every case.
        return

    if "--launch" in argv or "-l" in argv:
        from . import webui_app
        idx = argv.index("--launch") if "--launch" in argv else argv.index("-l")
        start_mode = "record"
        if idx + 1 < len(argv) and argv[idx + 1] in ("record", "play", "describe", "queue"):
            start_mode = argv[idx + 1]
        # --headless: the flag autostart.py's own registered launch
        # entry passes (see that module's own docstring) -- an
        # ordinary manual launch (double-clicking the icon, or running
        # this command by hand) never has a reason to pass it. See
        # webui_app.launch's own docstring for exactly what this
        # changes -- and, importantly, what it doesn't: it does NOT by
        # itself force background/tray mode; that's controlled by the
        # person's own saved preference (background_settings.py),
        # checked at launch time regardless of this flag. Passing
        # --headless while that preference is off still shows the
        # window normally -- the flag alone can never override what
        # the person actually asked for.
        headless = "--headless" in argv
        # Said once, up front, rather than letting the first recording
        # silently come back empty. Deliberately a warning rather than
        # a refusal to launch -- editing tasks, reading the docs and
        # changing settings all work fine in this session. See
        # display_server.py's own startup_warning.
        from . import display_server as _display_server
        _wayland_note = _display_server.startup_warning()
        if _wayland_note:
            print("\n  WARNING: recording and playback will not work here.\n",
                  file=sys.stderr)
            print(f"  {_wayland_note}\n", file=sys.stderr)

        webui_app.launch(start_mode=start_mode, headless=headless)
        return
    print("memory_asst is a GUI app now. Run: memory_asst --launch (or -l), "
          "or memory_asst --doc for the documentation window.")


if __name__ == "__main__":
    main()
