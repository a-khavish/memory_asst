# Contributing to memory_asst

Thanks for your interest in improving `memory_asst`. This project values
clear reasoning and test coverage over speed, so contributions that explain
*why* and come with tests are the easiest to accept.

## Getting set up

```bash
git clone <your fork>
cd memory_asst
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -e ".[dev,scheduling,screen_recording]"
```

On Linux, pywebview's GTK backend needs WebKit2GTK — see the README's
_Installing_ section for the `apt`/`dnf` command for your distro.

## Running the tests

```bash
python -m pytest tests/ -q
```

The suite is large (2,000+ tests) and runs headless. On a Linux CI/box without
a display, run it under a virtual display:

```bash
xvfb-run -a python -m pytest tests/ -q
```

A small number of timing-sensitive tests (the `test_screen_ir_toggle_strips_*`
family) can flake under heavy load; re-run them in isolation to confirm before
treating a failure as a regression.

## House style

- **Explain the "why."** This codebase documents non-obvious decisions inline,
  including the bug a change fixes. Match that.
- **Add a test for every behavioral change.** Prefer a focused regression test
  that would fail before your fix.
- **Don't weaken a security control** to make something easier. If a control is
  in your way, raise it in an issue first.
- **Keep the per-section accent colors distinct.** They are chosen for genuine
  visual separation (see the comments in `style.css`); don't add a new section
  color without checking it against the others.

## Security

Please report suspected vulnerabilities privately — see
[`SECURITY.md`](SECURITY.md). Do not open a public issue for a security bug.

## Pull requests

- Keep each PR focused on one logical change.
- Describe the user-visible effect and the reasoning.
- Make sure `pytest` passes locally (and that CI is green).
