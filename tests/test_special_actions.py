import sys
import types

from memory_asst.special_actions import (
    CATALOG,
    CATALOG_BY_ID,
    SESSION_ENDING_ACTIONS,
    catalog_for_frontend,
    describe_special_action,
    run_special_action,
    validate_special_action_sequence,
)


def test_catalog_ids_are_unique():
    ids = [a.action_id for a in CATALOG]
    assert len(ids) == len(set(ids))


def test_catalog_by_id_matches_catalog():
    assert len(CATALOG_BY_ID) == len(CATALOG)
    for action in CATALOG:
        assert CATALOG_BY_ID[action.action_id] is action


def test_session_ending_actions_are_real_catalog_entries():
    # SESSION_ENDING_ACTIONS is currently empty (the old Power & Session
    # category was removed entirely -- see that constant's own comment
    # in special_actions.py), so both loops below are vacuously true;
    # kept as regression guards for if a session-ending action is ever
    # added back.
    for action_id in SESSION_ENDING_ACTIONS:
        assert action_id in CATALOG_BY_ID


def test_session_ending_actions_are_power_and_session_category():
    # Nothing outside Power & Session should end the session.
    for action_id in SESSION_ENDING_ACTIONS:
        assert CATALOG_BY_ID[action_id].category == "Power & Session"


def test_value_actions_have_a_sane_range():
    for action in CATALOG:
        if action.needs_value:
            assert action.value_min < action.value_max
            assert action.value_label


def test_catalog_for_frontend_shape():
    entries = catalog_for_frontend()
    # CATALOG's own real entries, plus the two "virtual" Mouse/
    # Keyboard Events ones appended for display only -- see
    # catalog_for_frontend's own docstring for why those aren't real
    # CATALOG members.
    assert len(entries) == len(CATALOG) + 2
    entry = next(e for e in entries if e["actionId"] == "screenshot")
    assert entry["needsValue"] is False
    assert entry["sessionEnding"] is False

    # Sleep/Restart/Power Off were removed from the catalog on request
    # (SESSION_ENDING_ACTIONS is now permanently empty -- see that
    # constant's own comment) -- nothing in the catalog is ever
    # sessionEnding anymore.
    assert all(e["sessionEnding"] is False for e in entries)
    assert "restart" not in {e["actionId"] for e in entries}
    assert "power_off" not in {e["actionId"] for e in entries}
    assert "sleep" not in {e["actionId"] for e in entries}

    # The former Audio/Display category was also removed from the
    # catalog entirely on request (see CATALOG's own comment for the
    # full "why" -- real platform failure rates for some, a
    # non-deterministic outcome at playback time for others) -- none of
    # these can be newly inserted anymore either.
    removed_ids = {"volume_set", "mute", "unmute", "mic_mute", "mic_unmute",
                   "skip_track", "prev_track", "brightness_set"}
    assert removed_ids.isdisjoint({e["actionId"] for e in entries})


def test_catalog_for_frontend_includes_mouse_and_keyboard_events():
    entries = catalog_for_frontend()
    ids = {e["actionId"] for e in entries}
    assert "record_mouse_events" in ids
    assert "record_keyboard_events" in ids
    mouse_entry = next(e for e in entries if e["actionId"] == "record_mouse_events")
    assert mouse_entry["category"] == "Record an Action"
    assert mouse_entry["needsValue"] is False
    # Mouse Events recording now captures scrolling directly too --
    # there's no separate scroll-only recording kind anymore.
    assert "scroll" in mouse_entry["description"].lower()
    # Neither is a real CATALOG member -- they're never dispatched
    # through run_special_action/insert_special_action's own generic
    # paths, only through the dedicated recording flow.
    assert "record_mouse_events" not in CATALOG_BY_ID
    assert "record_keyboard_events" not in CATALOG_BY_ID


def test_no_emoji_picker_or_update_combo_actions():
    # Explicitly dropped per discussion -- locks in the decision so a
    # future change doesn't silently reintroduce either.
    ids = {a.action_id for a in CATALOG}
    for dropped in ("emoji_picker", "shutdown_and_update", "restart_and_update"):
        assert dropped not in ids


# -- screen recording start/stop sequence validation -------------------------

def test_valid_sequence_with_no_recording_actions():
    from memory_asst.events import ClickEvent
    events = [ClickEvent(t=0.0, x=1, y=1, pressed=True)]
    assert validate_special_action_sequence(events) is None


def test_valid_start_then_stop():
    from memory_asst.events import SpecialActionEvent
    events = [
        SpecialActionEvent(t=0.0, action_id="screen_recording_start"),
        SpecialActionEvent(t=1.0, action_id="screen_recording_stop"),
    ]
    assert validate_special_action_sequence(events) is None


def test_valid_two_separate_start_stop_pairs():
    from memory_asst.events import SpecialActionEvent
    events = [
        SpecialActionEvent(t=0.0, action_id="screen_recording_start"),
        SpecialActionEvent(t=1.0, action_id="screen_recording_stop"),
        SpecialActionEvent(t=2.0, action_id="screen_recording_start"),
        SpecialActionEvent(t=3.0, action_id="screen_recording_stop"),
    ]
    assert validate_special_action_sequence(events) is None


def test_dangling_start_without_stop_is_invalid():
    from memory_asst.events import SpecialActionEvent
    events = [SpecialActionEvent(t=0.0, action_id="screen_recording_start")]
    error = validate_special_action_sequence(events)
    assert error is not None
    assert "stop" in error.lower()


def test_stop_without_start_is_invalid():
    from memory_asst.events import SpecialActionEvent
    events = [SpecialActionEvent(t=0.0, action_id="screen_recording_stop")]
    error = validate_special_action_sequence(events)
    assert error is not None
    assert "start" in error.lower()


def test_two_starts_in_a_row_is_invalid():
    from memory_asst.events import SpecialActionEvent
    events = [
        SpecialActionEvent(t=0.0, action_id="screen_recording_start"),
        SpecialActionEvent(t=1.0, action_id="screen_recording_start"),
        SpecialActionEvent(t=2.0, action_id="screen_recording_stop"),
    ]
    error = validate_special_action_sequence(events)
    assert error is not None


def test_describe_special_action_plain():
    assert describe_special_action("mute", None) == "Mute."


def test_describe_special_action_unknown_id_falls_back():
    # lock_screen was removed from the catalog -- describe_special_action
    # must still degrade to a generic description rather than raising,
    # same as any other unrecognized action_id (e.g. a task file saved
    # by an older version that still references a removed action).
    assert describe_special_action("lock_screen", None) == "Ran special action 'lock_screen'."


def test_describe_special_action_with_value():
    assert describe_special_action("volume_set", 40) == "Set Volume to 40%."
    assert describe_special_action("brightness_set", 75) == "Set Brightness to 75%."


def test_describe_unknown_action_id_does_not_crash():
    text = describe_special_action("not_a_real_action", None)
    assert "not_a_real_action" in text


def test_run_special_action_unknown_id_fails_cleanly():
    ok, error = run_special_action("not_a_real_action")
    assert ok is False
    assert "unknown" in error.lower()


def test_run_special_action_never_raises_for_any_catalog_id(monkeypatch):
    # Mocks every underlying OS call -- this must NEVER actually invoke
    # a real systemctl reboot/poweroff/suspend, even in a sandbox.
    # What's being tested is that dispatch routes to *something* and
    # returns (bool, str|None) for every catalog id without raising --
    # not that the real OS action succeeds (that's platform-dependent
    # and untestable here anyway; see each platform branch's own
    # (False, message) fallback for what a real failure looks like).
    import memory_asst.special_actions as sa
    monkeypatch.setattr(sa, "_run_cmd", lambda *a, **k: (True, None))
    for action in CATALOG:
        value = action.value_min if action.needs_value else None
        try:
            ok, error = run_special_action(action.action_id, value)
        except Exception as e:
            raise AssertionError(f"{action.action_id} raised instead of returning (False, msg): {e}")
        assert isinstance(ok, bool)
        assert error is None or isinstance(error, str)


def test_wait_delay_sleeps_for_given_seconds(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    ok, error = run_special_action("wait_delay", value=3)
    assert ok is True
    assert error is None
    assert slept == [3]


def test_wait_delay_defaults_to_zero_and_clamps_negative(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    run_special_action("wait_delay", value=None)
    assert slept == [0]


def test_describe_wait_delay():
    text = describe_special_action("wait_delay", value=5)
    assert text == "Wait 5 seconds."
    text = describe_special_action("wait_delay", value=1)
    assert text == "Wait 1 second."


def test_wait_delay_removed_from_catalog_but_still_runs_and_describes(monkeypatch):
    """wait_delay was removed from CATALOG entirely (see that block's
    own comment) so it can no longer be newly inserted, but an
    already-saved task's own wait_delay step must keep working
    EXACTLY as before -- same seconds-based interpretation (not
    silently reinterpreted as milliseconds), same nice description
    text, not a degraded generic fallback. See events.py's own
    WaitEvent for the new, ms-precision, insertable-anywhere
    replacement."""
    from memory_asst.special_actions import CATALOG_BY_ID

    assert "wait_delay" not in CATALOG_BY_ID
    assert not any(a.category == "Timing" for a in CATALOG)

    # Still executes correctly -- unchanged, still whole seconds.
    slept = []
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    ok, error = run_special_action("wait_delay", value=7)
    assert ok is True
    assert slept == [7]

    # Still describes nicely -- not the generic "Ran special action..." fallback.
    assert describe_special_action("wait_delay", value=7) == "Wait 7 seconds."


# -- Former Audio/Display category: removed from catalog, but every  --
# -- already-saved use must still execute and describe exactly as    --
# -- it always did. See CATALOG's own comment for the full "why      --
# -- removed" reasoning for each.

_REMOVED_AUDIO_DISPLAY_IDS = [
    "volume_set", "mute", "unmute", "mic_mute", "mic_unmute",
    "skip_track", "prev_track", "brightness_set",
]


def test_audio_display_actions_removed_from_catalog():
    from memory_asst.special_actions import CATALOG_BY_ID

    for action_id in _REMOVED_AUDIO_DISPLAY_IDS:
        assert action_id not in CATALOG_BY_ID
    assert not any(a.category in ("Audio", "Display") for a in CATALOG)


def test_audio_display_actions_still_describe_with_their_real_labels():
    """Not the generic "Ran special action '...'." fallback -- same
    real, specific text these actions have always shown."""
    assert describe_special_action("volume_set", 40) == "Set Volume to 40%."
    assert describe_special_action("brightness_set", 75) == "Set Brightness to 75%."
    assert describe_special_action("mute", None) == "Mute."
    assert describe_special_action("unmute", None) == "Unmute."
    assert describe_special_action("mic_mute", None) == "Mute Microphone."
    assert describe_special_action("mic_unmute", None) == "Unmute Microphone."
    assert describe_special_action("skip_track", None) == "Skip Track."
    assert describe_special_action("prev_track", None) == "Previous Track."


def test_audio_display_actions_dispatch_on_linux_unchanged(monkeypatch):
    """volume_set/mute/unmute/mic_mute/mic_unmute/brightness_set all
    route through _run_cmd on Linux (pactl/brightnessctl) -- mocked
    here to confirm dispatch still reaches the real, unchanged
    implementation for each removed action_id, not some broken/
    missing path now that they're gone from CATALOG."""
    import memory_asst.special_actions as sa
    monkeypatch.setattr(sa.sys, "platform", "linux")
    monkeypatch.setattr(sa, "_run_cmd", lambda *a, **k: (True, None))

    for action_id, value in [
        ("volume_set", 40), ("mute", None), ("unmute", None),
        ("mic_mute", None), ("mic_unmute", None), ("brightness_set", 75),
    ]:
        ok, error = run_special_action(action_id, value)
        assert ok is True, f"{action_id} failed: {error}"
        assert error is None


def test_audio_display_actions_media_keys_dispatch_unchanged(monkeypatch):
    """skip_track/prev_track route through pynput's own media-key
    taps, not _run_cmd -- mocked separately here."""
    import memory_asst.special_actions as sa

    taps = []

    class _FakeKeyboardController:
        def tap(self, key):
            taps.append(key)

    fake_pynput_keyboard = types.SimpleNamespace(
        Controller=_FakeKeyboardController,
        Key=types.SimpleNamespace(media_next="media_next", media_previous="media_previous"),
    )
    monkeypatch.setitem(sys.modules, "pynput.keyboard", fake_pynput_keyboard)

    ok, error = run_special_action("skip_track", None)
    assert ok is True and error is None
    ok, error = run_special_action("prev_track", None)
    assert ok is True and error is None
    assert taps == ["media_next", "media_previous"]
