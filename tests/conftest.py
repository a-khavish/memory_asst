"""
Shared test fixtures. Currently just the one below, but a real file
(not folded into each test module) specifically so it applies
automatically, everywhere, without every test file needing its own
copy-pasted version of it.
"""

import pytest


@pytest.fixture(autouse=True)
def _isolate_schedule_persistence(tmp_path, monkeypatch):
    """Redirects schedule_persistence.py's own on-disk storage to a
    fresh temp directory for every single test automatically, whether
    or not that test even knows schedule persistence exists.

    Why this needs to be autouse, unlike most of this project's own
    "isolate this path for the test" patterns (which are applied
    per-test, explicitly, only where relevant): unlike auth.py's own
    ~/.memory_asst usage (read-mostly and idempotent -- safe for
    Api.__init__ to touch on every construction, which is why the
    existing test suite never needed to isolate it), schedule
    persistence actively WRITES growing state to disk on every
    Schedule mutation (see schedule_selected_items/
    cancel_scheduled_items/_schedule_worker in webui_app.py) --
    including from plenty of tests that construct a plain Api() with
    no reason to think about schedule persistence at all. Without this
    fixture, those tests would accumulate real scheduled items in the
    developer's own actual ~/.memory_asst/scheduled_items.json across
    a whole test run, and -- worse -- a LATER test's fresh Api()
    would silently load that leftover data back in at construction
    time, corrupting an entirely unrelated test's expectations.

    A test that specifically wants to exercise schedule_persistence's
    own path-dependent behavior (see test_schedule_persistence.py)
    still explicitly monkeypatches SCHEDULE_DIR/SCHEDULE_PATH itself,
    same as always -- this fixture's own redirection just becomes the
    starting point that gets overridden, not a conflict."""
    from memory_asst import schedule_persistence
    monkeypatch.setattr(schedule_persistence, "SCHEDULE_DIR", tmp_path)
    monkeypatch.setattr(schedule_persistence, "SCHEDULE_PATH", tmp_path / "scheduled_items.json")
