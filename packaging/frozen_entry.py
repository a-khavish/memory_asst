"""
The entry script PyInstaller bundles as the application's own main
module (see memory_asst.spec) -- NOT memory_asst/cli.py directly, for
two specific reasons that only apply to a packaged build.

# 1. Double-clicking has to open the app

cli.py's main() treats a bare invocation with no arguments as a usage
message ("memory_asst is a GUI app now. Run: memory_asst --launch"),
which is right for a command someone typed and wrong for an icon
someone double-clicked -- there is no terminal to read that message in,
so the app would appear to do nothing at all. This injects --launch
when the packaged executable is started with no arguments, while still
passing through any arguments that ARE given, so the bundled exe stays
a usable CLI too (`memory_asst.exe --doc`, `--headless`, and so on all
still work).

# 2. Multiprocessing has to be frozen-safe before anything else runs

This app starts a real child process for the global hotkey listener
(see hotkey_process.py). On Windows -- and anywhere else using the
"spawn" start method -- a frozen build re-executes the bundled
executable itself to create that child, which without
multiprocessing.freeze_support() means the child re-runs the whole
application from the top instead of the worker function: the classic
symptom is an endless cascade of new app windows. freeze_support() must
be the first thing called after the import, before any other code can
start a process, which is exactly what this script guarantees and what
sticking the call inside cli.py's main() would not (cli.py is also the
ordinary pip-installed entry point, where the call is a no-op at best
and a complication at worst).
"""

from __future__ import annotations

import multiprocessing
import sys


def main() -> None:
    # Must come first -- see this module's own docstring, reason 2.
    multiprocessing.freeze_support()

    # Only a genuinely bare invocation gets --launch. Anything the
    # person actually passed is left exactly as given, including flags
    # this doesn't know about, so the bundled exe's CLI behaves
    # identically to the pip-installed one.
    if len(sys.argv) == 1:
        sys.argv.append("--launch")

    from memory_asst.cli import main as cli_main

    cli_main()


if __name__ == "__main__":
    main()
