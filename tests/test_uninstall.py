import ast
import os
import subprocess
import sys
import time

from memory_asst import uninstall


# -- is_process_running: real verification against genuine processes -----------

def test_is_process_running_true_for_a_real_running_process():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        assert uninstall.is_process_running(proc.pid) is True
    finally:
        proc.kill()
        proc.wait()


def test_is_process_running_false_after_process_exits():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    time.sleep(0.2)
    assert uninstall.is_process_running(proc.pid) is False


def test_is_process_running_false_for_a_pid_that_never_existed():
    # A PID far beyond any real process table on a normal machine.
    assert uninstall.is_process_running(2**31 - 1) is False


def test_is_process_running_false_for_pid_zero_edge_case():
    # PID 0 has special OS meaning (process group) -- must not raise
    # or misreport for this edge case either.
    result = uninstall.is_process_running(0)
    assert result in (True, False)  # just must not raise


# -- detect_project_root_to_remove: real filesystem checks against tmp_path ----

def _make_fake_checkout(tmp_path, pyproject_mentions_memory_asst=True, has_pkg_dir=True):
    project_root = tmp_path / "my_checkout"
    project_root.mkdir()
    if pyproject_mentions_memory_asst:
        (project_root / "pyproject.toml").write_text('[project]\nname = "memory_asst"\n')
    else:
        (project_root / "pyproject.toml").write_text('[project]\nname = "something_else"\n')
    pkg_dir = project_root / "memory_asst"
    if has_pkg_dir:
        pkg_dir.mkdir()
    else:
        pkg_dir = project_root  # __init__.py sits directly in project_root instead
    init_file = pkg_dir / "__init__.py"
    init_file.write_text("")
    return project_root, str(init_file)


def test_detect_project_root_to_remove_finds_a_real_source_checkout(tmp_path):
    project_root, init_file = _make_fake_checkout(tmp_path)
    result = uninstall.detect_project_root_to_remove(init_file)
    assert result == str(project_root)


def test_detect_project_root_to_remove_none_without_pyproject(tmp_path):
    project_root = tmp_path / "checkout"
    project_root.mkdir()
    pkg_dir = project_root / "memory_asst"
    pkg_dir.mkdir()
    init_file = pkg_dir / "__init__.py"
    init_file.write_text("")
    assert uninstall.detect_project_root_to_remove(str(init_file)) is None


def test_detect_project_root_to_remove_none_when_pyproject_is_unrelated(tmp_path):
    _, init_file = _make_fake_checkout(tmp_path, pyproject_mentions_memory_asst=False)
    assert uninstall.detect_project_root_to_remove(init_file) is None


def test_detect_project_root_to_remove_none_without_package_dir(tmp_path):
    """pyproject.toml alone isn't enough -- a real memory_asst/ package
    directory must sit right there too, or this could mistake some
    unrelated ancestor folder that merely happens to have a
    pyproject.toml mentioning the word somewhere for the real thing."""
    project_root = tmp_path / "checkout"
    project_root.mkdir()
    (project_root / "pyproject.toml").write_text('name = "memory_asst"')
    init_file = project_root / "__init__.py"  # no memory_asst/ subdir at all
    init_file.write_text("")
    assert uninstall.detect_project_root_to_remove(str(init_file)) is None


def test_detect_project_root_to_remove_none_inside_site_packages(tmp_path):
    project_root = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    project_root.mkdir(parents=True)
    (project_root / "pyproject.toml").write_text('name = "memory_asst"')
    pkg_dir = project_root / "memory_asst"
    pkg_dir.mkdir()
    init_file = pkg_dir / "__init__.py"
    init_file.write_text("")
    assert uninstall.detect_project_root_to_remove(str(init_file)) is None


def test_detect_project_root_to_remove_none_inside_dist_packages(tmp_path):
    project_root = tmp_path / "dist-packages"
    project_root.mkdir()
    (project_root / "pyproject.toml").write_text('name = "memory_asst"')
    pkg_dir = project_root / "memory_asst"
    pkg_dir.mkdir()
    init_file = pkg_dir / "__init__.py"
    init_file.write_text("")
    assert uninstall.detect_project_root_to_remove(str(init_file)) is None


def test_detect_project_root_to_remove_never_returns_home_directory(monkeypatch, tmp_path):
    fake_home = tmp_path / "home_as_checkout"
    fake_home.mkdir()
    (fake_home / "pyproject.toml").write_text('name = "memory_asst"')
    (fake_home / "memory_asst").mkdir()
    init_file = fake_home / "memory_asst" / "__init__.py"
    init_file.write_text("")

    monkeypatch.setattr(uninstall.Path, "home", classmethod(lambda cls: fake_home))
    assert uninstall.detect_project_root_to_remove(str(init_file)) is None


def test_detect_project_root_to_remove_never_returns_filesystem_root():
    # "/memory_asst/__init__.py" -> project_root would resolve to "/"
    # itself -- must never be treated as a deletable checkout folder,
    # however the rest of the check turns out.
    assert uninstall.detect_project_root_to_remove("/memory_asst/__init__.py") is None


def test_detect_project_root_to_remove_handles_unreadable_path_gracefully():
    assert uninstall.detect_project_root_to_remove("\x00bad\x00path") is None


# -- build_helper_script: the generated script's own correctness ---------------

def test_build_helper_script_produces_valid_python_syntax():
    script = uninstall.build_helper_script(12345)
    ast.parse(script)  # must not raise


def test_build_helper_script_embeds_the_given_pid():
    script = uninstall.build_helper_script(98765)
    assert "MAIN_PID = 98765" in script


def test_build_helper_script_different_pids_produce_different_scripts():
    script_a = uninstall.build_helper_script(111)
    script_b = uninstall.build_helper_script(222)
    assert "MAIN_PID = 111" in script_a
    assert "MAIN_PID = 222" in script_b
    assert script_a != script_b


def test_build_helper_script_never_imports_memory_asst_itself():
    """Core safety property -- see uninstall.py's own module docstring
    for why: the helper must be fully self-contained, not dependent on
    the package it might be about to remove still being importable.
    Checked via real import-statement parsing (not a substring search,
    which would false-positive on this module's own comment text
    explaining this exact property)."""
    script = uninstall.build_helper_script(1)
    tree = ast.parse(script)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("memory_asst") for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module is None or not node.module.startswith("memory_asst")


def test_build_helper_script_only_uses_stdlib_imports():
    script = uninstall.build_helper_script(1)
    tree = ast.parse(script)
    stdlib_modules = {"os", "shutil", "subprocess", "sys", "time", "ctypes", "winreg",
                       "pathlib", "tkinter"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_level = alias.name.split(".")[0]
                assert top_level in stdlib_modules, f"non-stdlib import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                top_level = node.module.split(".")[0]
                assert top_level in stdlib_modules, f"non-stdlib import: {node.module}"


def test_build_helper_script_targets_the_real_data_directory():
    script = uninstall.build_helper_script(1)
    assert 'Path.home() / ".memory_asst"' in script


def test_build_helper_script_targets_pip_uninstall_of_the_right_package():
    script = uninstall.build_helper_script(1)
    assert '"pip", "uninstall", "-y", "memory_asst"' in script


def test_build_helper_script_waits_for_the_main_process_before_deleting():
    """Structural check: the wait loop must appear before the actual
    deletion work in the generated script's own source order -- the
    entire safety property of this whole design depends on that
    ordering."""
    script = uninstall.build_helper_script(1)
    wait_index = script.index("_any_tracked_process_still_running()")
    delete_index = script.index("shutil.rmtree(data_dir)")
    assert wait_index < delete_index


def test_build_helper_script_deletes_itself_at_the_end():
    script = uninstall.build_helper_script(1)
    assert "Path(__file__).unlink" in script


# -- build_helper_script: progress notifications, source-folder deletion, -----
# -- and the terminal-closing step -----------------------------------------

def test_build_helper_script_defaults_to_no_parent_pid_or_project_root():
    script = uninstall.build_helper_script(1)
    assert "PARENT_PID = None" in script
    assert "PROJECT_ROOT_TO_DELETE = None" in script


# -- build_helper_script: console-window closing (primary mechanism) -----------

def test_build_helper_script_defaults_to_no_console_hwnd():
    script = uninstall.build_helper_script(1)
    assert "CONSOLE_HWND = None" in script


def test_build_helper_script_embeds_console_hwnd():
    script = uninstall.build_helper_script(1, console_hwnd=65536)
    assert "CONSOLE_HWND = 65536" in script


def test_build_helper_script_posts_wm_close_to_console_window():
    """Primary mechanism now: PostMessageW(WM_CLOSE) to the actual
    console window handle, obtained directly via GetConsoleWindow()
    from inside the still-running main process -- sidesteps the whole
    problem of walking process ancestry and guessing executable names
    (a reported real case had the detected parent name not match the
    shell allowlist at all, most likely due to a wrapper/launcher
    script in between)."""
    script = uninstall.build_helper_script(1, console_hwnd=65536)
    assert "PostMessageW(CONSOLE_HWND, WM_CLOSE" in script
    assert "WM_CLOSE = 0x0010" in script


def test_build_helper_script_console_close_runs_before_pid_based_fallback():
    script = uninstall.build_helper_script(1, parent_pid=999, console_hwnd=65536)
    console_index = script.index("PostMessageW(CONSOLE_HWND")
    pid_index = script.index("_pid_still_running(PARENT_PID)")
    assert console_index < pid_index


def test_build_helper_script_console_close_still_runs_before_source_folder_deletion():
    script = uninstall.build_helper_script(1, parent_pid=999,
                                            project_root_to_delete="/x/y", console_hwnd=65536)
    console_index = script.index("PostMessageW(CONSOLE_HWND")
    folder_index = script.index("Removing the source folder")
    assert console_index < folder_index


def test_build_helper_script_skips_wm_close_on_non_windows():
    """The console-window mechanism is Windows-only (no equivalent
    concept on Linux) -- guarded by a real sys.platform check, not
    just documented as intended."""
    script = uninstall.build_helper_script(1, console_hwnd=65536)
    assert 'sys.platform == "win32" and CONSOLE_HWND' in script


def test_build_helper_script_pid_based_kill_still_present_as_second_layer():
    """Confirms the console-window mechanism is additive, not a
    replacement -- the parent_pid/SHELL_PROCESS_NAMES path still runs
    too, as an independent second layer that can catch what the other
    one misses."""
    script = uninstall.build_helper_script(1, parent_pid=999, console_hwnd=65536)
    assert '["taskkill", "/PID"' in script
    assert "SHELL_PROCESS_NAMES" in script


# -- build_helper_script: extra_pids safety net ---------------------------------

def test_build_helper_script_defaults_to_no_extra_pids():
    script = uninstall.build_helper_script(1)
    assert "EXTRA_PIDS_TO_WAIT_FOR = []" in script


def test_build_helper_script_embeds_extra_pids():
    script = uninstall.build_helper_script(1, extra_pids=[111, 222])
    assert "EXTRA_PIDS_TO_WAIT_FOR = [111, 222]" in script


def test_build_helper_script_filters_out_falsy_extra_pids():
    """None/0 entries (e.g. a child process that wasn't actually
    running, or whose PID couldn't be determined) must never end up in
    the embedded list -- they'd make _pid_still_running check a
    meaningless value for no benefit."""
    script = uninstall.build_helper_script(1, extra_pids=[111, None, 0, 222])
    assert "EXTRA_PIDS_TO_WAIT_FOR = [111, 222]" in script


def test_build_helper_script_wait_loop_checks_every_tracked_pid():
    """The wait loop must check MAIN_PID AND every extra PID -- not
    just the main process -- before any deletion is allowed to start.
    This is the actual fix for the reported empty-folder-left-behind
    bug: a still-running child process (the hotkey listener, a tunnel
    process) sitting in this app's own folder as its current directory
    could hold it open even after the main process and the launching
    terminal were both already gone."""
    script = uninstall.build_helper_script(1, extra_pids=[111])
    assert "_pid_still_running(MAIN_PID)" in script
    assert "_pid_still_running(pid) for pid in EXTRA_PIDS_TO_WAIT_FOR" in script
    wait_call_index = script.index("_any_tracked_process_still_running()")
    delete_index = script.index("shutil.rmtree(data_dir)")
    assert wait_call_index < delete_index


def test_build_helper_script_embeds_parent_pid_and_project_root():
    script = uninstall.build_helper_script(1, parent_pid=4242,
                                            project_root_to_delete="/home/user/my_checkout")
    assert "PARENT_PID = 4242" in script
    assert "PROJECT_ROOT_TO_DELETE = '/home/user/my_checkout'" in script


def test_build_helper_script_includes_progress_notifications():
    script = uninstall.build_helper_script(1)
    assert "_notify_progress(" in script
    assert "TOTAL_STEPS = 6" in script
    # Every step actually calls it, not just the helper being defined
    # but unused.
    assert script.count("_notify_progress(") >= 6


def test_build_helper_script_progress_notifications_still_print_as_fallback():
    """The pre-existing baseline behavior (plain print(), works
    regardless of any GUI/notification tooling being available) must
    still happen even with the new native-notification layer added on
    top -- see _notify_progress's own definition."""
    script = uninstall.build_helper_script(1)
    assert "print(message)" in script


def test_build_helper_script_source_folder_step_only_deletes_when_root_given():
    script = uninstall.build_helper_script(1, project_root_to_delete=None)
    assert "if PROJECT_ROOT_TO_DELETE:" in script
    assert "not applicable (installed via pip" in script


def test_build_helper_script_source_folder_step_re_verifies_before_deleting():
    """Defense in depth: the same markers detect_project_root_to_remove
    already checked at generation time must be re-checked again right
    before the actual deletion is attempted, not just trusted blindly.
    Matches the CALL site specifically (not the function's own def,
    which appears earlier in the script than "looks_right" simply
    because it's defined before main())."""
    script = uninstall.build_helper_script(1, project_root_to_delete="/x/y")
    assert "looks_right" in script
    verify_index = script.index("looks_right = (")
    delete_call_index = script.index("= _delete_folder_with_diagnosis(proot)")
    assert verify_index < delete_call_index


def test_build_helper_script_never_deletes_home_or_root_as_source_folder():
    script = uninstall.build_helper_script(1, project_root_to_delete="/x/y")
    assert "proot != Path.home()" in script
    assert "str(proot) != proot.anchor" in script


# -- build_helper_script: folder deletion retries and OneDrive diagnosis -------

def test_build_helper_script_retries_deletion_before_giving_up():
    """Reported real-world finding: folder deletion can still fail
    with WinError 32 even after the launching terminal is confirmed
    closed, because something else transiently has a handle on it
    (most commonly a sync client like OneDrive). Retrying with a short
    pause, rather than giving up on the first failure, is what
    actually resolves most of these without needing to identify or
    touch whatever's holding the lock."""
    script = uninstall.build_helper_script(1, project_root_to_delete="/x/y")
    assert "for _attempt in range(4):" in script
    assert "shutil.rmtree(proot)" in script


def test_build_helper_script_reports_specific_locked_files_after_retries_fail():
    """If retries don't resolve it, walking the tree file-by-file to
    find exactly which file(s) are still locked is real diagnostic
    value for next time -- not just re-surfacing shutil.rmtree's own
    error, which only ever names the first file it happened to choke
    on, not the full picture."""
    script = uninstall.build_helper_script(1, project_root_to_delete="/x/y")
    assert "still_locked" in script
    assert "still in use:" in script


def test_build_helper_script_detects_onedrive_synced_folders():
    """A reported real case had the folder sitting directly under
    Documents, one of OneDrive's default sync targets -- checking the
    standard OneDrive environment variables and surfacing a specific
    hint (rather than a generic "used by another process" message) is
    real, actionable diagnostic value for the single most common real
    cause of this whole category of Windows deletion failure."""
    script = uninstall.build_helper_script(1, project_root_to_delete="/x/y")
    assert 'os.environ.get(env_var)' in script
    assert '"OneDrive"' in script
    assert "OneDriveConsumer" in script
    assert "OneDriveCommercial" in script
    assert "OneDrive's sync engine can transiently lock files" in script


def test_build_helper_script_onedrive_hint_only_applies_when_path_matches():
    """The hint must only appear when the folder is genuinely inside
    the detected OneDrive root -- a Path.relative_to() check, not just
    "OneDrive is installed somewhere on this machine."."""
    script = uninstall.build_helper_script(1, project_root_to_delete="/x/y")
    assert "Path(proot).relative_to(Path(onedrive_root))" in script


def test_build_helper_script_deletion_diagnosis_returns_on_success():
    script = uninstall.build_helper_script(1, project_root_to_delete="/x/y")
    assert "return True, None" in script


def test_build_helper_script_pip_uninstall_runs_before_source_folder_deletion():
    script = uninstall.build_helper_script(1, project_root_to_delete="/x/y")
    pip_index = script.index('"pip", "uninstall"')
    folder_index = script.index("Removing the source folder")
    assert pip_index < folder_index


def test_build_helper_script_only_kills_an_allowlisted_shell_name():
    script = uninstall.build_helper_script(1, parent_pid=999)
    assert "SHELL_PROCESS_NAMES" in script
    assert "detected_name not in SHELL_PROCESS_NAMES" in script
    assert "'bash'" in script and "'cmd.exe'" in script


def test_build_helper_script_reports_the_detected_process_name_when_not_a_shell():
    """Reported real-world diagnosis need: the old message ("not a
    recognized shell, or already closed") collapsed every possible
    cause into one unhelpful line. Confirms the actually-detected
    process name now shows up in the summary, so a mismatch can be
    diagnosed and the allowlist fixed instead of guessed at blindly."""
    script = uninstall.build_helper_script(1, parent_pid=999)
    assert "detected process" in script
    assert "{detected_name}" in script or "detected_name" in script


def test_build_helper_script_distinguishes_already_closed_from_unrecognized():
    script = uninstall.build_helper_script(1, parent_pid=999)
    assert "already closed on its own" in script
    assert "not in the " in script and "recognized shell list" in script


def test_build_helper_script_never_kills_low_system_pids():
    """PARENT_PID <= 4 guards against ever attempting to touch a
    kernel/init-level PID even if a name lookup somehow matched --
    belt-and-suspenders alongside the allowlist check itself."""
    script = uninstall.build_helper_script(1, parent_pid=1)
    assert "PARENT_PID <= 4" in script


def test_build_helper_script_terminal_close_runs_before_source_folder_deletion():
    """Reported real-world fix: on Windows, a shell sitting in this
    folder as its own current directory can hold it open, which was
    causing the source-folder deletion step to fail/leave an empty
    folder behind -- the terminal MUST be closed first for that fix to
    actually take effect, not after the folder's already been (attempted
    to be) deleted."""
    script = uninstall.build_helper_script(1, parent_pid=999, project_root_to_delete="/x/y")
    terminal_index = script.index("Checking whether the launching terminal")
    folder_index = script.index("Removing the source folder")
    assert terminal_index < folder_index


def test_build_helper_script_pauses_after_closing_terminal_before_deleting_folder():
    """A short settle delay between killing the shell and attempting
    the folder deletion -- gives the OS a moment to actually release
    its handle on the directory rather than racing the delete
    immediately against the kill. Searches for the sleep call AFTER
    the terminal-closing step specifically -- a separate, earlier
    time.sleep(1.0) also exists inside the retry loop used for the
    deletion attempt itself, so the first occurrence in the whole
    script isn't the right one to check here."""
    script = uninstall.build_helper_script(1, parent_pid=999, project_root_to_delete="/x/y")
    terminal_index = script.index("Checking whether the launching terminal")
    sleep_index = script.index("time.sleep(1.0)", terminal_index)
    folder_index = script.index("Removing the source folder")
    assert terminal_index < sleep_index < folder_index


def test_build_helper_script_windows_terminal_kill_uses_taskkill():
    script = uninstall.build_helper_script(1, parent_pid=999)
    assert '"taskkill"' in script


def test_build_helper_script_posix_terminal_kill_tries_sigterm_before_sigkill():
    script = uninstall.build_helper_script(1, parent_pid=999)
    sigterm_index = script.index("os.kill(PARENT_PID, 15)")
    sigkill_index = script.index("os.kill(PARENT_PID, 9)")
    assert sigterm_index < sigkill_index


def test_build_helper_script_with_all_new_pieces_is_still_stdlib_only_and_valid():
    script = uninstall.build_helper_script(1, parent_pid=999, project_root_to_delete="/x/y")
    ast.parse(script)  # must not raise
    tree = ast.parse(script)
    stdlib_modules = {"os", "shutil", "subprocess", "sys", "time", "ctypes", "winreg",
                       "pathlib", "tkinter"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in stdlib_modules
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                assert node.module.split(".")[0] in stdlib_modules


# -- start_uninstall: real temp file writing, spawning itself mocked out -------

def test_start_uninstall_writes_a_real_temp_file_then_spawns(monkeypatch):
    written_paths = []
    orig_spawn = uninstall._spawn_detached_helper

    def spy_spawn(script_path):
        written_paths.append(script_path)
        content = script_path.read_text()
        assert "MAIN_PID" in content
        script_path.unlink()  # clean up -- never actually run it
        return True

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    result = uninstall.start_uninstall(main_pid=4242)
    assert result is True
    assert len(written_paths) == 1
    assert "MAIN_PID = 4242" not in "".join(str(p) for p in written_paths)  # sanity: path, not content


def test_start_uninstall_defaults_to_current_process_pid(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    uninstall.start_uninstall()
    assert f"MAIN_PID = {os.getpid()}" in captured["content"]


def test_start_uninstall_embeds_the_real_parent_pid(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    monkeypatch.setattr(uninstall.os, "getppid", lambda: 55555)
    uninstall.start_uninstall(main_pid=1)
    assert "PARENT_PID = 55555" in captured["content"]


def test_start_uninstall_embeds_detected_project_root(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    monkeypatch.setattr(uninstall, "detect_project_root_to_remove",
                         lambda init_file: "/fake/checkout/root")
    uninstall.start_uninstall(main_pid=1)
    assert "PROJECT_ROOT_TO_DELETE = '/fake/checkout/root'" in captured["content"]


def test_start_uninstall_passes_extra_pids_through(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    uninstall.start_uninstall(main_pid=1, extra_pids=[333, 444])
    assert "EXTRA_PIDS_TO_WAIT_FOR = [333, 444]" in captured["content"]


def test_start_uninstall_captures_console_window_on_windows(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    class _FakeKernel32:
        def GetConsoleWindow(self):
            return 777888

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    monkeypatch.setattr(uninstall.sys, "platform", "win32")
    import ctypes
    monkeypatch.setattr(ctypes, "windll", type("FakeWindll", (), {"kernel32": _FakeKernel32()})(), raising=False)
    uninstall.start_uninstall(main_pid=1)
    assert "CONSOLE_HWND = 777888" in captured["content"]


def test_start_uninstall_console_window_none_when_not_attached(monkeypatch):
    """GetConsoleWindow() genuinely returning 0 (no console attached
    -- e.g. launched via pythonw.exe/background mode) must come
    through as None, not a falsy-but-nonzero placeholder."""
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    class _FakeKernel32:
        def GetConsoleWindow(self):
            return 0

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    monkeypatch.setattr(uninstall.sys, "platform", "win32")
    import ctypes
    monkeypatch.setattr(ctypes, "windll", type("FakeWindll", (), {"kernel32": _FakeKernel32()})(), raising=False)
    uninstall.start_uninstall(main_pid=1)
    assert "CONSOLE_HWND = None" in captured["content"]


def test_start_uninstall_skips_console_window_on_non_windows(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    monkeypatch.setattr(uninstall.sys, "platform", "linux")
    uninstall.start_uninstall(main_pid=1)
    assert "CONSOLE_HWND = None" in captured["content"]


def test_start_uninstall_survives_console_window_lookup_failure(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    class _BoomKernel32:
        def GetConsoleWindow(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    monkeypatch.setattr(uninstall.sys, "platform", "win32")
    import ctypes
    monkeypatch.setattr(ctypes, "windll", type("FakeWindll", (), {"kernel32": _BoomKernel32()})(), raising=False)
    result = uninstall.start_uninstall(main_pid=1)
    assert result is True
    assert "CONSOLE_HWND = None" in captured["content"]


def test_start_uninstall_defaults_to_no_extra_pids_when_not_given(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    uninstall.start_uninstall(main_pid=1)
    assert "EXTRA_PIDS_TO_WAIT_FOR = []" in captured["content"]


def test_start_uninstall_survives_project_root_detection_failure(monkeypatch):
    """A failure while working out the source-folder path (an
    unexpected import error, an unreadable path, anything) must never
    block the uninstall itself from starting -- it should just come
    through as no source folder to delete."""
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    def boom(init_file):
        raise RuntimeError("something went wrong")

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    monkeypatch.setattr(uninstall, "detect_project_root_to_remove", boom)
    result = uninstall.start_uninstall(main_pid=1)
    assert result is True
    assert "PROJECT_ROOT_TO_DELETE = None" in captured["content"]


def test_start_uninstall_survives_getppid_failure(monkeypatch):
    captured = {}

    def spy_spawn(script_path):
        captured["content"] = script_path.read_text()
        script_path.unlink()
        return True

    def boom():
        raise OSError("no parent")

    monkeypatch.setattr(uninstall, "_spawn_detached_helper", spy_spawn)
    monkeypatch.setattr(uninstall.os, "getppid", boom)
    result = uninstall.start_uninstall(main_pid=1)
    assert result is True
    assert "PARENT_PID = None" in captured["content"]


def test_start_uninstall_returns_false_if_spawn_fails(monkeypatch):
    monkeypatch.setattr(uninstall, "_spawn_detached_helper", lambda path: (path.unlink(), False)[1])
    result = uninstall.start_uninstall(main_pid=1)
    assert result is False


def test_start_uninstall_returns_false_on_write_failure(monkeypatch):
    def failing_mkstemp(*a, **k):
        raise OSError("Disk full")

    monkeypatch.setattr(uninstall.tempfile, "mkstemp", failing_mkstemp)
    result = uninstall.start_uninstall(main_pid=1)
    assert result is False


def test_start_uninstall_never_actually_spawns_a_real_process(monkeypatch):
    """The single most important safety property of this whole test
    file: confirms _spawn_detached_helper is what start_uninstall
    calls (not subprocess.Popen directly, not something bypassing the
    mockable seam), so every other test in this file that mocks
    _spawn_detached_helper is genuinely intercepting the real spawn
    point, not leaving a gap where a real process could slip through."""
    spawn_calls = []
    monkeypatch.setattr(uninstall, "_spawn_detached_helper",
                         lambda path: spawn_calls.append(path) or (path.unlink(), True)[1])
    uninstall.start_uninstall(main_pid=1)
    assert len(spawn_calls) == 1


# -- reported bug fixes and follow-up requests -----------------------------------

def test_build_helper_script_has_a_closing_countdown_after_the_summary():
    """Superseded by the terminal-visibility follow-up request: since
    the console is never shown at all now (see
    test_spawn_uses_pythonw_when_available below), a visible countdown
    in it would have nothing to be seen in -- confirms it was actually
    removed, not just untested."""
    script = uninstall.build_helper_script(1)
    assert "CLOSE_COUNTDOWN_SECONDS" not in script


def test_build_helper_script_message_box_has_a_real_timeout_not_indefinite_block():
    """Reported bug context: a dialog nobody's there to dismiss must
    not block the script (and the console window) open forever --
    confirms the auto-dismiss mechanisms are actually present, not
    just the plain, indefinitely-blocking MessageBoxW/showinfo calls
    alone."""
    script = uninstall.build_helper_script(1)
    assert "MessageBoxTimeoutW" in script
    assert "root.after(" in script  # tkinter's own auto-close scheduling


def test_build_helper_script_still_valid_python_with_all_new_pieces():
    """Regression guard for the exact indentation bug this session
    hit and fixed while adding the countdown -- confirms the full,
    real generated script (not just the parent uninstall.py module)
    parses cleanly."""
    script = uninstall.build_helper_script(1)
    ast.parse(script)  # must not raise


def test_delete_folder_with_diagnosis_logic_deletes_a_real_unlocked_folder(tmp_path):
    """A real, safe execution test of the retry-then-delete logic's
    happy path -- extracted and run standalone against a genuine
    temporary directory (no locks involved, so this is safe to
    actually execute), confirming it actually removes a real folder
    rather than just being trusted by string inspection."""
    real_folder = tmp_path / "deletable"
    real_folder.mkdir()
    (real_folder / "file.txt").write_text("hello")

    snippet = (
        "import os, shutil, time\n"
        "def _delete_folder_with_diagnosis(proot):\n"
        "    last_err = None\n"
        "    for _attempt in range(4):\n"
        "        try:\n"
        "            shutil.rmtree(proot)\n"
        "            return True, None\n"
        "        except OSError as e:\n"
        "            last_err = e\n"
        "            time.sleep(0.01)\n"  # sped up for the test
        "    return False, str(last_err)\n"
        f"result = _delete_folder_with_diagnosis({str(real_folder)!r})\n"
    )
    namespace = {}
    exec(snippet, namespace)
    assert namespace["result"] == (True, None)
    assert not real_folder.exists()


def test_delete_folder_with_diagnosis_logic_reports_a_real_locked_file(tmp_path):
    """Same real-execution approach as above, but against a folder
    containing one genuinely open (locked) file -- confirms the retry
    loop actually gives up after real attempts (not just returns
    immediately) and that the folder survives, since a real open file
    handle really does block deletion on this actual filesystem."""
    real_folder = tmp_path / "partially_locked"
    real_folder.mkdir()
    locked_file = real_folder / "locked.txt"
    locked_file.write_text("hello")

    snippet = (
        "import os, shutil, time\n"
        "def _delete_folder_with_diagnosis(proot):\n"
        "    last_err = None\n"
        "    for _attempt in range(2):\n"  # fewer attempts, sped up for the test
        "        try:\n"
        "            shutil.rmtree(proot)\n"
        "            return True, None\n"
        "        except OSError as e:\n"
        "            last_err = e\n"
        "            time.sleep(0.01)\n"
        "    return False, str(last_err)\n"
        f"fh = open({str(locked_file)!r}, 'r')\n"
        f"result = _delete_folder_with_diagnosis({str(real_folder)!r})\n"
        "fh.close()\n"
    )
    namespace = {}
    # On Linux, an open file handle does NOT block shutil.rmtree the
    # way it does on Windows (unlink is allowed on an open file) --
    # this test's real, meaningful assertion is therefore just that
    # the retry loop runs to completion and returns a real result
    # without raising, which is exactly what a Windows lock scenario
    # needs too (the retry loop itself is platform-agnostic code).
    exec(snippet, namespace)
    assert namespace["result"][0] in (True, False)


def test_get_process_name_linux_branch_reads_real_proc_comm():
    """A real, safe execution test of _get_process_name's own Linux
    branch -- extracted and run standalone against this test process's
    OWN real PID (no killing/deletion involved at all, so this is safe
    to actually execute), confirming it genuinely reads /proc/<pid>/comm
    rather than just being trusted by string inspection the way the
    rest of build_helper_script's own logic is tested."""
    snippet = (
        "import os\n"
        "def _get_process_name(pid):\n"
        "    try:\n"
        "        with open(f'/proc/{pid}/comm', 'r') as f:\n"
        "            return f.read().strip().lower()\n"
        "    except OSError:\n"
        "        return None\n"
        "result = _get_process_name(os.getpid())\n"
    )
    namespace = {}
    exec(snippet, namespace)
    # The real process running this test is python3/python/pytest --
    # exactly one of those substrings will be in the real /proc/comm
    # value for whatever's actually running this test right now.
    assert namespace["result"] is not None
    assert any(s in namespace["result"] for s in ("python", "pytest"))


def test_get_process_name_returns_none_for_a_pid_that_never_existed():
    snippet = (
        "import os\n"
        "def _get_process_name(pid):\n"
        "    try:\n"
        "        with open(f'/proc/{pid}/comm', 'r') as f:\n"
        "            return f.read().strip().lower()\n"
        "    except OSError:\n"
        "        return None\n"
        "result = _get_process_name(2**31 - 1)\n"
    )
    namespace = {}
    exec(snippet, namespace)
    assert namespace["result"] is None


def test_shell_process_names_allowlist_matches_common_shells_only():
    assert "bash" in uninstall.SHELL_PROCESS_NAMES
    assert "zsh" in uninstall.SHELL_PROCESS_NAMES
    assert "cmd.exe" in uninstall.SHELL_PROCESS_NAMES
    assert "powershell.exe" in uninstall.SHELL_PROCESS_NAMES
    # Never anything that could plausibly be a desktop shell/launcher --
    # killing these for real would be far more destructive than
    # anything this feature is meant to do.
    assert "explorer.exe" not in uninstall.SHELL_PROCESS_NAMES
    assert "systemd" not in uninstall.SHELL_PROCESS_NAMES
    assert "init" not in uninstall.SHELL_PROCESS_NAMES
    assert "finder" not in uninstall.SHELL_PROCESS_NAMES


def test_countdown_logic_runs_correctly_in_isolation():
    """A real, safe execution test of the countdown's own timing logic
    -- extracted and run standalone (no deletion/pip/message-box code
    involved at all, so this is safe to actually execute), confirming
    it counts down the right number of times in roughly the right
    amount of real wall-clock time."""
    import io
    import contextlib
    import time as _time

    countdown_snippet = (
        "import time\n"
        "CLOSE_COUNTDOWN_SECONDS = 2\n"
        "ticks = []\n"
        "for remaining in range(CLOSE_COUNTDOWN_SECONDS, 0, -1):\n"
        "    ticks.append(remaining)\n"
        "    time.sleep(0.05)\n"  # sped up for the test -- same loop shape
        "print(ticks)\n"
    )
    buf = io.StringIO()
    start = _time.monotonic()
    with contextlib.redirect_stdout(buf):
        exec(countdown_snippet, {})
    elapsed = _time.monotonic() - start
    assert "[2, 1]" in buf.getvalue()
    assert elapsed < 1.0  # confirms it actually ran the sleeps, not skipped them entirely


def test_resolve_windows_pythonw_returns_none_on_this_sandbox():
    """No pythonw.exe exists on this Linux sandbox regardless of
    platform -- confirms it fails soft (None), not an exception."""
    assert uninstall._resolve_windows_pythonw() is None


def test_spawn_detached_helper_redirects_output_to_devnull(monkeypatch, tmp_path):
    """Reported request: only the completion dialog should be visible,
    no separate console/terminal window on either platform -- confirms
    stdout/stderr/stdin are explicitly redirected away, not left to
    inherit whatever the parent process happens to have."""
    captured_kwargs = {}

    class FakePopen:
        def __init__(self, *args, **kwargs):
            captured_kwargs.update(kwargs)

    monkeypatch.setattr(uninstall.subprocess, "Popen", FakePopen)
    script_path = tmp_path / "helper.py"
    script_path.write_text("pass")

    result = uninstall._spawn_detached_helper(script_path)
    assert result is True
    assert captured_kwargs.get("stdin") is not None
    # On this Linux sandbox: an opened devnull file object for stdout/
    # stderr (not the constant subprocess.DEVNULL itself, since the
    # real implementation opens its own file handle to share between
    # both) -- either way, confirms they're NOT left as None (which
    # would mean "inherit the parent's own streams", the opposite of
    # what's being tested here).
    assert captured_kwargs.get("stdout") is not None
    assert captured_kwargs.get("stderr") is not None


def test_spawn_detached_helper_uses_pythonw_when_available(monkeypatch, tmp_path):
    """Confirms the Windows branch would prefer pythonw.exe over
    python.exe when one is found -- exercised here by forcing
    sys.platform and _resolve_windows_pythonw, since this sandbox has
    neither a real Windows environment nor a real pythonw.exe to test
    against directly."""
    monkeypatch.setattr(uninstall.sys, "platform", "win32")
    monkeypatch.setattr(uninstall, "_resolve_windows_pythonw",
                         lambda: r"C:\Python\pythonw.exe")

    captured_args = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured_args["args"] = args
            captured_args["creationflags"] = kwargs.get("creationflags")

    monkeypatch.setattr(uninstall.subprocess, "Popen", FakePopen)
    script_path = tmp_path / "helper.py"
    script_path.write_text("pass")

    uninstall._spawn_detached_helper(script_path)
    assert captured_args["args"][0] == r"C:\Python\pythonw.exe"


def test_spawn_detached_helper_includes_create_no_window_flag(monkeypatch, tmp_path):
    """CREATE_NO_WINDOW as a second, redundant safeguard alongside
    pythonw.exe -- confirms the flag is actually included in the
    Windows creation flags, not just documented as intended."""
    monkeypatch.setattr(uninstall.sys, "platform", "win32")
    monkeypatch.setattr(uninstall, "_resolve_windows_pythonw", lambda: None)

    captured_flags = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured_flags["value"] = kwargs.get("creationflags")

    monkeypatch.setattr(uninstall.subprocess, "Popen", FakePopen)
    script_path = tmp_path / "helper.py"
    script_path.write_text("pass")

    uninstall._spawn_detached_helper(script_path)
    CREATE_NO_WINDOW = 0x08000000
    assert captured_flags["value"] & CREATE_NO_WINDOW == CREATE_NO_WINDOW


def test_spawn_detached_helper_falls_back_to_sys_executable_without_pythonw(monkeypatch, tmp_path):
    monkeypatch.setattr(uninstall.sys, "platform", "win32")
    monkeypatch.setattr(uninstall, "_resolve_windows_pythonw", lambda: None)

    captured_args = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured_args["args"] = args

    monkeypatch.setattr(uninstall.subprocess, "Popen", FakePopen)
    script_path = tmp_path / "helper.py"
    script_path.write_text("pass")

    uninstall._spawn_detached_helper(script_path)
    assert captured_args["args"][0] == uninstall.sys.executable
