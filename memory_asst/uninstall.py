"""
Full uninstall: removes user data, the OS-level autostart registration
(see autostart.py), the installed package itself, and -- when this
looks like a git-clone/extracted-zip source checkout rather than a
normal pip install -- the source folder itself, plus (best-effort,
safety-checked) the terminal/shell that launched the app, so its
prompt doesn't keep sitting in a now-deleted directory. Called from
webui_app.py's own uninstall_app, itself gated behind the same password
re-verification every other sensitive Account action requires.

# The problem this module exists to work around

A running program generally cannot delete itself. On Windows specifically,
an executable (or the interpreter running it) cannot unlink its own file
while it's still executing -- the file is locked for the process's whole
lifetime. Linux is more permissive (a process CAN unlink its own open
file; the directory entry disappears while the process keeps running off
the now-nameless inode until it exits), but reliably removing "everything,
including the thing currently doing the removing" is fragile there too,
especially once other files the running process depends on are also
being deleted mid-execution.

The standard, correct pattern -- what this module implements: the main
app doesn't delete anything about itself directly. It writes a small,
fully self-contained helper script to a temp location, launches it fully
DETACHED (survives the parent process exiting -- see
_spawn_detached_helper's own platform-specific flags), and the main app
then exits cleanly on its own (see webui_app.py's own uninstall_app,
which reuses the exact same shutdown-and-destroy-window sequence the
tray's own Quit action already uses). Only once the main process is
confirmed gone does the now-independent helper actually perform the
deletion -- nothing is still holding any of those files open by then.
The helper deletes itself last, once its own job is done.

# Progress feedback

Reported request: the person should see uninstallation actually
progressing, not just a single dialog at the very end with nothing in
between. Since the console is deliberately never shown (see
_spawn_detached_helper's own docstring), each step fires its own
short, auto-dismissing native notification (a very-short-timeout
MessageBoxTimeoutW on Windows, `notify-send` on Linux) as it starts,
in addition to the existing print() -- then the same real completion
dialog as before (a longer-timeout, real OK-button message box, with
the OS's own title-bar close button also always available) summarizes
the final outcome of every step, including the two new ones below.

# Closing the launching terminal, and why it runs BEFORE folder deletion

Reported concern, and confirmed directly: on Windows, a shell sitting
in this app's own folder (as its current directory) can hold that
directory open, which was actually causing the source-folder deletion
step below to remove everything INSIDE the folder but leave the
now-empty folder itself behind -- and separately, once the folder is
gone, that same terminal keeps showing the now-nonexistent path in its
prompt either way. Both are fixed by the same step, which is why it
runs first: the parent process ID captured at uninstall-start time
(the thing that actually launched this app -- typically a shell) is
checked against an allowlist of known shell/terminal executable names
(cmd.exe, powershell.exe, bash, zsh, and similar) before ever being
touched -- deliberately NOT killed unconditionally, since the parent
could just as easily be something that must never be killed this way
(Windows Explorer, an IDE's task runner, systemd, ...). Only a genuine
name match is terminated, followed by a short pause for the OS to
actually release its handle on the folder; anything else is left alone
and reported as skipped in the completion summary.

# Source-folder removal

`pip uninstall` only ever removes what pip itself installed. If this
was instead run from a git clone or an extracted zip (no `pip install`
at all, or `pip install -e .` pointed at that folder), the actual
source folder survives untouched. detect_project_root_to_remove below
recognizes that case (a `pyproject.toml` naming this same project,
sitting right next to a real `memory_asst/` package directory, and NOT
inside a `site-packages`/`dist-packages` tree) and, if found, the
helper deletes that whole folder too -- re-verifying the same markers
immediately before deleting, as a defense-in-depth check against the
baked-in path having somehow gone stale between generation and
execution. Runs AFTER the terminal-closing step above, not before --
see that section for why the order matters here.

# Why the helper script is fully self-contained, not importing anything
# from this project

The helper's own job includes removing the installed memory_asst
package itself (via `pip uninstall`). If the helper's own code depended
on importing from that same package first, it would need to have
already finished using it before triggering its own removal -- fragile,
and a needless risk for no benefit. Instead the helper is generated as
plain, dependency-free Python source (stdlib only), with the handful of
paths/registry keys/process IDs it needs to know about (the same ones
autostart.py and paths.py define, plus what start_uninstall computes
itself -- see build_helper_script) embedded directly as literal values
at generation time.

# What this module cannot verify from its own test suite

This project's own test suite runs FROM an installed copy of
memory_asst in this exact sandbox -- actually invoking `pip uninstall
-y memory_asst`, deleting this real source checkout, or killing this
test run's own parent process for real here would break the very run
testing it. The helper script's own deletion/termination logic is
instead tested in isolation, against fake/temporary paths and PIDs
standing in for the real ones, with the actual `pip uninstall`
subprocess call and any real process termination themselves mocked
out rather than genuinely executed -- the same honest limitation any
test suite has for code whose entire job is irreversibly removing the
thing running it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Optional

# Executable/process names (lowercase; Windows keeps its .exe suffix,
# Linux's /proc/<pid>/comm never has one) that are safe to terminate
# as part of "close the terminal that launched this app" -- see
# build_helper_script's own docstring section on why this is an
# allowlist, not "kill whatever the parent process turns out to be".
SHELL_PROCESS_NAMES = frozenset({
    "cmd.exe", "powershell.exe", "pwsh.exe",
    "bash", "zsh", "sh", "dash", "ksh", "fish", "csh", "tcsh",
})


def is_process_running(pid: int) -> bool:
    """Standalone, directly-testable version of the exact same check
    embedded in the generated helper script's own
    _main_process_still_running (see build_helper_script) -- kept as a
    real function here, not just string-template logic, specifically
    so this one piece of genuinely safety-critical logic (get this
    wrong and the helper either doesn't wait long enough before
    deleting files still in use, or hangs forever waiting for a PID
    that's already gone) can be verified directly against a real
    process in this project's own test suite, rather than trusted
    purely by inspection. The template string in build_helper_script
    is intentionally written to match this exactly."""
    if sys.platform == "win32":
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            exit_code = ctypes.c_ulong()
            STILL_ACTIVE = 259
            ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            ctypes.windll.kernel32.CloseHandle(handle)
            return exit_code.value == STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False
    except OSError:
        return False


def detect_project_root_to_remove(package_init_file: str) -> Optional[str]:
    """Given the path to memory_asst/__init__.py (i.e. `memory_asst.__file__`
    from the real, live import), returns the source-checkout folder to
    delete on top of `pip uninstall`, or None if this is an ordinary
    pip install with no extra folder to remove.

    A real, standalone, directly-testable function (not just inlined
    into the generated script's own template) for the same reason
    is_process_running above is: this is the one piece of logic
    deciding WHETHER an entire folder gets deleted, so it needs to be
    verifiable against real temporary directories in this project's
    own test suite, not just trusted by inspection. build_helper_script
    calls this same detection again, right before the actual deletion,
    as a second, defense-in-depth check against the path having gone
    stale between generation and execution -- see that function's own
    comment.

    Deliberately conservative -- every one of these must hold, or this
    returns None and nothing extra gets deleted:
      - Not somewhere under a `site-packages`/`dist-packages` tree
        (that's what a normal `pip install` looks like -- `pip
        uninstall` already covers it, and blindly deleting inside
        site-packages risks touching unrelated packages).
      - A `pyproject.toml` sits directly next to the `memory_asst/`
        package directory itself (not some unrelated ancestor folder),
        and it actually mentions "memory_asst" -- the real signature
        of this project's own repo/extracted-zip layout.
      - The candidate folder isn't the person's home directory or a
        filesystem root -- even if everything above somehow matched
        (it shouldn't be able to), those are never acceptable to
        recursively delete.
    """
    try:
        package_dir = Path(package_init_file).resolve().parent
    except (OSError, ValueError):
        return None
    project_root = package_dir.parent

    lowered_parts = [p.lower() for p in project_root.parts]
    if "site-packages" in lowered_parts or "dist-packages" in lowered_parts:
        return None

    pyproject = project_root / "pyproject.toml"
    if not pyproject.is_file():
        return None
    try:
        pyproject_text = pyproject.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    if "memory_asst" not in pyproject_text:
        return None
    if not (project_root / "memory_asst").is_dir():
        return None

    try:
        if project_root == Path.home().resolve():
            return None
    except OSError:
        pass
    if str(project_root) == project_root.anchor:  # a filesystem root, e.g. "/" or "C:\\"
        return None

    return str(project_root)


# A file the packaged installer writes into its own install directory
# (see packaging/build_installer.py), which is the ONLY thing that marks
# a folder as safe for the frozen-build uninstall step below to delete
# recursively. See detect_frozen_install_dir for why this is a planted
# marker rather than anything inferred from sys.executable's location.
FROZEN_INSTALL_MARKER = ".memory_asst_install"


def detect_frozen_install_dir(
    executable_path: Optional[str] = None,
    frozen: Optional[bool] = None,
) -> Optional[str]:
    """The directory to delete when this is a PACKAGED (PyInstaller)
    build rather than a pip install -- or None when it isn't one, or
    when the directory can't be positively confirmed as ours.

    # Why this exists at all

    Step 4 of the generated helper runs `pip uninstall -y memory_asst`,
    which is exactly right for every pip-based install. In a frozen
    build it is exactly wrong, and silently so: sys.executable is the
    bundled application itself, not a Python interpreter, so
    `[sys.executable, "-m", "pip", ...]` doesn't uninstall anything --
    it re-launches the app with arguments it doesn't understand.
    Nothing would be removed, and the uninstall would still report
    success. So a frozen build needs the opposite action: delete the
    install directory, and don't go near pip.

    # Why a planted marker file, and not just "the folder the exe is in"

    Deleting the parent directory of sys.executable, recursively, on
    the strength of sys.frozen alone, is not an acceptable risk. If
    someone has moved or extracted the executable somewhere shared --
    ~/bin, /usr/local/bin, a Downloads folder, the Desktop, a USB
    stick's root -- that would take every unrelated file sitting beside
    it. There is no reliable way to tell "a folder that is this app's
    installation" from "a folder that happens to contain this app's
    exe" by inspection after the fact.

    So the packaged installer states it, at install time, by writing
    FROZEN_INSTALL_MARKER into the directory it created. Its presence
    is a positive assertion by the installer that this directory exists
    solely to hold this application and may be removed wholesale. No
    marker means no deletion: the person is told, in the completion
    summary, to delete the folder themselves. That is a worse uninstall
    than the automatic one, and a far better outcome than the
    alternative, so it is the deliberate default for any case this
    can't positively confirm -- including a frozen build someone
    unpacked by hand.

    On top of the marker, the same conservative guards
    detect_project_root_to_remove applies also apply here: never a
    filesystem root, never the home directory, and never inside a
    site-packages/dist-packages tree (which would mean a pip install
    after all, where step 4's pip uninstall is the correct action).

    The parameters exist for testability -- the real call passes
    nothing and reads the live interpreter, while the test suite can
    hand it genuine temporary directories with and without a real
    marker file, which is the only honest way to verify a function
    whose job is authorizing a recursive delete.
    """
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if not is_frozen:
        return None

    try:
        exe = Path(executable_path or sys.executable).resolve()
    except (OSError, ValueError):
        return None
    install_dir = exe.parent

    if not (install_dir / FROZEN_INSTALL_MARKER).is_file():
        return None

    lowered_parts = [part.lower() for part in install_dir.parts]
    if "site-packages" in lowered_parts or "dist-packages" in lowered_parts:
        return None

    if str(install_dir) == install_dir.anchor:
        return None
    try:
        if install_dir == Path.home().resolve():
            return None
    except OSError:
        pass

    return str(install_dir)


def shortcut_paths_to_remove() -> list:
    """Every shortcut file the uninstall should delete, as plain
    strings for baking into the generated helper script.

    Asks shortcut.py itself rather than re-deriving the paths here --
    the one place in this module that imports from the project, and
    safe to, because it runs in the live app during start_uninstall
    (long before anything is removed), not inside the self-contained
    helper. shortcut.py's own paths() is therefore the single
    authoritative answer to what the shortcut consists of, and these
    two can't drift into disagreeing about what to delete.

    Returns [] on any failure, including on platforms where no
    shortcut type exists (macOS) -- there is simply nothing to remove
    then, which the summary reports as such.
    """
    try:
        from . import shortcut as _shortcut
        return [str(p) for p in _shortcut.paths(include_desktop=True)]
    except Exception:
        return []


def build_helper_script(
    main_pid: int,
    parent_pid: Optional[int] = None,
    project_root_to_delete: Optional[str] = None,
    extra_pids: Optional[list] = None,
    console_hwnd: Optional[int] = None,
    shortcut_files: Optional[list] = None,
    frozen_install_dir: Optional[str] = None,
) -> str:
    """Returns the full Python source of the detached helper script,
    parameterized with the main app's own process ID (so the helper
    knows what to wait for before starting real work -- see this
    module's own docstring on why nothing here runs until the main
    process is confirmed gone). Every path/registry-key literal below
    is deliberately duplicated from auth.py/paths.py/autostart.py's own
    real values rather than imported -- see this module's own docstring
    for why.

    extra_pids: PIDs of any other known child processes the caller
    was tracking at the moment uninstall started (e.g. the hotkey
    listener process, a running QuickTunnel/cloudflared process --
    see webui_app.py's own uninstall_app) -- the wait step below
    blocks on ALL of these, not just main_pid, before any deletion
    starts. This is a defense-in-depth safety net, not the primary
    fix for any one of them: the real fix for each individual child
    process is making sure ITS OWN shutdown path actually stops it
    (see _shutdown's own handling of self._tunnel, added after a
    confirmed report that one such child process surviving the main
    app closing -- sitting in this app's own folder as its inherited
    current directory -- was leaving an empty, undeleted folder behind
    even after the launching terminal was closed). This list exists so
    that if some OTHER child process leaks the same way in the future,
    uninstall still doesn't race ahead of it.

    console_hwnd: Windows only -- the HWND GetConsoleWindow() returned
    when called from inside the still-running main process (see
    start_uninstall), i.e. the actual console window THIS process is
    attached to, if any. This is the PRIMARY mechanism for closing the
    launching terminal now, not parent_pid/SHELL_PROCESS_NAMES: a
    reported real case (launched by typing directly into PowerShell)
    had its detected parent-process name not match the shell allowlist
    at all -- most likely because of a wrapper/launcher script sitting
    between the shell and the actual long-running interpreter (a
    console-script .bat shim, a py.exe launcher, etc.), something
    process-ancestry walking can't see through reliably. A console
    window handle sidesteps that whole problem: it doesn't matter what
    spawned this process or through how many layers of indirection --
    GetConsoleWindow() reports the one real console window this
    process's own output would go to, directly, and PostMessageW'ing
    WM_CLOSE to it is the same action as the person clicking that
    window's own titlebar X. None (pythonw.exe, no console attached at
    all -- the normal case for a background-launched app) means there
    genuinely is no console window to close, correctly. The
    parent_pid/SHELL_PROCESS_NAMES path below still runs afterward
    too, as a second, independent layer -- console-closing and
    process-killing can each catch a case the other one misses, and
    neither depends on the other having worked.

    Ends with a real, native message box summarizing exactly what
    happened -- not just a print() statement. This matters because
    _spawn_detached_helper deliberately detaches this process from the
    caller's own console (DETACHED_PROCESS on Windows, a new session on
    Linux -- see that function's own docstring), which means plain
    console output here has nowhere visible to actually go on Windows
    specifically; a print() alone would silently vanish. A message box
    doesn't have that problem -- it's a real, visible window regardless
    of whether any console exists at all. The message itself lists
    each step's own outcome (done, or a specific warning), not just a
    generic "finished" -- see _show_completion_message's own fallback
    chain for what happens if even a message box can't be shown."""
    extra_pids = [p for p in (extra_pids or []) if p]
    return textwrap.dedent(f"""\
        # Auto-generated by memory_asst's own uninstall_app -- safe to
        # delete once it finishes running. Fully self-contained
        # (stdlib only): see uninstall.py's own module docstring for
        # why this deliberately doesn't import from memory_asst itself.
        import os
        import shutil
        import subprocess
        import sys
        import time
        from pathlib import Path

        MAIN_PID = {main_pid!r}
        EXTRA_PIDS_TO_WAIT_FOR = {list(extra_pids)!r}
        PARENT_PID = {parent_pid!r}
        CONSOLE_HWND = {console_hwnd!r}
        PROJECT_ROOT_TO_DELETE = {project_root_to_delete!r}
        SHORTCUT_FILES = {list(shortcut_files or [])!r}
        FROZEN_INSTALL_DIR = {frozen_install_dir!r}
        FROZEN_INSTALL_MARKER = {FROZEN_INSTALL_MARKER!r}
        SHELL_PROCESS_NAMES = {sorted(SHELL_PROCESS_NAMES)!r}
        WAIT_TIMEOUT_SECONDS = 15
        TOTAL_STEPS = 6

        def _notify_progress(step_num, text):
            # A short, auto-dismissing native notification per step --
            # in ADDITION to print() below, not instead of it. Nothing
            # else is watching this process (see _spawn_detached_helper's
            # own docstring on why the console is deliberately never
            # shown), so this must never block waiting for a click;
            # each one dismisses itself quickly on its own, the same
            # auto-dismiss guarantee _show_completion_message's own
            # (longer, real) dialog below relies on. Best-effort only --
            # a failure here must never interrupt the actual uninstall
            # work around it.
            message = f"Step {{step_num}} of {{TOTAL_STEPS}}: {{text}}"
            print(message)
            if sys.platform == "win32":
                try:
                    import ctypes
                    MB_OK = 0x0
                    MB_ICONINFORMATION = 0x40
                    ctypes.windll.user32.MessageBoxTimeoutW(
                        0, message, "memory_asst -- Uninstalling...",
                        MB_OK | MB_ICONINFORMATION, 0, 1200)
                except Exception:
                    pass
            else:
                try:
                    subprocess.run(
                        ["notify-send", "memory_asst -- Uninstalling...", message],
                        check=False, capture_output=True, timeout=5)
                except Exception:
                    pass

        def _get_process_name(pid):
            # Cross-platform "what executable is this PID running" --
            # used ONLY to decide whether PARENT_PID is safe to
            # terminate (see the terminal-closing step in main() below,
            # and SHELL_PROCESS_NAMES's own comment in uninstall.py for
            # why this is an allowlist check, not an unconditional
            # kill). Returns None on any failure -- a PID this can't
            # identify is never treated as safe to touch.
            if sys.platform == "win32":
                try:
                    import ctypes
                    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                    handle = ctypes.windll.kernel32.OpenProcess(
                        PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    if not handle:
                        return None
                    buf = ctypes.create_unicode_buffer(260)
                    size = ctypes.c_ulong(260)
                    ok = ctypes.windll.kernel32.QueryFullProcessImageNameW(
                        handle, 0, buf, ctypes.byref(size))
                    ctypes.windll.kernel32.CloseHandle(handle)
                    if not ok:
                        return None
                    return os.path.basename(buf.value).lower()
                except Exception:
                    return None
            try:
                with open(f"/proc/{{pid}}/comm", "r") as f:
                    return f.read().strip().lower()
            except OSError:
                return None

        def _pid_still_running(pid):
            if sys.platform == "win32":
                import ctypes
                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                handle = ctypes.windll.kernel32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if not handle:
                    return False
                exit_code = ctypes.c_ulong()
                STILL_ACTIVE = 259
                ctypes.windll.kernel32.GetExitCodeProcess(
                    handle, ctypes.byref(exit_code))
                ctypes.windll.kernel32.CloseHandle(handle)
                return exit_code.value == STILL_ACTIVE
            try:
                os.kill(pid, 0)
                return True
            except (ProcessLookupError, PermissionError):
                return False
            except OSError:
                return False

        def _any_tracked_process_still_running():
            # MAIN_PID plus every EXTRA_PIDS_TO_WAIT_FOR entry (known
            # child processes -- the hotkey listener, a running
            # QuickTunnel/cloudflared process, etc. -- see
            # build_helper_script's own docstring for why: a single
            # lingering child can hold this app's own folder open
            # (its inherited current directory) long after the main
            # process itself is gone, which is exactly what caused a
            # reported empty-folder-left-behind failure this same
            # wait loop is meant to prevent).
            return _pid_still_running(MAIN_PID) or any(
                _pid_still_running(pid) for pid in EXTRA_PIDS_TO_WAIT_FOR)

        def _show_completion_message(title, message, timeout_seconds=25):
            # Tried in order, each one only if the previous genuinely
            # couldn't run -- not "prefer the first that works well",
            # "use the first that works AT ALL", since the whole point
            # is this must reach the person somehow. print() is always
            # attempted regardless (cheap, harmless, helps anyone who
            # does happen to have a visible console), and a text file
            # on their home directory is the final, always-possible
            # fallback if every interactive option fails -- something
            # findable later beats a message nobody ever saw.
            #
            # Every interactive option below is given a real timeout,
            # not left to block indefinitely on a click that might
            # never come -- nothing else is watching this process (see
            # _spawn_detached_helper's own comment on why the console
            # is deliberately never shown at all: the dialog is the
            # only thing meant to be visible), so a dialog nobody's
            # there to dismiss must not be able to keep this process
            # running forever either.
            print(message)
            shown = False
            if sys.platform == "win32":
                try:
                    import ctypes
                    MB_OK = 0x0
                    MB_ICONINFORMATION = 0x40
                    # MessageBoxTimeoutW -- undocumented in the formal
                    # Win32 API reference, but present in user32.dll
                    # on every Windows version since 2000 and widely
                    # relied on in practice for exactly this: a native
                    # message box that can auto-dismiss on its own.
                    # Falls back to the plain, always-documented
                    # MessageBoxW (blocking until clicked) if this
                    # specific entry point isn't available for some
                    # reason.
                    try:
                        ctypes.windll.user32.MessageBoxTimeoutW(
                            0, message, title, MB_OK | MB_ICONINFORMATION,
                            0, int(timeout_seconds * 1000))
                    except (AttributeError, OSError):
                        ctypes.windll.user32.MessageBoxW(
                            0, message, title, MB_OK | MB_ICONINFORMATION)
                    shown = True
                except Exception:
                    pass
            else:
                try:
                    import tkinter
                    from tkinter import messagebox
                    root = tkinter.Tk()
                    root.withdraw()
                    # Scheduled before the blocking showinfo() call
                    # below -- root.destroy() forces the dialog
                    # (a child of root) closed once this fires, even
                    # if nobody ever clicked it, the same auto-dismiss
                    # guarantee as MessageBoxTimeoutW above.
                    root.after(int(timeout_seconds * 1000), root.destroy)
                    messagebox.showinfo(title, message)
                    try:
                        root.destroy()
                    except tkinter.TclError:
                        pass  # already destroyed by the timeout itself
                    shown = True
                except Exception:
                    pass
                if not shown:
                    for cmd in (["zenity", "--info", "--title", title, "--text", message,
                                 "--timeout", str(timeout_seconds)],
                                ["notify-send", title, message]):
                        try:
                            subprocess.run(cmd, check=False, capture_output=True, timeout=10)
                            shown = True
                            break
                        except Exception:
                            continue
            if not shown:
                try:
                    note_path = Path.home() / "memory_asst_uninstall_complete.txt"
                    note_path.write_text(message)
                except OSError:
                    pass

        def _delete_folder_with_diagnosis(proot):
            # Reported real-world finding: even after the launching
            # terminal is confirmed closed, folder deletion can still
            # fail with WinError 32 ("used by another process") --
            # something ELSE has a handle on it. Two things, in order:
            #
            # 1. Retry with a short pause between attempts. Many causes
            #    of this are transient (most commonly on Windows: a
            #    sync client like OneDrive actively watching a folder
            #    under Documents, which is exactly where this project's
            #    own reported case was -- see the OneDrive check below)
            #    and clear up within a second or two on their own,
            #    without needing to identify or touch whatever's holding
            #    the lock at all.
            #
            # 2. If it's still failing after retries, walk the tree
            #    file-by-file to find out exactly WHICH file(s) are
            #    still locked, rather than just re-reporting shutil.
            #    rmtree's own error (which only ever names the first
            #    file it happened to choke on, not the full picture).
            #    This is real diagnostic value for next time, not just
            #    a nicer error message -- knowing the specific locked
            #    path is what actually lets a real fix get made, the
            #    same reasoning as the terminal-detection diagnostics
            #    above.
            #
            # Returns (True, None) on success, or (False, message) with
            # a message listing exactly what's still there, an OneDrive
            # hint if the folder is inside an OneDrive-synced path, and
            # the same manual-cleanup fallback advice as before.
            last_err = None
            for _attempt in range(4):
                try:
                    shutil.rmtree(proot)
                    return True, None
                except OSError as e:
                    last_err = e
                    time.sleep(1.0)

            still_locked = []
            try:
                for root, dirs, files in os.walk(proot):
                    for name in files:
                        fp = os.path.join(root, name)
                        try:
                            os.remove(fp)
                        except OSError:
                            still_locked.append(fp)
            except OSError:
                pass

            onedrive_hint = ""
            for env_var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
                onedrive_root = os.environ.get(env_var)
                if not onedrive_root:
                    continue
                try:
                    Path(proot).relative_to(Path(onedrive_root))
                except ValueError:
                    continue
                onedrive_hint = (
                    " This folder is inside your OneDrive-synced Documents folder -- "
                    "OneDrive's sync engine can transiently lock files while syncing. "
                    "Pausing OneDrive sync, or waiting a moment, before deleting the "
                    "folder manually often resolves this.")
                break

            if still_locked:
                shown_list = "; ".join(still_locked[:5])
                more = f" (+{{len(still_locked) - 5}} more)" if len(still_locked) > 5 else ""
                message = (
                    f"still in use: {{shown_list}}{{more}}.{{onedrive_hint}} If a "
                    "terminal/file explorer window still has it open, close that "
                    "and delete the folder manually.")
            else:
                message = (
                    f"({{last_err}}).{{onedrive_hint}} If a terminal/file explorer "
                    "window still has it open, close that and delete the folder "
                    "manually.")
            return False, message

        def main():
            steps = []

            print("memory_asst uninstall starting...")
            _notify_progress(1, "Waiting for the app to fully close...")
            deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
            while _any_tracked_process_still_running() and time.monotonic() < deadline:
                time.sleep(0.5)

            data_dir = Path.home() / ".memory_asst"
            _notify_progress(2, f"Removing app data ({{data_dir}})...")
            try:
                if data_dir.is_dir():
                    shutil.rmtree(data_dir)
                steps.append("- App data (recorded tasks, settings, credentials): removed.")
            except OSError as e:
                steps.append(f"- App data: COULD NOT fully remove ({{e}}).")

            _notify_progress(3, "Removing startup registration and shortcuts...")
            try:
                if sys.platform == "win32":
                    import winreg
                    try:
                        with winreg.OpenKey(
                            winreg.HKEY_CURRENT_USER,
                            r"Software\\Microsoft\\Windows\\CurrentVersion\\Run",
                            0, winreg.KEY_SET_VALUE,
                        ) as key:
                            winreg.DeleteValue(key, "memory_asst")
                    except FileNotFoundError:
                        pass
                else:
                    desktop_file = (Path.home() / ".config" / "autostart"
                                     / "memory_asst.desktop")
                    desktop_file.unlink(missing_ok=True)
                steps.append("- Startup registration: removed.")
            except OSError as e:
                steps.append(f"- Startup registration: COULD NOT remove ({{e}}).")

            # The applications-menu / Start Menu entry and desktop icon
            # (see shortcut.py) -- a separate thing from the autostart
            # registration just above, which is why it's reported on its
            # own line. The exact paths were baked in at generation time
            # from shortcut.py's own paths(), so this never has to
            # re-derive them (see shortcut_paths_to_remove). A shortcut
            # that isn't there is not a failure: the person may have
            # installed with --no-shortcut, or deleted it themselves.
            if not SHORTCUT_FILES:
                steps.append("- Shortcut: none to remove.")
            else:
                shortcuts_removed, shortcut_failures = 0, []
                for shortcut_path in SHORTCUT_FILES:
                    try:
                        target = Path(shortcut_path)
                        if target.exists():
                            target.unlink()
                            shortcuts_removed += 1
                    except OSError as e:
                        shortcut_failures.append(f"{{shortcut_path}} ({{e}})")
                if shortcut_failures:
                    steps.append("- Shortcut: COULD NOT remove "
                                 + "; ".join(shortcut_failures))
                elif shortcuts_removed:
                    steps.append(f"- Shortcut: removed ({{shortcuts_removed}} "
                                 f"file{{'s' if shortcuts_removed != 1 else ''}}).")
                else:
                    steps.append("- Shortcut: already gone.")

            # Two genuinely different programs to remove, depending on
            # how this was installed -- and running the wrong one is
            # silent rather than loud, which is why this branches
            # explicitly instead of trying both. See
            # detect_frozen_install_dir's own docstring: in a packaged
            # build sys.executable is the bundled app, not a Python
            # interpreter, so a pip uninstall there removes nothing at
            # all while still appearing to succeed.
            # Whether step 4's frozen branch genuinely removed the
            # application folder -- step 6's own summary line refers
            # back to it, and must not claim a removal that was
            # refused or only partly succeeded.
            frozen_dir_removed = False
            if FROZEN_INSTALL_DIR:
                _notify_progress(4, "Removing the installed application files...")
                try:
                    install_dir = Path(FROZEN_INSTALL_DIR)
                    # Re-verify the marker immediately before deleting,
                    # not just at generation time -- the same
                    # defense-in-depth re-check the source-folder step
                    # below does, and for the same reason: this
                    # authorizes a recursive delete, and the path could
                    # in principle have changed underneath us between
                    # this helper being written and being run.
                    if not (install_dir / FROZEN_INSTALL_MARKER).is_file():
                        steps.append(
                            "- memory_asst program: NOT removed -- "
                            f"{{install_dir}} no longer looks like an install "
                            "folder (its marker file is gone), so it was left "
                            "alone. Delete it yourself if it's still there.")
                    else:
                        shutil.rmtree(install_dir, ignore_errors=True)
                        if install_dir.exists():
                            leftovers = []
                            try:
                                leftovers = [p.name for p in install_dir.iterdir()]
                            except OSError:
                                pass
                            if leftovers:
                                steps.append(
                                    "- memory_asst program: MOSTLY removed, but some "
                                    f"files are still in {{install_dir}} "
                                    f"({{len(leftovers)}} left). Delete that folder "
                                    "yourself to finish.")
                            else:
                                # An empty-but-present folder is the
                                # known Windows case where something
                                # still holds the directory open -- see
                                # this module's own docstring on the
                                # launching terminal. Retry once after
                                # the terminal-closing step has run.
                                try:
                                    install_dir.rmdir()
                                    frozen_dir_removed = True
                                    steps.append("- memory_asst program: removed.")
                                except OSError:
                                    steps.append(
                                        "- memory_asst program: files removed; the "
                                        f"now-empty folder {{install_dir}} could not "
                                        "be deleted yet (something still has it "
                                        "open). It's safe to delete yourself.")
                        else:
                            frozen_dir_removed = True
                            steps.append("- memory_asst program: removed.")
                except Exception as e:
                    steps.append(
                        f"- memory_asst program: COULD NOT remove the install "
                        f"folder ({{e}}). Delete {{FROZEN_INSTALL_DIR}} yourself.")
            else:
                _notify_progress(4, "Removing the installed package (pip uninstall)...")
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", "pip", "uninstall", "-y", "memory_asst"],
                        check=False, capture_output=True, text=True,
                    )
                    if proc.returncode == 0:
                        steps.append("- memory_asst program: uninstalled.")
                    else:
                        steps.append(
                            "- memory_asst program: pip reported a problem removing it "
                            "(you may need to run 'pip uninstall memory_asst' yourself).")
                except Exception as e:
                    steps.append(f"- memory_asst program: could not run pip uninstall ({{e}}).")

            _notify_progress(5, "Checking whether the launching terminal can be closed...")
            console_closed = False
            try:
                if sys.platform == "win32" and CONSOLE_HWND:
                    # Primary mechanism now -- see build_helper_script's
                    # own docstring on why: this is the actual console
                    # window the main process was attached to,
                    # obtained directly via GetConsoleWindow() before
                    # it exited, not something inferred by walking
                    # process ancestry and guessing at executable
                    # names. PostMessageW(WM_CLOSE) is the same signal
                    # Windows sends when a person clicks that window's
                    # own titlebar X -- by the time this step runs the
                    # main app has already exited, so the console
                    # should be sitting idle at its shell prompt with
                    # nothing to interrupt.
                    import ctypes
                    WM_CLOSE = 0x0010
                    ok = ctypes.windll.user32.PostMessageW(CONSOLE_HWND, WM_CLOSE, 0, 0)
                    if ok:
                        console_closed = True
                        time.sleep(1.0)  # give the OS a moment to actually release it
            except Exception:
                pass

            try:
                if not PARENT_PID or PARENT_PID <= 4:
                    if console_closed:
                        steps.append("- Terminal window: closed.")
                    else:
                        steps.append(
                            "- Terminal window: skipped (no launching process ID was "
                            "available to check).")
                elif not _pid_still_running(PARENT_PID):
                    steps.append(
                        "- Terminal window: closed." if console_closed else
                        "- Terminal window: already closed on its own before this "
                        "finished.")
                else:
                    detected_name = _get_process_name(PARENT_PID)
                    if detected_name is None:
                        steps.append(
                            ("- Terminal window: closed" if console_closed else
                             "- Terminal window: left open") +
                            f" (could not determine what process PID {{PARENT_PID}} is).")
                    elif detected_name not in SHELL_PROCESS_NAMES:
                        # Reported this exact case: PowerShell was the
                        # real launcher, but the detected name still
                        # didn't match SHELL_PROCESS_NAMES -- surfacing
                        # the actual detected name here (rather than
                        # the old, uninformative "not a recognized
                        # shell, or already closed" that collapsed
                        # every possible cause into one unhelpful
                        # line) is what actually lets this list get
                        # fixed, instead of guessing blindly at what
                        # to add to it. Likely a wrapper/launcher
                        # script sitting between the shell and the
                        # actual process (see this parameter's own
                        # docstring) -- exactly what CONSOLE_HWND above
                        # is meant to sidestep.
                        steps.append(
                            ("- Terminal window: closed" if console_closed else
                             "- Terminal window: left open") +
                            f" (detected process '{{detected_name}}', not in the "
                            "recognized shell list).")
                    else:
                        if sys.platform == "win32":
                            subprocess.run(
                                ["taskkill", "/PID", str(PARENT_PID), "/T", "/F"],
                                check=False, capture_output=True)
                        else:
                            os.kill(PARENT_PID, 15)  # SIGTERM -- ask nicely first
                            time.sleep(0.3)
                            try:
                                os.kill(PARENT_PID, 0)  # still there?
                                os.kill(PARENT_PID, 9)  # SIGKILL
                            except OSError:
                                pass  # already gone -- SIGTERM alone was enough
                        # Reported real-world finding: on Windows, a shell
                        # sitting in this folder (its own current directory)
                        # can hold the directory itself open, which made
                        # the source-folder deletion step below fail even
                        # though killing that shell was the actual fix --
                        # confirmed directly. This step MUST run before
                        # that one, not after, for that fix to matter; a
                        # short pause here gives the OS a moment to
                        # actually release the handle once the process is
                        # gone, before the very next step tries to delete
                        # that same folder.
                        time.sleep(1.0)
                        steps.append(f"- Terminal window: closed (was '{{detected_name}}').")
            except Exception as e:
                steps.append(f"- Terminal window: COULD NOT close ({{e}}).")

            _notify_progress(6, "Removing the source folder...")
            if PROJECT_ROOT_TO_DELETE:
                try:
                    proot = Path(PROJECT_ROOT_TO_DELETE)
                    # Re-verify the same markers detect_project_root_to_remove
                    # already checked, right before actually deleting --
                    # defense in depth against this baked-in path having
                    # somehow gone stale between generation and now (see
                    # uninstall.py's own docstring on this).
                    pyproject = proot / "pyproject.toml"
                    looks_right = (
                        proot.is_dir()
                        and proot != Path.home()
                        and str(proot) != proot.anchor
                        and pyproject.is_file()
                        and "memory_asst" in pyproject.read_text(encoding="utf-8", errors="ignore")
                        and (proot / "memory_asst").is_dir()
                    )
                    if looks_right:
                        ok, err_message = _delete_folder_with_diagnosis(proot)
                        if ok:
                            steps.append(f"- Source folder ({{proot}}): removed.")
                        else:
                            steps.append(f"- Source folder: COULD NOT fully remove {{err_message}}")
                    else:
                        steps.append(
                            "- Source folder: skipped (safety check failed at delete "
                            "time -- left in place).")
                except OSError as e:
                    steps.append(
                        f"- Source folder: COULD NOT fully remove ({{e}}) -- if a "
                        "terminal/file explorer window still has it open, close "
                        "that and delete the folder manually.")
            elif FROZEN_INSTALL_DIR:
                # A packaged build has no source checkout by
                # definition -- saying "installed via pip" here would
                # be actively wrong, since step 4 just took the
                # frozen-install branch precisely because pip wasn't
                # involved at all.
                steps.append(
                    "- Source folder: not applicable (packaged install -- the "
                    + ("application folder was removed in the step above)."
                       if frozen_dir_removed else
                       "application folder is the step above)."))
            else:
                steps.append(
                    "- Source folder: not applicable (installed via pip, no separate "
                    "source checkout found).")

            print("Uninstall complete.")
            summary = "memory_asst has been uninstalled.\\n\\n" + "\\n".join(steps)
            _show_completion_message("memory_asst -- Uninstall Complete", summary)

            try:
                Path(__file__).unlink(missing_ok=True)
            except OSError:
                pass

        if __name__ == "__main__":
            main()
        """)


def _resolve_windows_pythonw() -> Optional[str]:
    """pythonw.exe next to sys.executable, if it exists -- the
    windowless variant of the interpreter, which never allocates a
    console window at all when launched, unlike python.exe (which
    allocates one regardless of DETACHED_PROCESS/CREATE_NO_WINDOW
    creation flags in some circumstances -- using the windowless
    interpreter itself is the more reliable fix, not just a creation
    flag). Same helper autostart.py already has for the exact same
    reason, duplicated here rather than imported -- see this module's
    own module docstring on why the generated helper script is
    self-contained and doesn't import from this project's own package,
    but that reasoning doesn't apply to THIS function (it runs in the
    parent process, calling this to build the Popen command, not
    inside the generated script itself), so the duplication here is
    purely to avoid a cross-module dependency for four lines of code,
    not a correctness requirement the way it is for the script
    template. Returns None if there's no pythonw.exe alongside the
    current interpreter."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return str(candidate) if candidate.is_file() else None


def _spawn_detached_helper(script_path: Path) -> bool:
    """Launches the helper script as a genuinely independent process --
    NOT a child that dies when this one exits. Windows:
    DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP, so it isn't tied to
    this process's own console or job object. Linux/macOS:
    start_new_session=True, which detaches it from this process's own
    session/controlling terminal (the same mechanism a proper daemon
    uses to survive its parent exiting). Returns False (never raises)
    if spawning fails for any reason -- the caller (uninstall_app) must
    NOT proceed with shutting the main app down if this returns False,
    or the whole uninstall would silently never happen.

    Reported request: the ONLY thing visible during/after uninstall
    should be the completion dialog (see _show_completion_message) --
    no separate console/terminal window at all, on either platform.
    Three things combine to guarantee that:
      - Windows: pythonw.exe (see _resolve_windows_pythonw above) is
        used instead of python.exe whenever it's available, since
        python.exe allocates its own console window on launch
        regardless of DETACHED_PROCESS -- that flag only controls
        whether it's attached to the PARENT's console, not whether it
        gets a new one of its own. pythonw.exe never allocates one at
        all. CREATE_NO_WINDOW is also passed as a second, redundant
        safeguard for the rare case pythonw.exe isn't found and this
        falls back to python.exe.
      - Both platforms: stdout/stderr are redirected to os.devnull --
        the generated script's own print() calls become harmless
        no-ops rather than potentially surfacing on some inherited
        terminal (most relevant on Linux, where a background process
        can still share its parent's own stdout/stderr unless this is
        done explicitly)."""
    python_exe = sys.executable
    if sys.platform == "win32":
        python_exe = _resolve_windows_pythonw() or sys.executable
    try:
        with open(os.devnull, "wb") as devnull:
            if sys.platform == "win32":
                DETACHED_PROCESS = 0x00000008
                CREATE_NEW_PROCESS_GROUP = 0x00000200
                CREATE_NO_WINDOW = 0x08000000
                subprocess.Popen(
                    [python_exe, str(script_path)],
                    creationflags=(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                                   | CREATE_NO_WINDOW),
                    stdout=devnull, stderr=devnull, stdin=subprocess.DEVNULL,
                    close_fds=True,
                )
            else:
                subprocess.Popen(
                    [python_exe, str(script_path)],
                    start_new_session=True,
                    stdout=devnull, stderr=devnull, stdin=subprocess.DEVNULL,
                    close_fds=True,
                )
        return True
    except Exception:
        return False


def start_uninstall(main_pid: Optional[int] = None, extra_pids: Optional[list] = None) -> bool:
    """Writes the helper script to a temp file and launches it
    detached. Returns True only if the helper was genuinely spawned
    successfully -- the caller (webui_app.Api.uninstall_app) must only
    proceed to actually shut the app down if this returns True;
    returning False here means nothing has happened yet at all (no
    data touched, nothing removed), safe to just report the failure
    and leave the app running normally.

    Computes the two extras here, in the live process (before anything
    is torn down), since the generated helper is stdlib-only and can't
    import memory_asst itself to work these out on its own (see this
    module's own docstring): os.getppid() for the "close the launching
    terminal" step, and detect_project_root_to_remove against the
    real, live `memory_asst.__file__` for the "delete the source
    folder" step. Both are wrapped so a failure to compute either one
    never blocks the uninstall itself from starting -- they just come
    through as None, and the corresponding step reports itself as not
    applicable.

    extra_pids: PIDs of any other known child processes the caller
    (webui_app.Api.uninstall_app) was tracking at call time -- e.g. the
    hotkey listener process, a running QuickTunnel/cloudflared process
    -- captured by the caller BEFORE it shuts any of them down, so
    build_helper_script's own wait step can confirm every one of them
    has genuinely exited too, not just the main app itself, before any
    deletion starts. See build_helper_script's own docstring for the
    concrete report this traces back to."""
    pid = main_pid if main_pid is not None else os.getpid()

    try:
        parent_pid = os.getppid()
    except OSError:
        parent_pid = None

    console_hwnd = None
    if sys.platform == "win32":
        try:
            import ctypes
            # The real console window THIS process is attached to,
            # if any -- see build_helper_script's own console_hwnd
            # docstring for why this is now the primary mechanism for
            # closing the launching terminal, not parent_pid alone.
            # Must be captured here, in the live process, before it
            # exits -- GetConsoleWindow() only ever reports the
            # CALLING process's own console, so the detached helper
            # (a separate process entirely) has no way to ask this
            # question about the main app itself after the fact.
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            console_hwnd = hwnd if hwnd else None
        except Exception:
            console_hwnd = None

    project_root = None
    try:
        import memory_asst as _self_package
        project_root = detect_project_root_to_remove(_self_package.__file__)
    except Exception:
        project_root = None

    # Which of the two "remove the program itself" actions the helper
    # should take -- see detect_frozen_install_dir. None means the
    # ordinary pip install, which is the overwhelmingly common case and
    # the correct fallback for anything this can't positively identify
    # as a packaged build.
    frozen_install_dir = None
    try:
        frozen_install_dir = detect_frozen_install_dir()
    except Exception:
        frozen_install_dir = None

    # Asked here, in the live process, for the same reason project_root
    # is: the generated helper is stdlib-only and cannot import
    # shortcut.py to work these out for itself.
    try:
        shortcut_files = shortcut_paths_to_remove()
    except Exception:
        shortcut_files = []

    try:
        fd, path_str = tempfile.mkstemp(prefix="memory_asst_uninstall_", suffix=".py")
        with os.fdopen(fd, "w") as f:
            f.write(build_helper_script(
                pid, parent_pid, project_root, extra_pids, console_hwnd,
                shortcut_files, frozen_install_dir,
            ))
        return _spawn_detached_helper(Path(path_str))
    except OSError:
        return False
