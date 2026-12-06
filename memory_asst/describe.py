"""
Converts a list of recorded events into a human-readable step narrative.

This runs automatically (Option C from the design discussion): silent
during recording, generated in one pass afterward, with each step's
`description` field left editable by the user before saving.

Confidence is tracked per step so the caller (Task.describe(), CLI, or a
future GUI review screen) can visually flag steps that need a human
look -- typically clicks with no element context (canvas apps, icons
with no accessible name).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Union
import re

from .events import ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent, ElementContext
from .events import SpecialActionEvent, WaitEvent, CaptureTextEvent, ImageRecognitionEvent, OcrTextEvent
from .events import IfEvent, ElseIfEvent, ElseEvent, EndIfEvent
from .events import LoopStartEvent, LoopEndEvent
from .special_actions import describe_special_action

AnyEvent = Union[ClickEvent, ScrollEvent, DragEvent, MoveEvent, KeyEvent, TypedTextEvent]

_MODIFIER_LABEL = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Cmd"}

# A key pynput couldn't map to a name (e.g. "<255>") -- often a
# vendor-specific / device code rather than a real keystroke; see
# recorder.py's note on touchpad drag gestures. Can't be replayed
# reliably, so it's always flagged low confidence.
_VENDOR_KEYCODE_RE = re.compile(r"^<(vk_)?\d+>$")

_KEY_NAME_MAP = {
    "enter": "Enter", "tab": "Tab", "esc": "Escape", "backspace": "Backspace",
    "delete": "Delete", "space": "Spacebar",
    "up": "Up arrow", "down": "Down arrow", "left": "Left arrow", "right": "Right arrow",
    "ctrl_l": "Ctrl", "ctrl_r": "Ctrl", "alt_l": "Alt", "alt_r": "Alt",
    "shift_l": "Shift", "shift_r": "Shift", "cmd_l": "Cmd", "cmd_r": "Cmd",
}


@dataclass
class Step:
    index: int
    text: str
    confidence: str  # "high" | "low"
    event: AnyEvent


def _app_phrase(ctx: ElementContext) -> str:
    if not ctx:
        return ""
    label = ctx.app_name or ctx.window_title
    return f" ({label})" if label else ""


def _element_phrase(ctx: ElementContext) -> str:
    if not ctx or ctx.is_empty():
        return ""
    if ctx.element_name and ctx.element_role:
        return f" the {ctx.element_role.lower()} \"{ctx.element_name}\""
    if ctx.element_name:
        return f" \"{ctx.element_name}\""
    if ctx.element_role:
        return f" the {ctx.element_role.lower()}"
    return ""


def _format_duration(seconds: float) -> str:
    """Formats a press-to-release (or drag start-to-end) gap for use
    in a step description -- e.g. "0.8s", "2.3s". Anything under a
    tenth of a second reads as "<0.1s" rather than "0.0s", since a
    literal zero reads as if nothing was actually measured at all."""
    if seconds < 0.1:
        return "<0.1s"
    return f"{seconds:.1f}s"


_CONDITION_OPERATOR_PHRASES = {
    "equals": "equals", "not_equals": "does not equal",
    "contains": "contains", "not_contains": "does not contain",
    "greater_than": "is greater than", "less_than": "is less than",
    "greater_or_equal": "is greater than or equal to", "less_or_equal": "is less than or equal to",
}


def _describe_condition(condition) -> str:
    """Plain-English phrasing of one Condition (see events.py's own
    Condition docstring for the full feature and every kind/operator's
    own exact semantics) -- shared by IfEvent/ElseIfEvent's own
    description below, since both hold exactly the same kind of
    condition and read the same way regardless of which one it's
    attached to."""
    if condition.kind == "last_search_found":
        return "the last Screen IR/OCR search found its target"
    if condition.kind == "last_search_not_found":
        return "the last Screen IR/OCR search did NOT find its target"
    # "variable_compare"
    left = f"{{{{{condition.left_variable or '(unnamed)'}}}}}"
    right = (f"{{{{{condition.right_value or '(unnamed)'}}}}}"
             if condition.right_type == "variable" else f'"{condition.right_value}"')
    op_phrase = _CONDITION_OPERATOR_PHRASES.get(condition.operator, condition.operator)
    return f"{left} {op_phrase} {right}"


def _outcome_choice_clause(choice: str, when: str) -> str:
    """A short, appended clause describing a NON-default on_found/
    on_not_found choice (see events.py's OUTCOME_CHOICES) -- "" for
    "continue", the default, since the surrounding sentence (primary/
    fallback action counts) already fully describes what that one
    does; nothing extra worth saying. Shared identically by
    ImageRecognitionEvent and OcrTextEvent's own describe_event
    branches below, since both resolve to the exact same choice enum."""
    if choice == "click_static":
        return f" If {when}, clicks the static/fallback location instead of the usual behavior."
    elif choice == "skip":
        return f" If {when}, does nothing and moves on."
    elif choice == "stop_fail":
        return f" If {when}, stops the whole task here (marked failed)."
    elif choice == "stop_success":
        return f" If {when}, stops the whole task here (marked done)."
    return ""


def _scroll_clause(evt) -> str:
    """A short, appended clause describing the "scroll x/y until
    found" feature (see events.py's own ImageRecognitionEvent.
    scroll_point docstring) -- "" if this step doesn't use it at all
    (evt.scroll_point is None, the huge majority of steps), the same
    "nothing extra worth saying when it's not actually configured"
    reasoning as _outcome_choice_clause just above. Shared identically
    by ImageRecognitionEvent and OcrTextEvent's own describe_event
    branches, since both carry the exact same two fields."""
    if evt.scroll_point is None or not evt.scroll_directions:
        return ""
    x, y = evt.scroll_point
    directions_summary = ", then ".join(
        f"{sd.direction} (up to {sd.duration_s:g}s)" for sd in evt.scroll_directions
    )
    return (
        f" If not immediately visible, scrolls at ({x}, {y}) instead of the ordinary "
        f"timeout-based search: {directions_summary}."
    )


def describe_event(evt: AnyEvent, duration: float = None) -> Step:
    if isinstance(evt, ClickEvent):
        ctx = evt.context
        elem = _element_phrase(ctx)
        app = _app_phrase(ctx)
        # "left"/"right"/"middle" -- see ClickEvent.button's own
        # comment in events.py -- named explicitly in every click
        # description now (press AND release) rather than only ever
        # saying "Clicked", so a right-click (context menu, etc.)
        # reads unambiguously differently from an ordinary left-click
        # at a glance, without having to open the raw event data.
        button_label = {"left": "left", "right": "right", "middle": "middle"}.get(
            evt.button, evt.button)
        if evt.pressed:
            verb = f"{button_label.capitalize()}-clicked"
            if elem:
                text = f"{verb}{elem}{app}."
                confidence = "high"
            else:
                text = f"{verb} at position ({evt.x}, {evt.y}){app}."
                confidence = "low"
            if evt.repeat_count > 0:
                # See events.py's own ClickEvent.repeat_count docstring
                # -- N ADDITIONAL clicks beyond this normal one, so the
                # TOTAL is repeat_count + 1, worded that way here too
                # rather than leaving a person to do that arithmetic
                # themselves from a bare "repeat_count" number.
                total = evt.repeat_count + 1
                text += f" Repeated {total} times in total."
        else:
            # Previously skipped entirely ("press already describes
            # the click") -- now shown as its own step, same as every
            # other press/release pair (keys, hotkeys), so the exact
            # moment a button comes back up is visible too, not just
            # inferred from the next step starting. Now also carries
            # how long the button was actually held (see
            # generate_steps's own pending-press tracking, which is
            # what computes `duration` and passes it in here) -- a
            # release with no matching press in this same recording
            # (button already down when recording started) simply
            # gets no duration mentioned, same as before.
            held = f" (held for {_format_duration(duration)})" if duration is not None else ""
            if elem:
                text = f"Released the {button_label} mouse button{elem}{app}{held}."
                confidence = "high"
            else:
                text = (f"Released the {button_label} mouse button at "
                        f"position ({evt.x}, {evt.y}){app}{held}.")
                confidence = "low"
        return Step(index=0, text=text, confidence=confidence, event=evt)

    if isinstance(evt, DragEvent):
        app = _app_phrase(evt.end_context or evt.start_context)
        start_elem = _element_phrase(evt.start_context)
        end_elem = _element_phrase(evt.end_context)
        shape_note = " (curved path)" if len(evt.path) > 2 else ""
        # A drag is entirely self-contained (start time + full path,
        # unlike a click/key's press and release being two separate
        # events elsewhere in the recording) -- see this event's own
        # comment on why it's the button's release timestamp we want:
        # evt.path[-1][0] is the last recorded sample, i.e. the moment
        # the drag actually ended, not evt.t (the start).
        held_seconds = evt.path[-1][0] - evt.t if evt.path else 0.0
        held = f" (held for {_format_duration(held_seconds)})"
        if start_elem or end_elem:
            frm = start_elem or f" ({evt.start_x}, {evt.start_y})"
            to = end_elem or f" ({evt.end_x}, {evt.end_y})"
            text = f"Dragged from{frm} to{to}{shape_note}{app}{held}."
            confidence = "high"
        else:
            text = (f"Dragged from ({evt.start_x}, {evt.start_y}) to "
                    f"({evt.end_x}, {evt.end_y}){shape_note}{app}{held}.")
            confidence = "low"
        return Step(index=0, text=text, confidence=confidence, event=evt)

    if isinstance(evt, MoveEvent):
        app = _app_phrase(evt.context)
        start_x, start_y = evt.path[0][1], evt.path[0][2]
        end_x, end_y = evt.path[-1][1], evt.path[-1][2]
        text = (f"Moved mouse to ({int(end_x)}, {int(end_y)}) "
                f"(from ({int(start_x)}, {int(start_y)})){app}.")
        return Step(index=0, text=text, confidence="low", event=evt)

    if isinstance(evt, ScrollEvent):
        elem = _element_phrase(evt.context)
        app = _app_phrase(evt.context)
        # Describe direction/magnitude from dx/dy directly -- vertical
        # (dy) takes priority in the phrasing when both are non-zero
        # (a diagonal/mostly-vertical scroll, e.g. a tilted wheel
        # nudge), since that's the far more common real-world case;
        # a purely horizontal tick (dy == 0) is described as such.
        if evt.dy != 0:
            direction = "up" if evt.dy > 0 else "down"
            magnitude = abs(evt.dy)
        elif evt.dx != 0:
            direction = "right" if evt.dx > 0 else "left"
            magnitude = abs(evt.dx)
        else:
            direction = "in place"
            magnitude = 0.0
        amount = f" ({magnitude:.1f})" if magnitude and magnitude != 1 else ""
        if elem:
            text = f"Scrolled {direction}{amount} at{elem}{app}."
            confidence = "high"
        else:
            text = (f"Scrolled {direction}{amount} "
                     f"at position ({evt.x}, {evt.y}){app}.")
            confidence = "low"
        return Step(index=0, text=text, confidence=confidence, event=evt)

    if isinstance(evt, TypedTextEvent):
        preview = evt.text if len(evt.text) <= 40 else evt.text[:37] + "..."
        text = f"Typed \"{preview}\"."
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, KeyEvent):
        # "Pressed"/"Released" for every key now, not just presses --
        # previously a release was always silently skipped ("press
        # already describes the keystroke"), which meant a key held
        # down for a while (or a modifier released well after the
        # letter it combined with) had no visible moment of its own
        # in the step list. Combo/hotkey presses AND releases both use
        # the same "Ctrl+Shift+S" formatting either way (see
        # evt.modifiers), so a full press-then-release pair for a
        # hotkey reads as two clearly-labeled, symmetric steps. A
        # release also now carries how long the key was actually held
        # (see generate_steps's own pending-press tracking, which is
        # what computes `duration` and passes it in here) -- a release
        # with no matching press in this same recording (key already
        # down when recording started) simply gets no duration
        # mentioned, same as before.
        action = "Pressed" if evt.pressed else "Released"
        if _VENDOR_KEYCODE_RE.match(evt.key):
            text = (f"{action} an unrecognized device key ({evt.key}) -- "
                    f"likely touchpad/vendor noise, not a real keystroke; "
                    f"can't be replayed.")
            return Step(index=0, text=text, confidence="low", event=evt)
        label = _KEY_NAME_MAP.get(evt.key, evt.key.capitalize())
        held = (f" (held for {_format_duration(duration)})"
                if duration is not None and not evt.pressed else "")
        if evt.modifiers:
            mod_labels = [_MODIFIER_LABEL.get(m, m.capitalize()) for m in evt.modifiers]
            text = f"{action} {'+'.join(mod_labels)}+{label}{held}."
        else:
            text = f"{action} {label}{held}."
        if evt.pressed and evt.repeat_count > 0:
            # Same "total, not the raw ADDITIONAL count" wording as
            # ClickEvent's own identical treatment -- see events.py's
            # own KeyEvent.repeat_count docstring.
            total = evt.repeat_count + 1
            text += f" Repeated {total} times in total."
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, SpecialActionEvent):
        text = describe_special_action(evt.action_id, evt.value, evt.params)
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, WaitEvent):
        # Deliberately doesn't say "Screen IR"/"OCR" here (unlike
        # webui_app.py's own step-pairing/description-suffix logic,
        # which DOES tag it that way in the Edit Task step list --
        # see that module's own comment for why) -- describe.py's own
        # job is describing what actually HAPPENS on playback (a
        # plain, unconditional sleep, full stop), not which feature
        # happened to be the reason a person configured one. A
        # WaitEvent behaves identically regardless of where it came
        # from.
        #
        # format_duration_seconds_or_ms (not this module's own
        # _format_duration above) -- shares the exact same ms-below-a-
        # second/seconds-above formatting gui_helpers.py's own
        # "Wait/delay of ..." natural-gap line already uses, so an
        # explicit WaitEvent and an incidental recorded gap read
        # identically for the same real duration (previously used
        # _format_duration here instead, which is SECONDS-only and
        # would have rounded a sub-second WaitEvent's own duration_ms
        # down to "<0.1s" -- a real precision loss this app's own
        # WaitEvent, built specifically to be ms-precise, shouldn't
        # ever actually have in its own description).
        from .gui_helpers import format_duration_seconds_or_ms
        seconds = evt.duration_ms / 1000.0
        text = f"Waited {format_duration_seconds_or_ms(seconds)}."
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, CaptureTextEvent):
        name = evt.variable_name or "(unnamed)"
        text = f"Read the text visible in a screen region and stored it as {{{{{name}}}}}."
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, IfEvent):
        text = f"IF {_describe_condition(evt.condition)}:"
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, ElseIfEvent):
        text = f"ELSE IF {_describe_condition(evt.condition)}:"
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, ElseEvent):
        return Step(index=0, text="ELSE:", confidence="high", event=evt)

    if isinstance(evt, EndIfEvent):
        return Step(index=0, text="END IF", confidence="high", event=evt)

    if isinstance(evt, LoopStartEvent):
        if evt.kind == "count":
            n = evt.count
            text = f"REPEAT {n} time{'s' if n != 1 else ''}:"
        elif evt.kind == "for_each":
            text = (f"REPEAT for each item in {{{{{evt.for_each_list_variable_name}}}}} "
                     f"(as {{{{{evt.item_variable_name}}}}}):")
        else:
            text = f"REPEAT WHILE {_describe_condition(evt.condition)}:"
        if evt.index_variable_name:
            text += f" [pass number in {{{{{evt.index_variable_name}}}}}]"
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, LoopEndEvent):
        return Step(index=0, text="END REPEAT", confidence="high", event=evt)

    if isinstance(evt, ImageRecognitionEvent):
        # "high" confidence always -- unlike a click's own low-
        # confidence-when-no-element-context flag (which warns that
        # RAW COORDINATE replay might drift), this step type doesn't
        # have an equivalent concern to flag here: it already carries
        # its own recorded fallback coordinates for exactly the
        # "couldn't confirm the target" case, handled live at
        # playback time (see player.py's own _run_image_recognition_
        # event), not something Edit Task's review pass needs to
        # pre-flag for a human to check.
        import os
        template_name = os.path.basename(evt.template) if evt.template else "(no template)"
        primary_n = len(evt.primary_actions)
        fallback_n = len(evt.fallback_actions)
        # scroll_point being set REPLACES the ordinary timeout-based
        # search entirely (see events.py's own scroll_point docstring)
        # -- mentioning timeout_ms here in that case would describe a
        # timing mechanism that isn't actually the one governing this
        # step anymore, so it's dropped from the sentence in favor of
        # _scroll_clause's own description below instead.
        if evt.scroll_point is not None:
            text = (
                f"Image recognition step (template: {template_name}) -- looks for that "
                f"element on screen and performs {primary_n} action(s) on it; falls back to "
                f"{fallback_n} action(s) at fixed coordinates if it can't be found "
                f"(confidence \u2265 {evt.confidence:g})."
            )
        else:
            text = (
                f"Image recognition step (template: {template_name}) -- looks for that "
                f"element on screen and performs {primary_n} action(s) on it; falls back to "
                f"{fallback_n} action(s) at fixed coordinates if it can't be found within "
                f"{evt.timeout_ms}ms (confidence \u2265 {evt.confidence:g})."
            )
        text += _scroll_clause(evt)
        text += _outcome_choice_clause(evt.on_found, "found")
        text += _outcome_choice_clause(evt.on_not_found, "not found")
        return Step(index=0, text=text, confidence="high", event=evt)

    if isinstance(evt, OcrTextEvent):
        # Same "high confidence always" reasoning as ImageRecognitionEvent
        # just above -- applies identically here.
        target_display = evt.target_text if evt.target_text else "(no text)"
        scrolling = evt.scroll_point is not None
        if evt.is_wait_only:
            # See that property's own docstring: no actions on either
            # list is the deliberate "just wait for this text" use of
            # this step type, not a step missing something -- worded
            # accordingly rather than talking about actions that don't
            # exist. The "continues either way" phrasing is only
            # accurate when both outcome choices are still "continue"
            # (the default) AND scrolling isn't active (see
            # scroll_point's own docstring for why timeout_ms stops
            # being the real timing mechanism once it is) -- if either
            # choice was changed to something that stops/skips
            # instead, saying "continues either way" unconditionally
            # would flatly contradict the clause _outcome_choice_clause
            # is about to append right after, so that phrase is
            # dropped whenever either choice is non-default OR
            # scrolling is active, rather than risk that contradiction.
            if evt.on_found == "continue" and evt.on_not_found == "continue" and not scrolling:
                text = (
                    f"OCR Text step -- waits for \"{target_display}\" to appear on screen "
                    f"(up to {evt.timeout_ms}ms, fuzzy-matched at confidence \u2265 {evt.confidence:g}), "
                    f"then continues either way, without clicking anything."
                )
            elif scrolling:
                text = (
                    f"OCR Text step -- waits for \"{target_display}\" to appear on screen "
                    f"(fuzzy-matched at confidence \u2265 {evt.confidence:g})."
                )
            else:
                text = (
                    f"OCR Text step -- waits for \"{target_display}\" to appear on screen "
                    f"(up to {evt.timeout_ms}ms, fuzzy-matched at confidence \u2265 {evt.confidence:g})."
                )
        else:
            primary_n = len(evt.primary_actions)
            fallback_n = len(evt.fallback_actions)
            # Same "timeout_ms isn't the real timing mechanism once
            # scrolling is active" reasoning as ImageRecognitionEvent's
            # own branch above.
            if scrolling:
                text = (
                    f"OCR Text step -- looks for \"{target_display}\" on screen and performs "
                    f"{primary_n} action(s) on it; falls back to {fallback_n} action(s) at fixed "
                    f"coordinates if it can't be found (confidence \u2265 {evt.confidence:g})."
                )
            else:
                text = (
                    f"OCR Text step -- looks for \"{target_display}\" on screen and performs "
                    f"{primary_n} action(s) on it; falls back to {fallback_n} action(s) at fixed "
                    f"coordinates if it can't be found within {evt.timeout_ms}ms "
                    f"(confidence \u2265 {evt.confidence:g})."
                )
        text += _scroll_clause(evt)
        text += _outcome_choice_clause(evt.on_found, "found")
        text += _outcome_choice_clause(evt.on_not_found, "not found")
        return Step(index=0, text=text, confidence="high", event=evt)

    return None


def generate_steps(events: List[AnyEvent]) -> List[Step]:
    """Generate a human-readable, ordered step list for a full recording.
    Also writes each step's text back into evt.description so it travels
    with the saved recording file.

    Tracks the most recent unmatched press per key/button (mirroring
    recorder.py's own _pending_press pattern) purely to compute how
    long it was held by the time its matching release is reached --
    see describe_event's own `duration` parameter. A release with no
    matching press anywhere earlier in this same event list (the
    key/button was already down when recording started) simply gets
    no duration mentioned, exactly like before this feature existed."""
    steps: List[Step] = []
    pending_key_press: dict = {}      # evt.key -> press timestamp
    pending_click_press: dict = {}    # evt.button -> press timestamp
    for i, evt in enumerate(events):
        duration = None
        if isinstance(evt, KeyEvent):
            if evt.pressed:
                pending_key_press[evt.key] = evt.t
            else:
                press_t = pending_key_press.pop(evt.key, None)
                if press_t is not None:
                    duration = evt.t - press_t
        elif isinstance(evt, ClickEvent):
            if evt.pressed:
                pending_click_press[evt.button] = evt.t
            else:
                press_t = pending_click_press.pop(evt.button, None)
                if press_t is not None:
                    duration = evt.t - press_t

        step = describe_event(evt, duration=duration)
        if step is None:
            continue
        if (isinstance(evt, SpecialActionEvent)
                and evt.action_id == "screen_recording_start"
                and i + 1 < len(events)):
            # Mirrors webui_app.py's own _recording_info_dict inference
            # (used for Edit Task's recording-details panel): a Start
            # immediately followed by its matching Stop, with nothing
            # else inserted between them, is exactly what
            # insert_screen_recording_with_duration's atomic start+stop
            # insert produces -- i.e. "fixed duration" mode rather than
            # "runs until a later Stop step is reached" (action-bounded).
            # Surfaced here too so the Describe section's plain-English
            # summary doesn't read as generic/stale next to Edit Task's
            # own richer, mode-aware display of the same pair.
            next_evt = events[i + 1]
            if (isinstance(next_evt, SpecialActionEvent)
                    and next_evt.action_id == "screen_recording_stop"):
                from .gui_helpers import format_duration_seconds_or_ms
                fixed_seconds = next_evt.t - evt.t
                step.text += (
                    f" Fixed duration: stops automatically after "
                    f"{format_duration_seconds_or_ms(fixed_seconds)}."
                )
        step.index = len(steps) + 1
        steps.append(step)
        evt.description = step.text
    return steps


def render_markdown(steps: List[Step], title: str = "Task steps") -> str:
    lines = [f"# {title}", ""]
    for s in steps:
        flag = "  _(low confidence — please review)_" if s.confidence == "low" else ""
        lines.append(f"{s.index}. {s.text}{flag}")
    return "\n".join(lines)
