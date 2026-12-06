from memory_asst.hotkeys import TapCountedHotkeyState


def _new_state():
    return TapCountedHotkeyState(skip_key=".", prev_key=",",
                                  skip_action="skip_queue", prev_action="prev_queue")


def _hold_modifiers(state):
    state.handle_press(modifier="ctrl")
    state.handle_press(modifier="alt")
    state.handle_press(modifier="shift")


def test_single_tap_fires_count_one_on_modifier_release():
    state = _new_state()
    _hold_modifiers(state)
    assert state.handle_press(char=".") is None  # doesn't fire yet -- still held
    result = state.handle_release(modifier="ctrl")
    assert result == ("skip_queue", 1)


def test_three_taps_fire_count_three():
    state = _new_state()
    _hold_modifiers(state)
    state.handle_press(char=".")
    state.handle_press(char=".")
    state.handle_press(char=".")
    result = state.handle_release(modifier="shift")
    assert result == ("skip_queue", 3)


def test_prev_key_fires_prev_action():
    state = _new_state()
    _hold_modifiers(state)
    state.handle_press(char=",")
    state.handle_press(char=",")
    result = state.handle_release(modifier="alt")
    assert result == ("prev_queue", 2)


def test_tap_without_all_modifiers_held_does_nothing():
    state = _new_state()
    state.handle_press(modifier="ctrl")
    state.handle_press(modifier="alt")
    # shift never held
    assert state.handle_press(char=".") is None
    assert state.handle_release(modifier="ctrl") is None
    assert state.handle_release(modifier="alt") is None


def test_no_taps_fires_nothing_even_after_modifiers_released():
    state = _new_state()
    _hold_modifiers(state)
    result = state.handle_release(modifier="ctrl")
    assert result is None


def test_unrelated_key_press_is_ignored():
    state = _new_state()
    _hold_modifiers(state)
    assert state.handle_press(char="x") is None
    result = state.handle_release(modifier="ctrl")
    assert result is None  # no taps of . or , were registered


def test_releasing_only_one_modifier_finalizes_and_further_releases_are_noop():
    state = _new_state()
    _hold_modifiers(state)
    state.handle_press(char=".")
    first = state.handle_release(modifier="ctrl")
    assert first == ("skip_queue", 1)
    # releasing the other two modifiers afterward shouldn't re-fire or
    # double-count -- the count was already reset to 0 by _finalize
    second = state.handle_release(modifier="alt")
    third = state.handle_release(modifier="shift")
    assert second is None
    assert third is None


def test_new_hold_session_after_release_starts_a_fresh_count():
    state = _new_state()
    _hold_modifiers(state)
    state.handle_press(char=".")
    state.handle_press(char=".")
    first = state.handle_release(modifier="ctrl")
    assert first == ("skip_queue", 2)

    # start a brand new hold session
    _hold_modifiers(state)
    state.handle_press(char=".")
    second = state.handle_release(modifier="shift")
    assert second == ("skip_queue", 1)  # not 3 -- fresh count, not accumulated


def test_switching_between_skip_and_prev_key_mid_session_restarts_count():
    state = _new_state()
    _hold_modifiers(state)
    state.handle_press(char=".")
    state.handle_press(char=".")
    # switched to the other key mid-session
    state.handle_press(char=",")
    result = state.handle_release(modifier="ctrl")
    # only the "," taps (1) count -- the earlier "." taps are discarded
    # rather than mixed into one ambiguous total
    assert result == ("prev_queue", 1)


def test_modifiers_can_be_held_in_any_order():
    state = _new_state()
    state.handle_press(modifier="shift")
    state.handle_press(modifier="ctrl")
    state.handle_press(modifier="alt")
    state.handle_press(char=".")
    result = state.handle_release(modifier="shift")
    assert result == ("skip_queue", 1)


def test_normal_typing_without_any_modifiers_never_fires():
    state = _new_state()
    for ch in "hello, world.":
        assert state.handle_press(char=ch) is None
    assert state.handle_release(modifier="ctrl") is None
