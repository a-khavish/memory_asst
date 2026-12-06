import types
from pathlib import Path

import pytest

from memory_asst.cli import _resolve_task_path


# tkinter is an OPTIONAL fallback here, not a dependency: it is only
# reached by _show_startup_error_and_exit on non-Windows platforms, it
# is wrapped in its own try/except there, and the function still exits
# correctly without it. It is deliberately absent from pyproject.toml
# for that reason -- it cannot be pip-installed anyway.
#
# So it genuinely may not be importable, and two real environments
# where it isn't are this project's own CI (actions/setup-python
# publishes Linux builds without the _tkinter extension -- see
# actions/setup-python#402) and any distro that splits it into a
# separate python3-tk package nobody installed. The two tests that
# monkeypatch tkinter attributes need the module to exist to patch it,
# so they skip rather than fail there; the behaviour that actually
# matters when tkinter is missing is covered by its own test below,
# which runs everywhere.
try:
    import tkinter as _tkinter_module
except Exception:  # pragma: no cover -- depends on the environment
    _tkinter_module = None

_requires_tkinter = pytest.mark.skipif(
    _tkinter_module is None,
    reason="tkinter is not importable here; the missing-tkinter path is "
           "covered by its own test instead",
)


def test_adds_json_extension_when_missing():
    p = _resolve_task_path("my_task")
    assert p.name == "my_task.json"


def test_preserves_existing_json_extension():
    p = _resolve_task_path("my_task.json")
    assert p.name == "my_task.json"


def test_is_case_insensitive_about_extension():
    p = _resolve_task_path("my_task.JSON")
    assert p.name == "my_task.JSON"  # already has an extension, left as-is


def test_uses_output_dir():
    p = _resolve_task_path("my_task", output_dir="/tmp/recordings")
    assert p == Path("/tmp/recordings/my_task.json")


def test_default_output_dir_is_current_directory():
    p = _resolve_task_path("my_task")
    assert p == Path("./my_task.json")


def test_main_initializes_pygame_mixer_before_launching_the_app(monkeypatch):
    """Confirms main() calls sound.init_pygame_mixer() BEFORE
    webui_app.launch -- not after, not never -- see sound.py's own
    init_pygame_mixer docstring for why this specific ordering
    matters: pygame's own mixer should already be fully initialized
    (or have already failed to, which is also fine) by the time the
    main window opens, not racing against it."""
    import sys
    from memory_asst import cli

    call_order = []
    monkeypatch.setattr(sys, "argv", ["memory_asst", "--launch"])
    monkeypatch.setattr("memory_asst.sound.init_pygame_mixer",
                         lambda: call_order.append("pygame_init") or True)
    monkeypatch.setattr("memory_asst.webui_app.launch",
                         lambda **kw: call_order.append("webui_launch"))

    cli.main()

    assert call_order == ["pygame_init", "webui_launch"]


def test_main_refuses_to_launch_the_app_when_pygame_init_fails(monkeypatch):
    """The deliberate design choice from sound.py's own
    init_pygame_mixer docstring, requested explicitly with the
    tradeoff already accepted: a failed pygame init (no audio device,
    for instance) must now BLOCK the app from launching at all, not
    fall through to it."""
    import sys
    from memory_asst import cli

    call_order = []
    monkeypatch.setattr(sys, "argv", ["memory_asst", "--launch"])
    monkeypatch.setattr("memory_asst.sound.init_pygame_mixer",
                         lambda: call_order.append("pygame_init") or False)
    monkeypatch.setattr("memory_asst.webui_app.launch",
                         lambda **kw: call_order.append("webui_launch"))
    monkeypatch.setattr(cli, "_show_startup_error_and_exit",
                         lambda title, message: call_order.append("error_shown"))

    cli.main()

    assert call_order == ["pygame_init", "error_shown"]
    assert "webui_launch" not in call_order


def test_main_passes_the_real_pygame_error_reason_into_the_error_message(monkeypatch):
    """Confirms the person gets the ACTUAL underlying reason (from
    sound._pygame_init_error), not just a bare "it failed" -- see
    init_pygame_mixer's own docstring for why that specificity
    matters."""
    import sys
    from memory_asst import cli, sound as sound_mod

    monkeypatch.setattr(sys, "argv", ["memory_asst", "--launch"])
    monkeypatch.setattr(sound_mod, "init_pygame_mixer", lambda: False)
    monkeypatch.setattr(sound_mod, "_pygame_init_error", "RuntimeError: ALSA: Couldn't open audio device")
    monkeypatch.setattr("memory_asst.webui_app.launch", lambda **kw: None)
    captured = {}
    monkeypatch.setattr(cli, "_show_startup_error_and_exit",
                         lambda title, message: captured.update(title=title, message=message))

    cli.main()

    assert "ALSA" in captured["message"]
    assert "Couldn't open audio device" in captured["message"]


@_requires_tkinter
def test_show_startup_error_and_exit_exits_with_nonzero_status(monkeypatch):
    import tkinter
    from memory_asst import cli

    # Force the tkinter path (not Windows) and stub out the actual
    # dialog so this test doesn't need a real display.
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setattr(tkinter, "Tk", lambda: types.SimpleNamespace(
        withdraw=lambda: None, destroy=lambda: None))
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, message: None)

    with pytest.raises(SystemExit) as exc_info:
        cli._show_startup_error_and_exit("Title", "Message")

    assert exc_info.value.code == 1


@_requires_tkinter
def test_show_startup_error_and_exit_still_exits_if_every_dialog_option_fails(monkeypatch):
    """Confirms this never hangs or silently swallows the exit even if
    NEITHER the Windows nor the tkinter path could actually run (e.g.
    a truly headless environment with no display at all) -- the app
    must still refuse to launch, not fall through to it by accident
    just because showing the explanation itself failed."""
    from memory_asst import cli

    monkeypatch.setattr(cli.sys, "platform", "linux")

    def _raise_tk():
        raise RuntimeError("no display")

    monkeypatch.setattr("tkinter.Tk", _raise_tk)

    with pytest.raises(SystemExit) as exc_info:
        cli._show_startup_error_and_exit("Title", "Message")

    assert exc_info.value.code == 1


def test_show_startup_error_and_exit_exits_when_tkinter_is_not_installed(monkeypatch):
    """The case the two tests above cannot cover, because they need
    tkinter present in order to patch it: tkinter not being importable
    at all.

    This is not hypothetical -- it is exactly what this project's own
    CI runs into (see the note at the top of this file). The app must
    still refuse to launch, with a non-zero exit, rather than dying
    with an ImportError raised while trying to display the reason it
    was refusing to launch.

    Blocks the import itself rather than deleting sys.modules entries,
    so it holds whether or not tkinter happens to be installed on the
    machine running this."""
    import builtins

    from memory_asst import cli

    real_import = builtins.__import__

    def _no_tkinter(name, *args, **kwargs):
        if name == "tkinter" or name.startswith("tkinter."):
            raise ImportError("No module named 'tkinter'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_tkinter)
    monkeypatch.setattr(cli.sys, "platform", "linux")

    with pytest.raises(SystemExit) as exc_info:
        cli._show_startup_error_and_exit("Title", "Message")

    assert exc_info.value.code == 1


# -- Variables in/out via CLI: --var / --output-json / required inputs --
# See cli.py's own play subcommand help text and Task.required_variables
# for the full feature.

def test_parse_var_args_single():
    from memory_asst.cli import _parse_var_args
    assert _parse_var_args(["search_term=cats"]) == {"search_term": "cats"}


def test_parse_var_args_multiple():
    from memory_asst.cli import _parse_var_args
    result = _parse_var_args(["a=1", "b=2"])
    assert result == {"a": "1", "b": "2"}


def test_parse_var_args_empty_list():
    from memory_asst.cli import _parse_var_args
    assert _parse_var_args([]) == {}
    assert _parse_var_args(None) == {}


def test_parse_var_args_value_containing_equals_sign():
    """partition("=") splits on the FIRST "=" only -- a value that
    itself contains "=" (e.g. a URL query string) must stay intact."""
    from memory_asst.cli import _parse_var_args
    result = _parse_var_args(["url=https://example.com?a=1&b=2"])
    assert result == {"url": "https://example.com?a=1&b=2"}


def test_parse_var_args_malformed_entry_exits_with_error(monkeypatch, capsys):
    from memory_asst.cli import _parse_var_args
    with pytest.raises(SystemExit) as exc_info:
        _parse_var_args(["not_valid_no_equals_sign"])
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "not_valid_no_equals_sign" in captured.err


def test_cmd_play_seeds_variables_into_task_play(monkeypatch, tmp_path):
    """End-to-end through the real cmd_play -- confirms --var actually
    reaches Task.play's own initial_variables, not just the parsing
    helper in isolation."""
    import argparse
    from memory_asst import cli
    from memory_asst.task import Task
    from memory_asst.events import SpecialActionEvent
    from memory_asst.scheduler import RunOutcome
    from memory_asst.player import ReplayResult

    task = Task([SpecialActionEvent(t=0.0, action_id="screenshot")], name="t")
    path = tmp_path / "t.json"
    task.save(path)

    captured_kwargs = {}

    def fake_play(self, **kwargs):
        captured_kwargs.update(kwargs)
        return [RunOutcome(run_index=0, ran=True, skipped_reason=None,
                            result=ReplayResult(total_events=1, matched_by_element=0,
                                                 matched_by_coordinates=1, failed=0, errors=[],
                                                 variables=kwargs.get("initial_variables") or {}))]

    monkeypatch.setattr(Task, "play", fake_play)

    args = argparse.Namespace(path=str(path), times=1, delay=0.0, speed=1.0,
                               var=["search_term=cats"], var_list=[], output_json=False)
    cli.cmd_play(args)

    assert captured_kwargs["initial_variables"] == {"search_term": "cats"}


def test_cmd_play_output_json_prints_final_variables(monkeypatch, tmp_path, capsys):
    import argparse
    from memory_asst import cli
    from memory_asst.task import Task
    from memory_asst.events import SpecialActionEvent
    from memory_asst.scheduler import RunOutcome
    from memory_asst.player import ReplayResult

    task = Task([SpecialActionEvent(t=0.0, action_id="screenshot")], name="t")
    path = tmp_path / "t.json"
    task.save(path)

    def fake_play(self, **kwargs):
        return [RunOutcome(run_index=0, ran=True, skipped_reason=None,
                            result=ReplayResult(total_events=1, matched_by_element=0,
                                                 matched_by_coordinates=1, failed=0, errors=[],
                                                 variables={"search_term": "cats", "price": "$19.99"}))]

    monkeypatch.setattr(Task, "play", fake_play)

    args = argparse.Namespace(path=str(path), times=1, delay=0.0, speed=1.0,
                               var=["search_term=cats"], var_list=[], output_json=True)
    cli.cmd_play(args)

    captured = capsys.readouterr()
    import json
    last_line = captured.out.strip().splitlines()[-1]
    assert json.loads(last_line) == {"search_term": "cats", "price": "$19.99"}


def test_cmd_play_refuses_when_required_variable_missing(monkeypatch, tmp_path, capsys):
    import argparse
    from memory_asst import cli
    from memory_asst.task import Task
    from memory_asst.events import SpecialActionEvent

    task = Task([SpecialActionEvent(t=0.0, action_id="screenshot")], name="t",
                required_variables=["search_term"])
    path = tmp_path / "t.json"
    task.save(path)

    args = argparse.Namespace(path=str(path), times=1, delay=0.0, speed=1.0,
                               var=[], var_list=[], output_json=False)
    with pytest.raises(SystemExit) as exc_info:
        cli.cmd_play(args)
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "search_term" in captured.err


def test_cmd_play_proceeds_when_required_variable_provided(monkeypatch, tmp_path):
    import argparse
    from memory_asst import cli
    from memory_asst.task import Task
    from memory_asst.events import SpecialActionEvent
    from memory_asst.scheduler import RunOutcome
    from memory_asst.player import ReplayResult

    task = Task([SpecialActionEvent(t=0.0, action_id="screenshot")], name="t",
                required_variables=["search_term"])
    path = tmp_path / "t.json"
    task.save(path)

    called = []
    monkeypatch.setattr(Task, "play", lambda self, **kw: called.append(kw) or [
        RunOutcome(run_index=0, ran=True, skipped_reason=None,
                   result=ReplayResult(total_events=1, matched_by_element=0,
                                        matched_by_coordinates=1, failed=0, errors=[]))])

    args = argparse.Namespace(path=str(path), times=1, delay=0.0, speed=1.0,
                               var=["search_term=cats"], var_list=[], output_json=False)
    cli.cmd_play(args)  # must not raise SystemExit
    assert called


# -- main() dispatch to legacy subcommands ---------------------------------

def test_main_dispatches_play_to_legacy_main_without_pygame_init(monkeypatch):
    """Confirms `memory_asst play ...` reaches _legacy_main and never
    touches pygame's own mixer at all -- the whole point of checking
    the subcommand FIRST, before the audio-engine gate (see main()'s
    own docstring)."""
    import sys
    from memory_asst import cli

    call_order = []
    monkeypatch.setattr(sys, "argv", ["memory_asst", "play", "some_task"])
    monkeypatch.setattr(cli, "_legacy_main", lambda: call_order.append("legacy_main"))
    monkeypatch.setattr("memory_asst.sound.init_pygame_mixer",
                         lambda: call_order.append("pygame_init") or True)

    cli.main()

    assert call_order == ["legacy_main"]
    assert "pygame_init" not in call_order


def test_main_still_dispatches_launch_to_the_gui_normally(monkeypatch):
    """Confirms the --launch path is completely unaffected by the new
    legacy-subcommand check -- a real regression risk given both now
    branch off the SAME argv inspection in main()."""
    import sys
    from memory_asst import cli

    call_order = []
    monkeypatch.setattr(sys, "argv", ["memory_asst", "--launch"])
    monkeypatch.setattr("memory_asst.sound.init_pygame_mixer",
                         lambda: call_order.append("pygame_init") or True)
    monkeypatch.setattr("memory_asst.webui_app.launch",
                         lambda **kw: call_order.append("webui_launch"))

    cli.main()

    assert call_order == ["pygame_init", "webui_launch"]


@pytest.mark.parametrize("subcommand", ["record", "describe", "play", "schedule", "hkstart", "hkstop"])
def test_main_dispatches_every_legacy_subcommand_name(monkeypatch, subcommand):
    import sys
    from memory_asst import cli

    called = []
    monkeypatch.setattr(sys, "argv", ["memory_asst", subcommand])
    monkeypatch.setattr(cli, "_legacy_main", lambda: called.append(True))

    cli.main()

    assert called == [True]


# -- --doc window -----------------------------------------------------

def test_main_dispatches_doc_flag_to_doc_window_without_pygame_init(monkeypatch):
    """Same reasoning as the legacy-subcommand dispatch above --
    viewing static documentation has no more business requiring a
    working audio device than a headless task run does."""
    import sys
    from memory_asst import cli

    call_order = []
    monkeypatch.setattr(sys, "argv", ["memory_asst", "--doc"])
    monkeypatch.setattr("memory_asst.webui_app.launch_doc_window",
                         lambda: call_order.append("doc_window"))
    monkeypatch.setattr("memory_asst.sound.init_pygame_mixer",
                         lambda: call_order.append("pygame_init") or True)

    cli.main()

    assert call_order == ["doc_window"]
    assert "pygame_init" not in call_order


def test_main_doc_flag_does_not_trigger_legacy_subcommand_dispatch(monkeypatch):
    """--doc must not accidentally be treated as argv[0] matching a
    legacy subcommand name (it isn't one, but worth confirming the two
    checks don't interfere)."""
    import sys
    from memory_asst import cli

    called = []
    monkeypatch.setattr(sys, "argv", ["memory_asst", "--doc"])
    monkeypatch.setattr(cli, "_legacy_main", lambda: called.append("legacy"))
    monkeypatch.setattr("memory_asst.webui_app.launch_doc_window",
                         lambda: called.append("doc"))

    cli.main()

    assert called == ["doc"]


# -- --var-list (list variables for for_each loops) -----------------------

def test_parse_var_list_args_single():
    from memory_asst.cli import _parse_var_list_args
    assert _parse_var_list_args(["files=a.txt,b.txt,c.txt"]) == {"files": ["a.txt", "b.txt", "c.txt"]}


def test_parse_var_list_args_multiple():
    from memory_asst.cli import _parse_var_list_args
    result = _parse_var_list_args(["files=a,b", "names=x,y,z"])
    assert result == {"files": ["a", "b"], "names": ["x", "y", "z"]}


def test_parse_var_list_args_empty_value_gives_empty_list():
    from memory_asst.cli import _parse_var_list_args
    assert _parse_var_list_args(["files="]) == {"files": []}


def test_parse_var_list_args_single_item_no_comma():
    from memory_asst.cli import _parse_var_list_args
    assert _parse_var_list_args(["files=onlyone"]) == {"files": ["onlyone"]}


def test_parse_var_list_args_empty_list():
    from memory_asst.cli import _parse_var_list_args
    assert _parse_var_list_args([]) == {}
    assert _parse_var_list_args(None) == {}


def test_parse_var_list_args_malformed_entry_exits_with_error(capsys):
    from memory_asst.cli import _parse_var_list_args
    with pytest.raises(SystemExit) as exc_info:
        _parse_var_list_args(["not_valid_no_equals"])
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "not_valid_no_equals" in captured.err


def test_cmd_play_seeds_list_variables_into_task_play(monkeypatch, tmp_path):
    import argparse
    from memory_asst import cli
    from memory_asst.task import Task
    from memory_asst.events import SpecialActionEvent
    from memory_asst.scheduler import RunOutcome
    from memory_asst.player import ReplayResult

    task = Task([SpecialActionEvent(t=0.0, action_id="screenshot")], name="t")
    path = tmp_path / "t.json"
    task.save(path)

    captured_kwargs = {}

    def fake_play(self, **kwargs):
        captured_kwargs.update(kwargs)
        return [RunOutcome(run_index=0, ran=True, skipped_reason=None,
                            result=ReplayResult(total_events=1, matched_by_element=0,
                                                 matched_by_coordinates=1, failed=0, errors=[]))]

    monkeypatch.setattr(Task, "play", fake_play)

    args = argparse.Namespace(path=str(path), times=1, delay=0.0, speed=1.0,
                               var=[], var_list=["files=a.txt,b.txt"], output_json=False)
    cli.cmd_play(args)

    assert captured_kwargs["initial_list_variables"] == {"files": ["a.txt", "b.txt"]}


def test_cmd_play_always_passes_its_own_task_path_for_persistence(monkeypatch, tmp_path):
    """Confirms cmd_play always wires persist_learned_locations_to to
    the SAME path it loaded the task from -- see Task.play's own
    docstring for why this is safe/harmless on every run regardless
    of whether anything actually needs persisting."""
    import argparse
    from memory_asst import cli
    from memory_asst.task import Task
    from memory_asst.events import SpecialActionEvent
    from memory_asst.scheduler import RunOutcome
    from memory_asst.player import ReplayResult

    task = Task([SpecialActionEvent(t=0.0, action_id="screenshot")], name="t")
    path = tmp_path / "t.json"
    task.save(path)

    captured_kwargs = {}

    def fake_play(self, **kwargs):
        captured_kwargs.update(kwargs)
        return [RunOutcome(run_index=0, ran=True, skipped_reason=None,
                            result=ReplayResult(total_events=1, matched_by_element=0,
                                                 matched_by_coordinates=1, failed=0, errors=[]))]

    monkeypatch.setattr(Task, "play", fake_play)

    args = argparse.Namespace(path=str(path), times=1, delay=0.0, speed=1.0,
                               var=[], var_list=[], output_json=False)
    cli.cmd_play(args)

    assert captured_kwargs["persist_learned_locations_to"] == path


# -- Colored top-level help (--help/-h, or no arguments) -------------------

def test_help_supports_color_false_when_not_a_tty(monkeypatch):
    import sys
    from memory_asst import cli
    monkeypatch.setattr(sys, "stdout", type("F", (), {"isatty": lambda self: False})())
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert cli._help_supports_color() is False


def test_help_supports_color_true_when_a_real_tty(monkeypatch):
    import sys
    from memory_asst import cli
    monkeypatch.setattr(sys, "stdout", type("F", (), {"isatty": lambda self: True})())
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert cli._help_supports_color() is True


def test_help_supports_color_false_when_no_color_env_set_even_on_a_tty(monkeypatch):
    import sys
    from memory_asst import cli
    monkeypatch.setattr(sys, "stdout", type("F", (), {"isatty": lambda self: True})())
    monkeypatch.setenv("NO_COLOR", "1")
    assert cli._help_supports_color() is False


def test_c_wraps_text_in_ansi_codes_when_color_supported(monkeypatch):
    from memory_asst import cli
    monkeypatch.setattr(cli, "_help_supports_color", lambda: True)
    result = cli._c("hello", cli._ANSI_BOLD)
    assert result == cli._ANSI_BOLD + "hello" + cli._ANSI_RESET


def test_c_returns_plain_text_when_color_not_supported(monkeypatch):
    from memory_asst import cli
    monkeypatch.setattr(cli, "_help_supports_color", lambda: False)
    result = cli._c("hello", cli._ANSI_BOLD)
    assert result == "hello"


def test_c_returns_plain_text_when_no_codes_given(monkeypatch):
    from memory_asst import cli
    monkeypatch.setattr(cli, "_help_supports_color", lambda: True)
    assert cli._c("hello") == "hello"


def test_print_top_level_help_mentions_every_real_subcommand(capsys, monkeypatch):
    from memory_asst import cli
    monkeypatch.setattr(cli, "_help_supports_color", lambda: False)
    cli._print_top_level_help()
    output = capsys.readouterr().out
    for subcommand in cli._LEGACY_SUBCOMMANDS:
        assert subcommand in output


def test_print_top_level_help_mentions_launch_and_doc(capsys, monkeypatch):
    from memory_asst import cli
    monkeypatch.setattr(cli, "_help_supports_color", lambda: False)
    cli._print_top_level_help()
    output = capsys.readouterr().out
    assert "--launch" in output
    assert "--doc" in output


def test_print_top_level_help_no_raw_ansi_when_color_unsupported(capsys, monkeypatch):
    from memory_asst import cli
    monkeypatch.setattr(cli, "_help_supports_color", lambda: False)
    cli._print_top_level_help()
    output = capsys.readouterr().out
    assert "\033[" not in output


def test_print_top_level_help_contains_ansi_when_color_supported(capsys, monkeypatch):
    from memory_asst import cli
    monkeypatch.setattr(cli, "_help_supports_color", lambda: True)
    cli._print_top_level_help()
    output = capsys.readouterr().out
    assert "\033[" in output


def test_main_dashh_shows_top_level_help(monkeypatch, capsys):
    import sys
    from memory_asst import cli
    monkeypatch.setattr(sys, "argv", ["memory_asst", "-h"])
    monkeypatch.setattr(cli, "_help_supports_color", lambda: False)
    cli.main()
    output = capsys.readouterr().out
    assert "USAGE" in output


def test_main_dashdashhelp_shows_top_level_help(monkeypatch, capsys):
    import sys
    from memory_asst import cli
    monkeypatch.setattr(sys, "argv", ["memory_asst", "--help"])
    monkeypatch.setattr(cli, "_help_supports_color", lambda: False)
    cli.main()
    output = capsys.readouterr().out
    assert "USAGE" in output


def test_main_no_arguments_shows_top_level_help(monkeypatch, capsys):
    import sys
    from memory_asst import cli
    monkeypatch.setattr(sys, "argv", ["memory_asst"])
    monkeypatch.setattr(cli, "_help_supports_color", lambda: False)
    cli.main()
    output = capsys.readouterr().out
    assert "USAGE" in output


def test_main_help_never_touches_pygame(monkeypatch):
    """Same reasoning as the legacy-subcommand/--doc dispatch tests --
    a help screen has no more business requiring a working audio
    device than a headless task run does."""
    import sys
    from memory_asst import cli
    monkeypatch.setattr(sys, "argv", ["memory_asst", "--help"])
    monkeypatch.setattr(cli, "_help_supports_color", lambda: False)
    pygame_called = []
    monkeypatch.setattr("memory_asst.sound.init_pygame_mixer",
                         lambda: pygame_called.append(True) or True)
    cli.main()
    assert pygame_called == []


def test_main_subcommand_help_does_not_reach_top_level_help(monkeypatch):
    """`memory_asst play --help` must be routed to _legacy_main's own
    real argparse parser (which shows THAT subcommand's own full
    flag reference), never the top-level overview screen."""
    import sys
    from memory_asst import cli
    monkeypatch.setattr(sys, "argv", ["memory_asst", "play", "--help"])
    legacy_called = []
    top_level_called = []
    monkeypatch.setattr(cli, "_legacy_main", lambda: legacy_called.append(True))
    monkeypatch.setattr(cli, "_print_top_level_help", lambda: top_level_called.append(True))
    cli.main()
    assert legacy_called == [True]
    assert top_level_called == []
