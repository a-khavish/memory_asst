"""Lets `python -m memory_asst ...` work as a direct equivalent to the
`memory_asst` console-script entry point (see pyproject.toml's
[project.scripts]) -- genuinely useful, not just a convention-following
nicety: on Windows, that console script is a small, auto-generated,
*unsigned* memory_asst.exe launcher stub, exactly the kind of thing a
locked-down machine's Application Control policy (WDAC/AppLocker) can
block outright even though the underlying python.exe running it is
itself already trusted -- `python -m memory_asst` sidesteps that stub
entirely by invoking python.exe directly, which is enough to work
around that specific class of block without needing an IT-side policy
change at all.

    python -m memory_asst --launch

works exactly like:

    memory_asst --launch
"""

from .cli import main

if __name__ == "__main__":
    main()
