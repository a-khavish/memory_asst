import json

import pytest

from memory_asst import hotkeys


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Point CONFIG_PATH at a throwaway file so tests never touch the
    real user config, and so each test starts from a clean slate."""
    monkeypatch.setattr(hotkeys, "CONFIG_PATH", tmp_path / "config.json")
    yield


def test_defaults_when_unconfigured():
    assert hotkeys.get_start_hotkey() == hotkeys.DEFAULT_RECORD_TOGGLE
    assert hotkeys.get_stop_hotkey() == hotkeys._LEGACY_DEFAULT_STOP
    assert not hotkeys.is_start_customized()
    assert not hotkeys.is_stop_customized()


def test_set_start_hotkey_persists():
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f11")
    assert hotkeys.get_start_hotkey() == "<ctrl>+<alt>+f11"
    assert hotkeys.is_start_customized()
    # Stop hotkey is untouched
    assert hotkeys.get_stop_hotkey() == hotkeys._LEGACY_DEFAULT_STOP


def test_set_stop_hotkey_persists_independently():
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f11")
    hotkeys.set_stop_hotkey("<ctrl>+<alt>+f12")
    assert hotkeys.get_start_hotkey() == "<ctrl>+<alt>+f11"
    assert hotkeys.get_stop_hotkey() == "<ctrl>+<alt>+f12"


def test_reset_start_hotkey_restores_default():
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f11")
    hotkeys.reset_start_hotkey()
    assert hotkeys.get_start_hotkey() == hotkeys.DEFAULT_RECORD_TOGGLE
    assert not hotkeys.is_start_customized()


def test_reset_one_does_not_affect_the_other():
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f11")
    hotkeys.set_stop_hotkey("<ctrl>+<alt>+f12")
    hotkeys.reset_start_hotkey()
    assert hotkeys.get_start_hotkey() == hotkeys.DEFAULT_RECORD_TOGGLE
    assert hotkeys.get_stop_hotkey() == "<ctrl>+<alt>+f12"


def test_candidate_by_number_valid():
    c = hotkeys.candidate_by_number(1)
    assert c is not None
    assert c.hotkey == hotkeys.CANDIDATES[0].hotkey


def test_candidate_by_number_out_of_range():
    assert hotkeys.candidate_by_number(0) is None
    assert hotkeys.candidate_by_number(999) is None


def test_label_for_known_and_unknown_hotkey():
    known = hotkeys.CANDIDATES[0]
    assert hotkeys.label_for(known.hotkey) == known.label
    assert hotkeys.label_for("<ctrl>+z") == "<ctrl>+z"  # unknown -> raw string


def test_config_file_is_valid_json_on_disk(tmp_path):
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f11")
    on_disk = json.loads(hotkeys.CONFIG_PATH.read_text())
    assert on_disk["start_hotkey"] == "<ctrl>+<alt>+f11"


def test_corrupt_config_file_falls_back_to_defaults():
    hotkeys.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    hotkeys.CONFIG_PATH.write_text("{not valid json")
    assert hotkeys.get_start_hotkey() == hotkeys.DEFAULT_RECORD_TOGGLE
    assert hotkeys.get_stop_hotkey() == hotkeys._LEGACY_DEFAULT_STOP


def test_play_and_stop_play_defaults():
    assert hotkeys.get_play_hotkey() == hotkeys.DEFAULT_PLAY_TOGGLE
    assert hotkeys.get_stop_play_hotkey() == hotkeys._LEGACY_DEFAULT_STOP_PLAY
    assert not hotkeys.is_play_customized()
    assert not hotkeys.is_stop_play_customized()


def test_all_four_default_hotkeys_are_distinct():
    defaults = [hotkeys.DEFAULT_RECORD_TOGGLE, hotkeys._LEGACY_DEFAULT_STOP,
                hotkeys.DEFAULT_PLAY_TOGGLE, hotkeys._LEGACY_DEFAULT_STOP_PLAY]
    assert len(set(defaults)) == 4


def test_set_play_hotkey_persists_independently_of_others():
    hotkeys.set_start_hotkey("<ctrl>+<alt>+<f9>")
    hotkeys.set_play_hotkey("<ctrl>+<alt>+9")
    assert hotkeys.get_play_hotkey() == "<ctrl>+<alt>+9"
    assert hotkeys.get_stop_play_hotkey() == hotkeys._LEGACY_DEFAULT_STOP_PLAY
    assert hotkeys.is_play_customized()


def test_reset_stop_play_hotkey_restores_default():
    hotkeys.set_stop_play_hotkey("<ctrl>+<alt>+0")
    hotkeys.reset_stop_play_hotkey()
    assert hotkeys.get_stop_play_hotkey() == hotkeys._LEGACY_DEFAULT_STOP_PLAY
    assert not hotkeys.is_stop_play_customized()


def test_final_key_char_extracts_last_character():
    from memory_asst.hotkeys import final_key_char
    assert final_key_char("<ctrl>+<alt>+<shift>+.") == "."
    assert final_key_char("<ctrl>+<alt>+<shift>+,") == ","
    assert final_key_char("<ctrl>+<alt>+<shift>+1") == "1"
    assert final_key_char("<ctrl>+<alt>+<shift>+q") == "q"


# -- record_toggle/play_toggle/queue_toggle: the merged Start+Stop hotkeys ----
# Reported request: Record/Stop, Play/Stop, and Play Tasks/Stop Tasks each
# used to be two separate hotkeys; now each pair shares one toggle hotkey
# (see webui_app.py's own _hotkey_record_toggle/_hotkey_play_toggle/
# _hotkey_queue_toggle). These exercise the generic ACTIONS/get_hotkey()
# layer the webui's Customize Hotkeys screen actually uses -- a different,
# newer layer from the legacy per-action functions tested above.

def test_actions_list_has_exactly_one_entry_per_merged_pair():
    action_keys = [a.key for a in hotkeys.ACTIONS]
    # The six old separate actions are gone...
    assert "record" not in action_keys
    assert "stop_record" not in action_keys
    assert "play" not in action_keys
    assert "stop_play" not in action_keys
    assert "play_queue" not in action_keys
    assert "stop_queue" not in action_keys
    # ...replaced by exactly one toggle action each.
    assert action_keys.count("record_toggle") == 1
    assert action_keys.count("play_toggle") == 1
    assert action_keys.count("queue_toggle") == 1
    # Untouched actions are still all present, unchanged.
    for untouched in ("cancel_record", "pause_resume_play", "save_to_queue",
                       "pause_resume_queue", "save_queue", "skip_queue",
                       "prev_queue", "special_action_toggle", "special_action_cancel",
                       # Added alongside Screen IR (image-recognition
                       # steps) -- see hotkeys.py's own
                       # DEFAULT_SCREEN_IR_TOGGLE.
                       "screen_ir_toggle",
                       # Added alongside standalone Record-section
                       # Pause/Resume -- see DEFAULT_RECORD_PAUSE_RESUME.
                       "record_pause_resume",
                       # Added to let a Screen IR "Test now" run be
                       # cancelled via a GLOBAL hotkey (works even
                       # after the real mouse has moved elsewhere) --
                       # see DEFAULT_CANCEL_TEST_NOW.
                       "cancel_test_now"):
        assert untouched in action_keys
    assert len(action_keys) == 15


def test_get_hotkey_record_toggle_defaults_correctly():
    assert hotkeys.get_hotkey("record_toggle") == hotkeys.DEFAULT_RECORD_TOGGLE


def test_get_hotkey_falls_back_to_legacy_start_side_customization():
    """Someone who customized their Record hotkey before this merge
    shipped (saved under the old "start_hotkey" config key) must keep
    using that same key for the new combined toggle, not silently
    revert to the default the moment this merge ships."""
    hotkeys.set_hotkey("record_toggle", hotkeys.DEFAULT_RECORD_TOGGLE)  # sanity: starts at default
    hotkeys.reset_hotkey("record_toggle")
    # Simulate a pre-merge customization by writing directly to the
    # OLD config key, bypassing the new action entirely.
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f9")
    assert hotkeys.get_hotkey("record_toggle") == "<ctrl>+<alt>+f9"


def test_get_hotkey_ignores_legacy_stop_side_customization():
    """Only the legacy START-side key is consulted as a fallback --
    see get_hotkey's own docstring for why (no principled way to
    pick a winner if start and stop disagree, and start is the more
    likely one to have been deliberately customized)."""
    hotkeys.set_stop_hotkey("<ctrl>+<alt>+f10")  # legacy "stop" side only
    assert hotkeys.get_hotkey("record_toggle") == hotkeys.DEFAULT_RECORD_TOGGLE


def test_get_hotkey_new_toggle_key_wins_over_legacy_once_explicitly_set():
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f9")  # legacy customization
    hotkeys.set_hotkey("record_toggle", "<ctrl>+<alt>+f11")  # explicit new-style save
    assert hotkeys.get_hotkey("record_toggle") == "<ctrl>+<alt>+f11"


def test_is_default_considers_legacy_fallback():
    assert hotkeys.is_default("record_toggle") is True
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f9")  # legacy-side customization only
    assert hotkeys.is_default("record_toggle") is False


def test_reset_hotkey_clears_legacy_fallback_too():
    """The real bug this guards against: resetting a toggle whose key
    was never explicitly re-saved since the merge must return to the
    TRUE current default, not fall right back through to an old
    pre-merge customization still sitting in the legacy config key."""
    hotkeys.set_start_hotkey("<ctrl>+<alt>+f9")
    assert hotkeys.get_hotkey("record_toggle") == "<ctrl>+<alt>+f9"
    hotkeys.reset_hotkey("record_toggle")
    assert hotkeys.get_hotkey("record_toggle") == hotkeys.DEFAULT_RECORD_TOGGLE
    assert hotkeys.is_default("record_toggle") is True


def test_play_toggle_and_queue_toggle_have_the_same_legacy_fallback_behavior():
    hotkeys.set_play_hotkey("<ctrl>+<alt>+f9")
    assert hotkeys.get_hotkey("play_toggle") == "<ctrl>+<alt>+f9"

    hotkeys.set_hotkey("queue_toggle", hotkeys.DEFAULT_QUEUE_TOGGLE)
    hotkeys.reset_hotkey("queue_toggle")
    assert hotkeys.get_hotkey("queue_toggle") == hotkeys.DEFAULT_QUEUE_TOGGLE


def test_all_action_defaults_are_mutually_distinct():
    """Every currently-registered action's own default hotkey must be
    unique across the whole ACTIONS list -- a broader, more useful
    check than test_all_four_default_hotkeys_are_distinct's own
    narrower legacy-specific one above, and specifically what would
    have caught ocr_text_toggle's own default colliding with anything
    else, including a dormant legacy value someone's old saved config
    might still resurrect via get_hotkey's own legacy-fallback lookup
    (see DEFAULT_OCR_TEXT_TOGGLE's own comment for why "t" specifically
    was rejected for exactly this reason)."""
    defaults = [a.default for a in hotkeys.ACTIONS]
    assert len(set(defaults)) == len(defaults)
    # Also distinct from every RETIRED default -- a legacy value being
    # resurrected via get_hotkey's own fallback lookup (see
    # _LEGACY_START_STOP_CONFIG_KEYS) must never collide with a
    # CURRENT action's own default either.
    legacy_defaults = [hotkeys._LEGACY_DEFAULT_STOP, hotkeys._LEGACY_DEFAULT_STOP_PLAY,
                        hotkeys._LEGACY_DEFAULT_STOP_QUEUE]
    assert set(defaults).isdisjoint(set(legacy_defaults))


def test_ocr_text_toggle_retired_from_actions_but_config_key_still_recognized():
    """Option A (see this session's own design discussion): match type
    is chosen INSIDE the Screen IR wizard now, per step, not by which
    of two separate hotkeys started it -- ocr_text_toggle no longer
    exists as an action at all. get_hotkey keys off ACTIONS (see its
    own docstring's first check), so this action is genuinely gone
    from that generic layer -- but set_hotkey keys off
    _CONFIG_KEY_FOR_ACTION instead (a DIFFERENT check -- see that
    function's own docstring), which still recognizes this config key,
    same "never shown in the UI, but a saved value isn't silently
    discarded" pattern as _LEGACY_START_STOP_CONFIG_KEYS' own retired
    entries -- so someone who already customized this hotkey before
    this change shipped can still have that value written (just never
    read back through the generic, ACTIONS-gated layer the UI itself
    actually uses, which is what actually keeps it out of the
    Customize Hotkeys screen)."""
    assert "ocr_text_toggle" not in [a.key for a in hotkeys.ACTIONS]
    with pytest.raises(KeyError):
        hotkeys.get_hotkey("ocr_text_toggle")
    hotkeys.set_hotkey("ocr_text_toggle", "<ctrl>+<alt>+<f11>")  # does NOT raise -- see docstring
    with pytest.raises(KeyError):
        hotkeys.get_hotkey("ocr_text_toggle")  # still unreadable through THIS layer, even once set
    assert hotkeys._CONFIG_KEY_FOR_ACTION["ocr_text_toggle"] == "ocr_text_toggle_hotkey"


def test_cancel_test_now_hotkey_default_and_customization_round_trip():
    """cancel_test_now -- the GLOBAL hotkey that cancels an in-flight
    Screen IR "Test now" run (see overlay.py's
    _ScreenIRApi.get_cancel_test_now_hotkey_display, which formats
    exactly this get_hotkey()/format_hotkey_for_display() pairing for
    display inside the wizard and its pre-test countdown). Exercises
    the same generic ACTIONS/get_hotkey()/set_hotkey()/reset_hotkey()
    layer the webui's Customize Hotkeys screen itself uses -- no
    legacy fallback of its own (this action never existed before, so
    there's no old config key to fall back to)."""
    assert "cancel_test_now" in [a.key for a in hotkeys.ACTIONS]
    assert hotkeys.get_hotkey("cancel_test_now") == hotkeys.DEFAULT_CANCEL_TEST_NOW
    assert hotkeys.format_hotkey_for_display(hotkeys.get_hotkey("cancel_test_now")) == "Ctrl+Alt+Shift+S"

    hotkeys.set_hotkey("cancel_test_now", "<ctrl>+<alt>+<shift>+w")
    assert hotkeys.get_hotkey("cancel_test_now") == "<ctrl>+<alt>+<shift>+w"
    assert hotkeys.format_hotkey_for_display(hotkeys.get_hotkey("cancel_test_now")) == "Ctrl+Alt+Shift+W"
    assert hotkeys.is_default("cancel_test_now") is False

    hotkeys.reset_hotkey("cancel_test_now")
    assert hotkeys.get_hotkey("cancel_test_now") == hotkeys.DEFAULT_CANCEL_TEST_NOW
    assert hotkeys.is_default("cancel_test_now") is True
