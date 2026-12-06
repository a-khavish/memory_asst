"""
Event schema for memory_asst.

Every recorded action is one of the Event subclasses below. Events are
plain, JSON-serializable dataclasses so a recording can be saved, loaded,
diffed, and replayed without depending on any live OS handle.

Design notes:
- Raw coordinates are always stored (cheap fallback that always works).
- `context` is optional semantic info pulled from the OS accessibility
  layer at the moment of the action (window title, element name/role).
  It may be None or partially filled when the accessibility layer can't
  identify the target (e.g. canvas-based apps, custom-drawn UI).
- Timestamps are seconds since the recording started (float), not epoch
  time, so a saved recording is portable and its absolute start time is
  irrelevant to replay.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional, Literal, List, Dict, Any
import time


@dataclass
class WindowState:
    """The target window's own position/size/state at the moment an
    action was recorded -- captured alongside ElementContext (see
    that class's own window_state field), not as a replacement for
    element-level targeting but as a complement to it: getting a
    window back to the shape/place it was recorded in makes BOTH raw-
    coordinate replay and semantic element re-location more reliable,
    since many apps (especially anything web-based/responsive) render
    a genuinely different layout at a different window size, not just
    a scaled one.

    Deliberately does NOT store a monitor index -- monitor numbering
    reshuffles depending on cable/driver/reconnection order, so
    "monitor 2" recorded today might not mean the same physical screen
    tomorrow. monitor_signature instead identifies a monitor by its
    own geometry (width, height, and position relative to the primary
    monitor's top-left corner), which is stable across reboots and
    reconnects -- see the replay side's own monitor-matching logic for
    how this gets compared, not just stored.
    """
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    # "normal" | "minimized" | "maximized" -- deliberately a plain
    # string, not an enum, so an old recording never fails to load
    # just because a future version adds a state this one didn't know
    # about (e.g. a fullscreen/exclusive state) -- an unrecognized
    # value is just treated as "normal" by anything that reads it.
    window_state: str = "normal"
    # (width, height, offset_x, offset_y) of the monitor this window
    # was on, offset relative to the primary monitor's own top-left
    # corner -- see this class's own docstring for why this replaces
    # a plain monitor index.
    monitor_signature: Optional[List[int]] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> Optional["WindowState"]:
        if not d:
            return None
        return cls(**d)


@dataclass
class ElementContext:
    """Semantic info about the UI element under a click, when available."""
    app_name: Optional[str] = None
    window_title: Optional[str] = None
    element_name: Optional[str] = None      # e.g. "Save", "Address bar"
    element_role: Optional[str] = None      # e.g. "button", "text field"
    automation_id: Optional[str] = None     # stable id, when the OS exposes one
    bounding_box: Optional[List[float]] = None  # [left, top, right, bottom]
    # The target window's own position/size/state at record time -- see
    # WindowState's own docstring for the full "why" (window-state
    # restoration before replay, plus a stable basis for detecting
    # drift when restoration can't fully succeed).
    window_state: Optional[WindowState] = None

    def is_empty(self) -> bool:
        return not any([self.app_name, self.window_title,
                        self.element_name, self.element_role])

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> Optional["ElementContext"]:
        if not d:
            return None
        d = dict(d)  # don't mutate the caller's own dict
        raw_window_state = d.get("window_state")
        if raw_window_state is not None and not isinstance(raw_window_state, WindowState):
            d["window_state"] = WindowState.from_dict(raw_window_state)
        return cls(**d)


@dataclass
class ClickEvent:
    type: Literal["click"] = "click"
    t: float = 0.0
    x: int = 0
    y: int = 0
    button: str = "left"           # "left" | "right" | "middle"
    pressed: bool = True           # True = down, False = up
    context: Optional[ElementContext] = None
    description: Optional[str] = None   # filled by describe.py, editable by user
    # Only meaningful on the PRESS half of a click (pressed=True) --
    # see player.py's own dispatch for the full feature: repeats the
    # WHOLE press-then-release pair this many ADDITIONAL times (0, the
    # default, means "just the one normal click" -- exactly today's
    # existing behavior for every task recorded before this field
    # existed). Ignored entirely on the release half; a click is
    # recorded as two separate events (see this class' own docstring
    # context above), and repeating only ONE half in isolation
    # (holding a button down N times without ever releasing it, or
    # releasing an already-released button N times) wouldn't reproduce
    # a real "click N more times" the way repeating the genuine
    # press-then-release PAIR does. A small pause is inserted between
    # each repeat (see player.py's own _CLICK_REPEAT_PAUSE_S) --
    # confirmed as a real, not just theoretical, concern: back-to-back
    # clicks with zero gap between them risk the OS itself coalescing
    # them into a double-click rather than the app on the receiving
    # end ever seeing N separate single clicks.
    repeat_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d


@dataclass
class ScrollEvent:
    """A single discrete mouse-wheel/trackpad scroll tick, captured
    directly from pynput.mouse.Listener's on_scroll callback in the
    same listener (and appended to the same chronological event list)
    as clicks, moves, drags, and keys -- not a separate recording pass
    or a parallel data structure. This is a deliberate return to plain
    wheel capture: earlier versions of this project captured a
    middle-click-drag autoscroll gesture and a keyboard-arrow-tap
    scheme instead, after finding raw wheel input reported
    inconsistently across devices/drivers/platforms; this class re-
    introduces direct pynput.mouse.Listener(on_scroll=...) capture
    (recorder.py) and pynput.mouse.Controller().scroll(dx, dy) replay
    (player.py), one call per recorded tick, at that tick's original
    position in the event stream and original relative timing.

    dx/dy are the raw per-tick deltas pynput reports (positive dy =
    scroll up, negative dy = scroll down; dx is horizontal scroll,
    e.g. shift+wheel or a trackpad's horizontal swipe on platforms
    that report it -- 0 on plain vertical-only wheels). Stored and
    replayed exactly as captured; no rounding or unit conversion.

    The *visual* result of replaying a tick still depends on both
    machines' OS-level "lines per scroll wheel notch" (or equivalent)
    setting -- pynput reports whatever the OS hands it, so a tick
    recorded at one scroll-speed setting and replayed at a different
    one will move a different visual distance. See the Record
    section's own info banner (webui/index.html) for the user-facing
    explanation of this, and of why a physical wheel mouse gives more
    consistent results than a trackpad or a free-spinning wheel.

    x/y are the pointer position the tick happened at, used the same
    way ClickEvent's own position is: for semantic re-location via
    context if available, raw coordinates otherwise."""
    type: Literal["scroll"] = "scroll"
    t: float = 0.0
    x: int = 0
    y: int = 0
    dx: float = 0.0
    dy: float = 0.0
    context: Optional[ElementContext] = None
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DragEvent:
    """A press-move-release sequence where the pointer moved while a
    mouse button was held down, e.g. dragging a file or a slider."""
    type: Literal["drag"] = "drag"
    t: float = 0.0
    start_x: int = 0
    start_y: int = 0
    end_x: int = 0
    end_y: int = 0
    button: str = "left"           # "left" | "right" | "middle"
    # Intermediate pointer samples recorded between press and release,
    # each as [t, x, y] (t = seconds since recording start, same clock as
    # every other event). Captures the actual shape of the motion -- a
    # circular drag replays as a circle, not a straight line -- rather
    # than just the two endpoints. Empty/absent for older recordings or
    # backends that can't sample intermediate movement; replay falls back
    # to a straight-line interpolation between start and end in that case.
    path: List[List[float]] = field(default_factory=list)
    start_context: Optional[ElementContext] = None
    end_context: Optional[ElementContext] = None
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MoveEvent:
    """A run of pointer movement with no button held -- the user just
    moving the mouse around. Recorded the same way as a drag's path
    (throttled [t, x, y] samples), but with no button semantics at all.
    A new run starts whenever movement resumes after a click, scroll, or
    key event interrupted it (see recorder.py's _flush_pending_move)."""
    type: Literal["move"] = "move"
    t: float = 0.0
    path: List[List[float]] = field(default_factory=list)
    context: Optional[ElementContext] = None
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class KeyEvent:
    """A single raw key press/release. Used for non-printable keys
    (Enter, Tab, arrows, modifiers) and reconstructed into TypedTextEvent
    for printable runs."""
    type: Literal["key"] = "key"
    t: float = 0.0
    key: str = ""            # e.g. "enter", "tab", "ctrl", "a"
    pressed: bool = True
    modifiers: List[str] = field(default_factory=list)  # held modifiers, e.g. ["ctrl"] for Ctrl+S
    context: Optional[ElementContext] = None
    description: Optional[str] = None
    # Only meaningful on the PRESS half of a key (pressed=True) -- see
    # ClickEvent.repeat_count's own docstring for the identical feature
    # and full reasoning (repeats the whole press-then-release pair
    # this many ADDITIONAL times; 0, the default, is today's ordinary
    # single-keypress behavior for every task recorded before this
    # field existed). Ignored on the release half, and ignored (no
    # repeating attempted at all) when the very next event isn't
    # genuinely this same key's own matching release -- same "never
    # guess at a pair that isn't really there" rule as ClickEvent's
    # own identical field.
    repeat_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TypedTextEvent:
    """A collapsed run of printable keystrokes, e.g. typing 'Q3 Revenue'.
    Built by collapsing consecutive KeyEvents in recorder.py so replay
    and description generation don't have to deal with per-character
    noise."""
    type: Literal["typed_text"] = "typed_text"
    t: float = 0.0
    text: str = ""
    # Absolute timestamp (same clock as every other event's `t`) of each
    # character in `text`, same length/order as `text`. This is what lets
    # playback reproduce the exact original typing rhythm -- pauses
    # mid-word, slow vs. fast bursts -- instead of typing the whole
    # string instantly. Empty for older recordings; playback falls back
    # to typing the string as one block in that case.
    char_times: List[float] = field(default_factory=list)
    context: Optional[ElementContext] = None
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SpecialActionEvent:
    """A system-level action (set the volume, take a screenshot, ...)
    inserted deliberately while editing a task -- never produced by live
    Recording (see special_actions.py's module docstring for why; in
    short, these aren't things a person "does" at a coordinate the way a
    click or keypress is, they're OS commands). The old Power & Session
    category (Lock Screen, Sleep, Restart, Power Off) was removed
    entirely -- see that module's own CATALOG comment -- so an
    action_id from that category can still appear in an OLDER task
    file's saved events, but nothing currently in CATALOG belongs to
    it; run_special_action degrades that gracefully to a reported
    failure rather than crashing (see that function's own docstring).

    action_id is a stable catalog key (e.g. "screenshot", "volume_set"),
    deliberately NOT the same as whatever number a task's editor UI
    happens to list it under -- the catalog's order/numbering is free to
    change as more actions get added without silently repointing an
    already-saved recording at the wrong action."""
    type: Literal["special_action"] = "special_action"
    t: float = 0.0
    action_id: str = ""
    value: Optional[int] = None  # e.g. 0-100 for volume_set/brightness_set; unused otherwise
    # Richer, action-specific configuration that doesn't fit a single
    # int -- screen_recording_start's framerate/quality/audio settings
    # (mirrors the Record screen's own options), screenshot's region
    # mode/coordinates. Kept as a separate field from `value` (rather
    # than folding everything into one dict) so already-saved
    # volume_set/brightness_set actions from before this field existed
    # keep working unchanged -- this is purely additive.
    params: Optional[Dict[str, Any]] = None
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WaitEvent:
    """A plain, explicit pause of an exact duration, in MILLISECONDS --
    nothing else happens on this step, it's purely "sleep, then move
    on to whatever's next".

    NOT the same thing as special_actions.py's own "wait_delay"
    special action, despite the overlapping idea -- that one is a
    general-purpose, freely insertable-anywhere, WHOLE-SECONDS-ONLY
    pause (see its own _wait_delay docstring) meant for a person
    hand-editing a task to add an intentional pause between two
    otherwise-unrelated steps. This class exists specifically for
    ImageRecognitionEvent/OcrTextEvent's own delay_before_ms/
    delay_after_ms feature (see those classes' own docstrings) being
    represented as real, visible, separate steps in the task file
    instead of invisible numbers tucked inside the Screen IR/OCR
    step's own data -- millisecond precision matters here specifically
    (a "wait for a page to finish loading" pause is very often
    genuinely sub-second), which whole-seconds-only wait_delay can't
    represent without silently rounding it away.

    ALWAYS produced and consumed in a fixed pair with the
    ImageRecognitionEvent/OcrTextEvent step it belongs to -- one
    immediately before (from delay_before_ms) and/or one immediately
    after (from delay_after_ms), never on its own, never shared
    between two different Screen IR/OCR steps, and never separately
    move-able or delete-able from its own owning step in Edit Task
    (see webui_app.py's own screen-ir step-pairing logic) -- editing a
    full Screen IR/OCR step's own region/actions/etc. isn't supported
    at all (see that same module's own comment on why), so the ONE
    thing about it that IS meant to be independently adjustable is
    this duration, on its own dedicated, clearly-labeled step, rather
    than a hidden field nobody editing the task would otherwise ever
    see.

    Only ever appears immediately touching its own owning Screen IR/
    OCR step -- there is deliberately no stored back-reference to
    which step "owns" a given WaitEvent (no id, no index) -- adjacency
    in task.events IS the relationship, kept that way on purpose so
    the task file format doesn't need a new kind of cross-reference
    just for this; see webui_app.py's own screen-ir step-pairing logic
    for how adjacency is discovered and preserved on move/delete.

    duration_ms == 0 is a valid, real state (matches
    delay_before_ms/delay_after_ms's own 0-is-the-default convention)
    -- an owning step is free to have a before-wait, an after-wait,
    both, or neither; a 0-duration WaitEvent is simply never generated
    in the first place (see webui_app.py's own save-time logic), so
    this being 0 in a saved task file would only ever happen from
    manual file editing, not anything this app itself produces."""
    type: Literal["wait"] = "wait"
    t: float = 0.0
    duration_ms: int = 0
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CaptureTextEvent:
    """Reads whatever text is currently visible within a screen
    region and stores it into a named variable, for later use
    elsewhere in the SAME task -- typed into a field via
    TypedTextEvent's own {{variable_name}} placeholder syntax (see
    that class' own docstring in this same module), or, once
    conditional/branching logic exists, as something to branch on.

    Deliberately does NOT wait/match/retry the way OcrTextEvent does
    -- this is "read what's there right now", not "wait until a
    specific known string appears". If the region is genuinely blank
    or unreadable at that instant, the captured value is simply an
    empty string, not a retried/failed step -- see player.py's own
    _capture_region_text for the actual read, and _substitute_variables
    for what happens when a placeholder references a name that was
    never actually captured (same "empty string, not a crash" answer).

    region is ABSOLUTE virtual-desktop coordinates ([x1, y1, x2, y2]),
    same convention as ImageRecognitionEvent/OcrTextEvent's own
    region -- this doesn't (yet) get either of those two's own
    fallback/relative-matching sophistication, since there's no
    "found or not" concept here to hedge with a fallback location. A
    future version could add width/height-relative scaling if raw
    coordinates prove too screen-size-fragile in practice for this
    step type specifically (see Task's own recorded_desktop_size for
    the SAME general concern already flagged for raw-coordinate steps
    elsewhere in this app).

    variable_name is a plain identifier (letters, digits, underscore)
    -- how later steps refer to this captured value. Uniqueness/format
    validation happens at insertion time (webui_app.py), not here; a
    hand-edited task file with a malformed or duplicate name still
    loads and plays, it just means whichever CaptureTextEvent using
    that name ran LAST wins for every {{name}} reference to it."""
    type: Literal["capture_text"] = "capture_text"
    t: float = 0.0
    region: List[int] = field(default_factory=list)
    variable_name: str = ""
    recorded_desktop_size: List[int] = field(default_factory=list)
    # Same upscaling/--psm accuracy improvement as ImageRecognitionEvent/
    # OcrTextEvent's own identically-named field -- see OcrTextEvent's
    # own docstring for the full "why", unchanged here.
    optimize_for_ui_text: bool = True
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


_CONDITION_OPERATORS = (
    "equals", "not_equals", "contains", "not_contains",
    "greater_than", "less_than", "greater_or_equal", "less_or_equal",
)


@dataclass
class Condition:
    """One branch's own test -- what an IfEvent/ElseIfEvent (both
    below) actually checks before deciding whether to run.

    kind:
    - "last_search_found" / "last_search_not_found": checks whether
      the MOST RECENTLY EXECUTED ImageRecognitionEvent/OcrTextEvent in
      THIS SAME playback run found its target or not (see player.py's
      own last_search_found tracking). There's no field naming WHICH
      earlier step to check -- it's always "whatever the last one
      was", matching both how a person naturally thinks about this
      ("did THAT last search work?") and the natural place a
      condition like this gets inserted: directly after the Screen
      IR/OCR step it's asking about. left_variable/operator/
      right_type/right_value are all unused for these two kinds.
    - "variable_compare": compares left_variable's own captured value
      (see CaptureTextEvent) against either a literal string typed in
      (right_type="literal", right_value is that literal) or ANOTHER
      variable's own value (right_type="variable", right_value is
      that other variable's name) -- see player.py's own
      _evaluate_condition for exactly how each operator compares them
      (greater_than/less_than/greater_or_equal/less_or_equal parse
      both sides as numbers when possible, evaluating to False --
      never raising -- when either side genuinely isn't numeric; the
      other four operators are always plain string comparisons).

    A variable referenced by left_variable/right_value that was never
    actually captured (its own CaptureTextEvent never ran, or doesn't
    exist in this task at all) is treated as an empty string, the same
    graceful-degradation convention as player.py's own
    _substitute_variables."""
    kind: Literal["last_search_found", "last_search_not_found", "variable_compare"] = "last_search_found"
    left_variable: str = ""
    operator: Literal["equals", "not_equals", "contains", "not_contains",
                       "greater_than", "less_than", "greater_or_equal", "less_or_equal"] = "equals"
    right_type: Literal["literal", "variable"] = "literal"
    right_value: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Condition":
        return cls(**d)


@dataclass
class IfEvent:
    """Starts a conditional block -- if `condition` evaluates true,
    playback continues normally into the steps immediately following
    this event; if false, playback jumps forward (see player.py's own
    _resolve_if_chain_jump) to this same block's next ElseIfEvent
    whose OWN condition is true, its ElseEvent (unconditional, if
    present), or its matching EndIfEvent if neither exists -- running
    nothing from this block at all in that last case.

    Blocks can nest arbitrarily deep: an IfEvent/ElseIfEvent/ElseEvent/
    EndIfEvent chain fully inside another chain's own branch is
    tracked correctly by DEPTH, not by any explicit parent/child
    reference stored on the events themselves (see player.py's own
    jump-resolution helpers for exactly how) -- the task file itself
    stays a flat list of events, like every other event type in this
    module; nesting is purely a property of how IF/ELSE_IF/ELSE/END_IF
    markers are ordered and paired within that flat list, the same way
    matched parentheses or braces work in any plain text.

    EVERY IfEvent must have a matching EndIfEvent somewhere later in
    the SAME list (enforced at insertion time by webui_app.py, not by
    this class itself) -- an IfEvent with no matching EndIfEvent is a
    malformed task; player.py's own jump-resolution falls back to
    running off the end of the whole task rather than crashing if it
    ever encounters one anyway (a hand-edited task file could still
    produce one), but this should never happen through normal use of
    this app."""
    type: Literal["if"] = "if"
    t: float = 0.0
    condition: Condition = field(default_factory=Condition)
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ElseIfEvent:
    """An alternate branch within an already-open IfEvent's own block
    -- see that class' own docstring for the full feature. Only ever
    actually evaluated (see player.py's own _resolve_if_chain_jump) as
    part of the SAME forward scan that starts when the block's own
    IfEvent (or an EARLIER ElseIfEvent in the same chain) evaluates
    false; reached any other way (normal step-by-step execution
    falling through from a branch that just ran) means SOME earlier
    part of this exact chain already ran, so this one -- and
    everything else in the chain -- is skipped straight to the
    matching EndIfEvent instead, exactly like ElseEvent below."""
    type: Literal["else_if"] = "else_if"
    t: float = 0.0
    condition: Condition = field(default_factory=Condition)
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ElseEvent:
    """The unconditional final branch of an if/else-if/else chain --
    see IfEvent's own docstring for the full feature. Always taken if
    playback's own forward scan (see player.py's own
    _resolve_if_chain_jump) reaches it while still looking for a
    branch to run; always SKIPPED (jumped straight past, to the
    matching EndIfEvent) if reached via normal fall-through instead,
    same as ElseIfEvent."""
    type: Literal["else"] = "else"
    t: float = 0.0
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class EndIfEvent:
    """Closes the if/else-if/else block started by the matching
    IfEvent earlier in the list -- see that class' own docstring for
    the full feature. A pure marker: playback always just steps past
    it and continues, regardless of which branch (if any) actually
    ran."""
    type: Literal["end_if"] = "end_if"
    t: float = 0.0
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class LoopStartEvent:
    """Starts a loop -- steps between this and the matching
    LoopEndEvent repeat according to `kind`:

    - "count": repeats a fixed number of times (`count`). count <= 0
      runs the body zero times, same as a "while" loop whose condition
      is false from the start (see below) -- not an error, just an
      empty loop.
    - "while": repeats for as long as `condition` (same Condition
      class IfEvent uses -- see that dataclass' own docstring for
      every kind/operator) evaluates true, RE-CHECKED every time
      control returns here, including the very first time, BEFORE
      ever running the body once -- a while loop whose condition is
      false from the start runs its body zero times (ordinary while-
      loop semantics, not do-while).
    - "for_each": repeats once per element of a LIST variable (see
      Player.play()'s own initial_list_variables parameter and
      ReplayResult.list_variables), in order, stopping once the list
      is exhausted -- not governed by count/condition at all.
      for_each_list_variable_name names WHICH list; item_variable_name
      is the plain variable name each element gets assigned to for the
      duration of that one pass's own body (e.g. list variable
      "files", item variable "file" lets the body reference {{file}}
      for whichever element is current). Both fields are meaningless
      for "count"/"while". A for_each over a list variable that was
      never actually seeded (see Task.missing_required_variables' own
      "presence, not truthiness" convention, mirrored here) is treated
      as an empty list -- zero passes, not an error.

    max_iterations is a safety cap ALWAYS enforced regardless of
    `kind` -- protects against a genuinely infinite loop (most often a
    "while" condition that can never become false, because whatever it
    depends on is never actually updated inside the loop's own body)
    hanging a playback run forever. Once hit, the loop simply stops
    and playback continues normally with whatever comes after the
    matching LoopEndEvent -- not treated as a failure/error, since a
    hand-built task hitting this is far more likely to be an honest
    mistake than something to halt the whole run over.

    index_variable_name: optional, works identically for ALL THREE
    kinds -- if set, seeded with the CURRENT pass's own 1-based
    iteration number (as a plain string, e.g. "1", "2", "3") every
    time the body starts running. Useful for clicking a slightly
    different position each pass, or just recording "this is pass 3"
    into a captured log/screenshot. Reset to a fresh count on every
    genuinely NEW entry into this SAME LoopStartEvent -- an outer loop
    repeating this one again starts counting from 1 again, matching
    player.py's own loop_iteration_counts reset (see that dict's own
    comment for the full reasoning, which applies identically here).

    Nesting works exactly like IfEvent's own (see that class' own
    docstring for the full reasoning): the task file stays a flat
    list, nesting is purely how LOOP_START/LOOP_END markers are
    ordered and paired within it (see player.py's own
    _find_matching_loop_end/_find_matching_loop_start), and a loop can
    freely contain -- or be contained inside -- an if/else-if/else
    block, tracked completely independently (LOOP_START/LOOP_END
    nesting depth and IF/END_IF nesting depth never interfere with
    each other, since each of player.py's own scanning helpers only
    ever looks at its own marker type)."""
    type: Literal["loop_start"] = "loop_start"
    t: float = 0.0
    kind: Literal["count", "while", "for_each"] = "count"
    count: int = 1
    condition: Condition = field(default_factory=Condition)
    max_iterations: int = 1000
    index_variable_name: str = ""
    for_each_list_variable_name: str = ""
    item_variable_name: str = ""
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class LoopEndEvent:
    """Closes the loop started by the matching LoopStartEvent earlier
    in the list -- see that class' own docstring for the full feature.
    Reaching this always means "one more iteration of the body just
    finished" -- playback jumps BACK to the matching LoopStartEvent to
    decide whether another iteration should run (see player.py's own
    dispatch for both of these event types)."""
    type: Literal["loop_end"] = "loop_end"
    t: float = 0.0
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Step 4's own "what happens next" menu -- shared identically by
# ImageRecognitionEvent's own on_found/on_not_found and OcrTextEvent's
# own equivalent pair, since both step types resolve to the exact same
# "was the target confirmed or not" fork and need the exact same set
# of choices for what to do about it. Deliberately the SAME five
# choices for both the found and not-found branch of either event type
# -- not a found-specific subset and a different not-found-specific
# subset -- so the menu is predictable and identical everywhere it
# appears, even though two of the five happen to behave identically to
# each other on the not-found branch specifically (see "click_static"
# below).
#
# - "continue": the original, only-ever-existed-before behavior, and
#   the default for both branches on every new step -- primary_actions
#   at the found position if found, fallback_actions at the recorded
#   static position if not. A step saved before this feature existed
#   behaves exactly as it always did under this default (see
#   event_from_dict's own default-filling for on_found/on_not_found).
# - "click_static": always run fallback_actions at their fixed
#   recorded position, regardless of whether the target was actually
#   found -- a deliberate OVERRIDE on the found branch (ignore where it
#   was actually recognized, click the static spot anyway), and
#   functionally identical to "continue" on the not-found branch
#   specifically (there's no "found position" to have used instead).
# - "skip": perform no action at all for this step, just move on to
#   the next one -- distinct from "continue" with empty action lists,
#   which is still a valid, silent no-op today (see
#   ImageRecognitionEvent's own docstring on primary_actions) but was
#   never an explicit choice presented as one.
# - "stop_fail": stop the whole task immediately, at this step,
#   recorded/reported as a FAILURE -- e.g. "if the login button isn't
#   there, something is genuinely wrong, don't keep going."
# - "stop_success": stop the whole task immediately, at this step,
#   recorded/reported as a SUCCESS -- e.g. "if this popup shows up,
#   dismiss it and we're done here" or "wait for this text, and once
#   it appears, the task is complete" -- composes naturally with
#   OcrTextEvent's own is_wait_only (both action lists left empty) for
#   exactly that second example, without needing yet another field.
OUTCOME_CHOICES = ("continue", "click_static", "skip", "stop_fail", "stop_success")


@dataclass
class ImageRecognitionAction:
    """One click or move-path captured while F1-registering inside the
    Screen IR window (see webui/screen_ir_window.html and this app's
    own real Recorder/MoveEvent, which this deliberately mirrors -- see
    `path` below). Reused for BOTH of an ImageRecognitionEvent's two
    independent action lists (primary_actions and fallback_actions):
    the field names are intentionally generic ("x"/"y") rather than
    named for one specific list, since which coordinate space they're
    relative to is entirely determined by which list they're stored
    in, not by anything on this class itself -- see
    ImageRecognitionEvent's own docstring.

    order is the 0-based position of this action within its own list
    -- stored explicitly (not just relied upon as list order) so a
    hand-edited or partially-migrated recording can't silently replay
    actions out of sequence.

    path is populated only for kind="move" -- a throttled run of
    [t, x, y] samples, t in seconds relative to the moment F1 was
    pressed to start that particular registration run, exactly
    mirroring MoveEvent's own path shape (see that class's own
    docstring) rather than a single point, so a hover/glide gesture
    captured in the Screen IR window can be replayed with the same
    realistic motion a real recording's own MoveEvent already gets --
    not just teleported straight to an end point. x/y for a "move"
    action are kept in sync with path's own last sample purely as a
    quick-glance/back-compat convenience (e.g. for any code that only
    cares "where did this end up", or for a step saved before `path`
    existed at all, which has real x/y but no path -- see
    ImageRecognitionAction.effective_move_path below for how playback
    handles that older shape).

    text/duration_ms/key_combo are populated only for their own
    matching kind ("type"/"wait"/"key" respectively) -- added for the
    Screen IR/OCR window's own "extra actions" step (see
    screen_ir_window.html's own Phase ACTIONS), which lets a person
    attach typing, an explicit wait, or a single key/key-combo press
    to a found/not-found outcome, not just clicks -- see this app's
    own OUTCOME_CHOICES for why that "tied to the recognition result,
    not just an unconditional event elsewhere in the task" distinction
    is the actual point of these three, not merely "typing exists
    elsewhere too". key_combo is stored ALREADY in pynput's own key-
    naming convention (e.g. "ctrl+a", "backspace") -- converted at
    capture time on the JS side (see screen_ir_window.html's own
    JS_KEY_TO_PYNPUT table) specifically so player.py's own replay
    (_run_image_recognition_action) can reuse the exact same
    _resolve_key lookup the main KeyEvent replay path already uses,
    rather than needing a second, parallel key-name-mapping table
    living in Python too.

    action_id is a short, unique-within-this-session identifier
    assigned at creation time (by whichever UI created the action --
    Screen IR/OCR's own F1 click/move registration, or the newer
    Phase ACTIONS three-field UI) -- what lets that same UI's own
    actions list reliably reference/edit/delete a specific entry even
    after others around it have been added/removed/reordered, rather
    than relying on array index (which shifts under exactly those
    operations). Not meant to be globally unique or persisted-and-
    matched-across-sessions -- purely a within-this-one-recording-
    session handle. "" (never assigned) for anything saved before this
    field existed -- harmless, since nothing in playback ever reads
    it; only the recording-time UI itself does."""
    order: int = 0
    kind: str = "click"            # "click" | "move" | "type" | "wait" | "key"
    button: str = "left"           # "left" | "right" | "middle" -- unused for "move"/"type"/"wait"/"key"
    x: int = 0
    y: int = 0
    path: List[List[float]] = field(default_factory=list)  # move only: [[t, x, y], ...]
    text: str = ""                 # type only
    # type only -- False (the default, and this app's own original,
    # only-ever-existed-before behavior) types the whole string
    # instantly (pynput's own keyboard.type(), no delay at all between
    # characters); True instead sends each character with a small,
    # deliberate delay between keystrokes (see player.py's own
    # _run_image_recognition_action for the exact timing). Exists for
    # a real, concrete case instant typing can trip up: some web
    # forms/search boxes with debounced validation or autocomplete
    # don't reliably react the same way to a whole string appearing at
    # once as they do to it arriving one keystroke at a time -- this
    # is an escape hatch for exactly those, not a new default, since
    # instant is faster and already works fine for the large majority
    # of targets.
    realistic_typing: bool = False
    duration_ms: int = 0           # wait only
    key_combo: str = ""            # key only -- pynput-style, e.g. "ctrl+a", "backspace"
    action_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ImageRecognitionAction":
        return cls(**d)

    def effective_move_path(self) -> List[List[float]]:
        """path if this action actually has one, otherwise a single-
        sample fallback built from x/y -- lets playback (see player.py)
        treat every "move" action uniformly regardless of whether it
        was captured by the current path-based Screen IR window or an
        older, single-point-only version of it."""
        if self.path:
            return self.path
        return [[0.0, float(self.x), float(self.y)]]


@dataclass
class ScrollDirectionConfig:
    """One entry in an ImageRecognitionEvent/OcrTextEvent's own
    scroll_directions list (see that field's own docstring for the
    full "scroll-and-search" feature this belongs to) -- one enabled
    scroll direction, its own timing/amount, at a specific position in
    the list's own priority order (list order IS the priority order;
    there's no separate index field the way ImageRecognitionAction has
    its own explicit `order` -- reordering this list via the Step
    "change order" UI reorders playback's own attempt order directly).

    duration_s is a per-direction GIVE-UP point, not a mandatory full
    run -- playback (see player.py's own _run_scroll_search) checks
    for a match after every single scroll tick and stops the INSTANT
    one is found, in any direction, not just once duration_s has fully
    elapsed. Once duration_s is exhausted for one direction with no
    match, playback moves on to the NEXT direction in this list, not
    back to the first.

    amount is in pynput's own scroll() "steps" -- deliberately NOT
    described as a fixed number of screen pixels or literal text lines
    despite the Step UI's own "lines" label for it (see that field's
    own on-page explanation): what one step actually moves varies by
    OS and even by individual application (mouse settings, app-
    specific scroll handling), so this is a convenient mental model,
    not a precise, cross-platform guarantee."""
    direction: str = "down"        # "up" | "down" | "left" | "right"
    duration_s: float = 30.0
    amount: int = 3
    interval_ms: int = 100

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ScrollDirectionConfig":
        return cls(**d)


@dataclass
class ImageRecognitionEvent:
    """A "Screen IR" step: recorded via the freeze-screen flow described
    in overlay.py's screen_ir_* functions, rather than captured live
    like every other event in this module (closer in spirit to
    SpecialActionEvent -- see that class's own docstring -- in that
    it's a deliberate, explicitly-triggered insertion, not raw input
    capture, though unlike SpecialActionEvent it CAN be produced during
    live Recording, via the Screen IR toggle hotkey).

    Two independent, unordered-relative-to-each-other action lists are
    stored, matching the two frozen-screen phases a person walks
    through when recording this step (see overlay.py):

    - primary_actions: clicks/moves performed on Screen 3, the zoomed
      crop of the selected region. Coordinates are relative to
      `template`'s own pixel space at its ORIGINAL (unzoomed)
      resolution -- the zoom level shown on screen is a display/
      precision aid only, never baked into stored coordinates, so
      these offsets stay correct however far in the user happened to
      zoom while clicking. On playback these are the actions replayed
      at (matched region position + this offset) once the template is
      found.
    - fallback_actions: clicks/moves performed on Screen 1, the full
      frozen desktop, in absolute (virtual-desktop) screen coordinates.
      Replayed as-is, unchanged, if the template can't be found within
      `timeout_ms`.

    Deliberately NOT required to have matching counts or order between
    the two lists (see the Record section's own explanation of this
    step type) -- they're two independent, independently-replayable
    ways of performing the same intended action, not a paired
    before/after recording of one gesture, so the person recording
    isn't forced to make every fallback click correspond to exactly
    one recognition click or vice versa.

    template/region/recorded_desktop_size travel together as the
    identity of what's being recognized; confidence/timeout_ms/
    poll_interval_ms are per-recording settings applied to every
    Screen IR step in that recording (set once, globally, in the
    Record section's own "Image on screen recognition" sub-options --
    see webui/index.html), copied onto each step at record time so an
    already-saved step's behavior doesn't silently change if the
    global default is edited later."""
    type: Literal["image_recognition"] = "image_recognition"
    t: float = 0.0
    # Path to the saved template PNG, relative to the task's own
    # directory (mirrors how screen-recording video references are
    # already stored relative to the task -- see task.py/storage
    # conventions), e.g. "image_recognition/step_0007.png".
    template: str = ""
    # "screenshot" (the default -- template cropped from the live
    # desktop screenshot taken at record time, as this always worked
    # before) or "custom_image" (template cropped from a person-
    # supplied image file instead -- see webui/screen_ir_window.html's
    # own pickCustomImage). Matching itself never reads this field at
    # all (player.py loads and matches the saved template PNG the
    # same way either way) -- it exists purely so region/
    # recorded_desktop_size below are correctly INTERPRETABLE
    # afterward: for a custom-image template, both are in that
    # image's own local pixel space, not real desktop coordinates, so
    # the "sanity-compare against fallback_actions' absolute
    # coordinates" use those two fields already documented for
    # (immediately below) only actually applies when this is
    # "screenshot".
    template_source: str = "screenshot"
    # Additional reference images to fall back through, in order, if
    # `template` above doesn't clear confidence -- e.g. the same
    # button in a hover state, a dark-mode variant, or any other
    # legitimate alternate appearance of "the same" target element a
    # single frozen template can't capture on its own. Each entry is a
    # path relative to the task's own directory, same convention as
    # `template` itself. Empty by default (every existing, already-
    # recorded task has no such thing and behaves exactly as before --
    # this is purely additive, never a required field to populate).
    #
    # Checked in order, ALL within the SAME shared timeout_ms/
    # poll_interval_ms search budget as `template` itself -- not each
    # given its own separate full timeout, which would make total
    # search time balloon unpredictably with however many extra images
    # happen to be attached. Every poll tick tries `template` first,
    # then each of these in order, stopping the instant any one of
    # them clears confidence -- see player.py's own
    # _find_image_recognition_match_multi_template.
    #
    # Scoped to match_mode == "best" and no scroll_point -- not
    # combined with "which occurrence" (nth/all) or "scroll until
    # found" for the same reason those two features aren't combined
    # with each other either (see match_mode's own docstring): trying
    # several template images, several occurrences of each, while also
    # scrolling to look for more, compounds into a search whose actual
    # behavior would be hard for anyone to predict or reason about.
    # extra_templates is simply ignored (template alone is used, same
    # as before this field existed) whenever either of those other two
    # is active.
    extra_templates: List[str] = field(default_factory=list)
    # Opt-in (off by default -- changes real search behavior, so never
    # silently on): when True, playback tries a NARROWED search around
    # known_location below FIRST, before falling back to the normal
    # full-screen search (see player.py's own
    # _find_image_recognition_match_near_region and
    # _run_image_recognition_event) -- meaningfully faster on the
    # common case (the element hasn't actually moved), since matching
    # a small crop is far cheaper than scanning the whole desktop, and
    # incidentally more resistant to a false-positive match on a
    # similar-looking element elsewhere on screen, since the narrowed
    # search never even looks there first.
    #
    # Falling back to the existing full-screen search on a miss is not
    # a special case -- it's the SAME search this event has always
    # done, completely unchanged, just given the full remaining
    # timeout budget rather than skipped straight to. Nothing about
    # remember_location changes what happens when the narrowed search
    # fails; it only adds a cheap first attempt before that.
    remember_location: bool = False
    # A SEPARATE toggle from remember_location above, only meaningful
    # when that one is also True: controls whether a successful
    # FULL-SCREEN fallback (the element wasn't where known_location
    # said, but was found elsewhere) is allowed to UPDATE
    # known_location for next time, or whether every search keeps
    # trying the SAME starting position forever.
    #
    # Off by default -- the safer starting point of the two: with
    # remember_location on but this off, every search still gets the
    # speed benefit of trying a known spot first, but that spot is
    # always `region` (the ORIGINAL recorded position), never
    # something a single full-screen match happened to land on. This
    # matters because a full-screen fallback match is exactly the
    # scenario most at risk of a false positive (a similar-looking
    # element elsewhere on screen) -- letting ONE such match silently
    # become the new "known" position, with no confirmation, means a
    # single bad match could send every SUBSEQUENT search in this run
    # looking in the wrong place first (though the full-screen
    # fallback would still eventually catch it there each time; this
    # only affects which position gets tried FIRST, never whether the
    # element can still be found at all).
    #
    # Turning this on trades that caution for adaptiveness -- worth it
    # for an element that's known to genuinely drift (a window that
    # gets resized/repositioned between runs) rather than one that's
    # just occasionally, spuriously matched somewhere else.
    auto_learn_location: bool = False
    # The CURRENT best-known position to try first -- [x, y, width,
    # height] in the same absolute virtual-desktop pixel space as
    # `region` above (see that field's own docstring). Empty means
    # "nothing learned yet -- use `region` itself as the starting
    # point" (region is exactly this position anyway, at the moment
    # this step was first recorded).
    #
    # Updated ONLY IN MEMORY, for the duration of a single play() call
    # -- see player.py's own _run_image_recognition_event -- and ONLY
    # when auto_learn_location above is also True, whenever the
    # full-screen fallback search succeeds at a genuinely different
    # position than what was tried first. This means a loop repeating
    # this same step benefits progressively within one run (each pass
    # starts from wherever the LAST pass actually found it). Whether a
    # brand new, SEPARATE playback run also starts from a position
    # learned here, rather than back from `region` again, depends
    # entirely on persist_location below -- off by default, meaning
    # this field's own in-memory changes are NOT written back to the
    # task file on disk unless that separate opt-in is also on.
    known_location: List[int] = field(default_factory=list)
    # A THIRD toggle, only meaningful when remember_location AND
    # auto_learn_location above are both True: whether a position
    # LEARNED during one run should be written back to the task file
    # on disk, so a brand new, SEPARATE playback run also starts from
    # it (see task.py's own Task.play, which does the actual
    # snapshot-compare-and-save around a run, and cli.py's own play
    # subcommand, which always passes its own task file's path in for
    # this to use).
    #
    # Off by default -- deliberately a step further than just turning
    # on auto_learn_location: THAT alone only ever affects the
    # CURRENT run's own in-memory state (see known_location's own
    # docstring), which is already useful and comes with no disk-
    # write risk at all. This field additionally writes the task file
    # back to disk, at the end of whichever run actually changed it --
    # a real, if small, risk (two runs of the SAME task modifying the
    # file at once, or a save landing badly if the process is killed
    # mid-write) that's worth requiring an explicit, separate opt-in
    # for, rather than bundling into auto_learn_location itself.
    persist_location: bool = False
    # Matches in grayscale (both the template and the live capture
    # converted before comparison) instead of full color -- makes the
    # comparison insensitive to pure color shifts (a night-light/
    # redshift mode, a monitor calibration change, a subtle theme
    # tint) that don't actually change an element's shape or contrast,
    # while still comparing everything else about it normally. Off by
    # default -- color often carries real MEANING in a UI (a red
    # "Delete" button and a blue "Save" button can share the same
    # shape/icon, differing only in color), so this is opt-in per
    # step, not a blanket default that could make two genuinely
    # different, differently-colored elements register as a match.
    grayscale: bool = False
    # Off by default -- adds a curated set of extra scale factors
    # (see player.py's own _IR_MATCH_SCALES_WIDE_DPI docstring for the
    # exact list and what each represents) to the normal +/-15% search
    # range, specifically to cover a genuinely DIFFERENT display-scale
    # setting between the recording and playback machines (125% vs
    # 150%, 100% vs 200%, etc.), not just minor same-scale rendering
    # jitter -- the normal range already handles that. Opt-in, not a
    # blanket default, purely for cost: every extra scale is a full
    # additional cv2.matchTemplate pass against the whole live screen,
    # on every single poll, for the entire timeout window, so turning
    # this on for a step that doesn't actually need it is pure wasted
    # search time (and, worse, a slightly higher chance of a
    # coincidental false-positive match at some unusual scale) for no
    # benefit. Meant for the specific, known situation of recording on
    # one machine/monitor and playing back on another with different
    # display scaling -- not something a person should need to reach
    # for otherwise, since the plain default range already handles the
    # overwhelmingly common case (same machine, or same nominal scale
    # setting, as when this template was recorded).
    try_wide_dpi_range: bool = False
    # Off by default, same shape/reasoning as try_wide_dpi_range just
    # above -- adds a small extra set of rotation angles (see
    # player.py's own _IR_MATCH_ROTATION_ANGLES_DEG docstring for the
    # exact list) to the search, specifically for a genuinely tilted
    # monitor, capture pipeline, or similar minor physical/rendering
    # skew between the recording and playback machines -- not
    # something a normal desktop UI element is ever actually rotated
    # by on its own. Same cost trade-off as try_wide_dpi_range: every
    # extra angle multiplies the number of full search passes tried on
    # every poll, so this is opt-in, not a default, and the two flags
    # combine multiplicatively if both are on (every angle tried at
    # every scale) -- deliberately not a reason to avoid combining
    # them when a step genuinely needs both, just something to know
    # going in cost-wise.
    try_rotation_tolerance: bool = False
    # Off by default. A fundamentally DIFFERENT technique from the
    # scale/rotation search above -- see player.py's own
    # _match_orb_features docstring for the full explanation -- tried
    # ONCE, only as a genuine last resort after that entire search
    # (across every scale/rotation combination it's set to try) has
    # already failed to confidently find anything across the WHOLE
    # timeout window. Meant for a specifically different failure mode
    # than try_wide_dpi_range/try_rotation_tolerance above: not "the
    # element looks the same but at a different size/angle", but "the
    # element looks PARTLY different" -- a tooltip briefly covering
    # part of it, a subtly different redraw/antialiasing pass -- which
    # pixel-by-pixel correlation is inherently more sensitive to than
    # this feature's own local, independent-features approach. Bounded
    # to one extra attempt per search (not per poll) specifically
    # because it's meaningfully more expensive per attempt than one
    # NCC pass would be.
    try_feature_matching_fallback: bool = False
    # Same shape/scope as try_feature_matching_fallback just above --
    # one bounded extra attempt, only as a genuine last resort, and
    # BOTH are tried (whichever are enabled) with the higher-scoring
    # result winning if both are on -- see player.py's own
    # _match_template_edges docstring for what this technique is and
    # why it targets a DIFFERENT failure mode (a theme/dark-mode color
    # swap) than try_feature_matching_fallback's own (partial
    # occlusion).
    try_edge_matching_fallback: bool = False
    # [x1, y1, x2, y2] of the selected region in absolute virtual-
    # desktop pixel coordinates at record time -- kept alongside the
    # template image itself (not just implied by the PNG's own
    # dimensions) so a future re-crop/re-select flow has the original
    # placement to diff against, and so fallback_actions' absolute
    # coordinates and this region can be sanity-compared for "did the
    # user click roughly where they said the element was" diagnostics.
    # (Only true in that absolute-desktop sense when template_source
    # is "screenshot" -- see that field's own docstring.)
    region: List[int] = field(default_factory=lambda: [0, 0, 0, 0])
    # (width, height) of the FULL virtual desktop (all monitors, one
    # combined bounding box) at record time -- multi-monitor capture
    # means this is not simply one monitor's resolution; used the same
    # way ClickEvent/every other event's implicit resolution context
    # would be, as a hint for scaling/drift detection, never required
    # for matching to succeed.
    recorded_desktop_size: List[int] = field(default_factory=lambda: [0, 0])
    # "pixels" (the default, and the only thing every task recorded
    # before this field existed ever has): `region` above is
    # [x1, y1, x2, y2] in absolute virtual-desktop pixels, exactly as
    # documented on that field. "relative": `region` instead holds
    # [x1_pct, y1_pct, x2_pct, y2_pct] -- each 0-100, a percentage of
    # recorded_desktop_size's own width/height -- so the narrowed
    # known-location search this region feeds (see player.py's own
    # remember_location handling) can be converted back to CURRENT
    # screen pixels at playback time and land in proportionally the
    # same place even when played on a different resolution than it
    # was recorded at, instead of the stale absolute pixel box a
    # resolution change would otherwise leave it pointed at. See
    # region_to_relative/region_to_absolute below for the actual
    # conversion, and webui_app.py's own "Use relative (%) coordinates"
    # Screen IR option for where this gets set.
    region_mode: Literal["pixels", "relative"] = "pixels"
    primary_actions: List[ImageRecognitionAction] = field(default_factory=list)
    fallback_actions: List[ImageRecognitionAction] = field(default_factory=list)
    # "Scroll x/y until found" -- an optional, additional search
    # strategy tried BETWEEN the region select step and the search
    # itself: for as long as it takes (or until scroll_directions'
    # own per-direction durations are exhausted), scroll at
    # scroll_point while repeatedly re-checking for a match, rather
    # than a single, one-shot check of whatever's already visible.
    # scroll_point is None (the default, and the ONLY thing this
    # feature's own presence/absence hinges on -- there's no separate
    # boolean) for the huge majority of steps that never need this at
    # all, in which case this event behaves exactly as it always did
    # -- confidence/timeout_ms/poll_interval_ms below (the ORIGINAL,
    # only-ever-existed-before search mechanism) still apply
    # unchanged. Once scroll_point IS set, though, this step's own
    # search process is genuinely REPLACED, not supplemented -- see
    # player.py's own _run_scroll_search: timeout_ms/poll_interval_ms
    # stop being consulted at all, since scroll_directions' own
    # per-direction duration_s fields are now the real timing budget.
    # [x, y] in absolute virtual-desktop pixel coordinates -- a FIXED
    # point (not a click -- see webui/screen_ir_window.html's own
    # scroll-point registration step), just where the cursor needs to
    # sit for scroll-wheel input to land in the right place, exactly
    # the same "this is where the mouse is, not a button press" idea
    # ImageRecognitionAction's own "move" kind already captures for
    # ordinary hover gestures.
    scroll_point: Optional[List[int]] = None
    # Ordered priority list of enabled directions and their own
    # settings -- see ScrollDirectionConfig's own docstring for what
    # each entry means and how playback actually uses them. Empty by
    # default, same as every other list field on this class.
    scroll_directions: List[ScrollDirectionConfig] = field(default_factory=list)
    confidence: float = 0.85
    timeout_ms: int = 5000
    poll_interval_ms: int = 200
    # "One more, gentler try before giving up." 0.0 (the default, and
    # a complete no-op at that value -- matching this class's own
    # original, only-ever-existed-before behavior exactly) disables
    # this entirely. A positive value means: if the normal search
    # times out with nothing clearing `confidence`, but the single
    # best score genuinely seen across the whole search came within
    # this amount of it (score >= confidence - relaxed_confidence_delta),
    # treat it as found anyway rather than immediately falling back.
    # For a near-miss caused by something that doesn't actually matter
    # (minor rendering/anti-aliasing differences, a slightly different
    # sub-pixel scale) rather than a genuinely different or absent
    # element. No extra screen captures or search time -- the relaxed
    # check only ever runs against the best score already tracked
    # during the ordinary search that already happened.
    relaxed_confidence_delta: float = 0.0
    # "Which occurrence" -- one of "best" (the default, and this
    # class's own original, only-ever-existed-before behavior: find
    # whichever single occurrence scores highest, exactly as if this
    # field didn't exist), "nth" (find every occurrence, then act on
    # specifically the one at match_index below -- "not found" if
    # fewer than match_index occurrences turn up at all), or "all"
    # (act on EVERY occurrence found, one at a time, in reading order,
    # re-searching the screen fresh after each one so a list that
    # shrinks as items are acted on -- a delete button removing its
    # own row, say -- is handled correctly rather than acting on stale,
    # pre-computed positions; capped at a fixed number of iterations,
    # see player.py's own _MAX_ALL_OCCURRENCES_ITERATIONS, as a safety
    # net for an action that doesn't actually change what was matched,
    # which would otherwise search-and-act on the same one forever).
    #
    # "Occurrence" order is READING ORDER (top-to-bottom, then left-to-
    # right within a row), not match score -- the natural, predictable
    # way a person visually scanning the screen would count "the 2nd
    # one", and stable in a way sorting by score wouldn't be: two
    # near-tied candidates could otherwise swap which one is "1st" and
    # which is "2nd" between separate runs over nothing more than
    # sub-pixel rendering noise.
    #
    # NOT combined with scroll_point/scroll_directions above -- "nth"/
    # "all" only ever search whatever's currently visible on screen
    # without scrolling, even if scroll_point is also set on this same
    # event; screen_ir_window.html's own UI keeps the two mutually
    # exclusive for exactly this reason, rather than trying to define
    # what "scroll to find the 3rd occurrence" would even mean.
    match_mode: str = "best"
    # Only meaningful when match_mode == "nth" -- which occurrence,
    # 1-indexed (the 1st, the 2nd, ...) in the reading-order sense
    # match_mode's own docstring describes. Ignored entirely for
    # "best"/"all".
    match_index: int = 1
    # Step 4's own "what happens next" behavior -- one of
    # OUTCOME_CHOICES (see that constant's own docstring for the full
    # menu and semantics, shared identically with OcrTextEvent's own
    # on_found/on_not_found below). "continue" for both is the
    # original, only-ever-existed-before behavior: primary_actions at
    # the found position if found, fallback_actions at the static
    # position if not -- so a step saved before this feature existed
    # (loaded from an old task.json with neither field present) is
    # handled by event_from_dict's own default-filling and behaves
    # exactly as it always did, not silently gaining new behavior.
    on_found: str = "continue"
    on_not_found: str = "continue"
    # Final step, both modes -- two plain, real delays, applied
    # exactly once each during playback of this event, REGARDLESS of
    # whether the element/text ends up found or not (see this app's
    # own Step 7 on-page text for the fuller explanation shown to the
    # person configuring it). delay_before_ms happens right before
    # this step's own search even starts (before scroll_point/
    # scroll_directions above, if those are set too); delay_after_ms
    # happens after EVERYTHING for this step is done -- search, any
    # scroll-and-search, and every primary/fallback action -- right
    # before playback moves on to whatever's next in the task.
    #
    # Deliberately real, stored numbers applied directly at playback
    # time -- NOT the same mechanism the single, now-removed "custom
    # wait" field used to use (Recorder.add_extra_wait, a RECORDING-
    # time clock trick with no field of its own to persist, whose
    # entire effect was already baked into a recorded task's own
    # inter-event timestamps the moment recording happened, forever,
    # independent of anything on this class). That trick made sense
    # for a single "after this step, before resuming the live
    # recording" delay; it has nothing to attach to for a delay that
    # needs to happen BEFORE a step starts, so replacing it with two
    # plain fields is a genuinely different, simpler mechanism, not a
    # refactor of the old one -- and needs no migration for old tasks,
    # since the old mechanism's own effect was never stored on the
    # event to begin with.
    delay_before_ms: int = 0
    delay_after_ms: int = 0
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d


@dataclass
class OcrTextEvent:
    """An "OCR Text" step: recorded via the SAME freeze-screen flow
    Screen IR uses (see overlay.py's open_screen_ir_window, its mode
    parameter -- one shared window, not a second persistent WebEngine-
    based window alongside it, which past experience this session
    found genuinely destabilizes the app), but matches by READING TEXT
    on the live screen at playback time (via tesseract, called
    directly -- see ocr.py) rather than by pixel template matching.

    Complementary to Screen IR, not a replacement for it -- the two
    fail in opposite ways. Template matching is fragile to anything
    that changes pixels without changing meaning (theme, DPI, font
    rendering, a 1px shift), and especially bad for TEXT-heavy targets
    specifically: a button whose only distinguishing feature is its
    label re-rendering even slightly differently makes the recorded
    template stale. OCR is robust to exactly those cosmetic changes
    (it reads the words, not the pixels) but useless for icon-only
    targets with no text on them at all. Use whichever one actually
    matches what makes the target identifiable.

    Two independent action lists, same shape and the same
    unordered-relative-to-each-other relationship as
    ImageRecognitionEvent's own primary_actions/fallback_actions (see
    that class's own docstring for the fuller reasoning, which applies
    identically here) -- EXCEPT both may be empty AT ONCE here, unlike
    ImageRecognitionEvent. An empty primary_actions there means "the
    recognized element itself gets no action, only the fallback
    position does" -- but here, empty on BOTH deliberately means "wait
    for this text to appear (or the timeout, if it never does), then
    move on -- without clicking anything either way." That's a real,
    intentional use of this same step type (blocking a task until a
    page/dialog/status has genuinely changed, not just guessing a
    fixed delay was long enough), not a step that's missing something
    it needs -- see is_wait_only.

    target_text is what gets searched for on the live screen at
    playback, matched fuzzily (see player.py's own
    _find_ocr_text_match) since OCR output for the same real text is
    rarely pixel-perfect from one render to the next -- tolerating a
    misread character or two is essential, not a nicety. Auto-filled
    from running OCR on the selected region at RECORD time (see
    screen_ir_window.html's own OCR-mode text-confirm field), but
    stored here as a plain, already-resolved string the person could
    also have hand-edited if that first OCR pass misread it -- playback
    never re-derives it from the region image.
    """
    type: Literal["ocr_text"] = "ocr_text"
    t: float = 0.0
    target_text: str = ""
    # [x1, y1, x2, y2] of the selected region in absolute virtual-
    # desktop pixel coordinates at record time -- same bookkeeping
    # role as ImageRecognitionEvent's own region (diagnostics, a future
    # re-select's starting point), but NOT used to constrain the
    # playback search -- the whole point is the text may have moved,
    # so _find_ocr_text_match always reads the full live screen, not
    # just this original box.
    region: List[int] = field(default_factory=lambda: [0, 0, 0, 0])
    recorded_desktop_size: List[int] = field(default_factory=lambda: [0, 0])
    primary_actions: List[ImageRecognitionAction] = field(default_factory=list)
    fallback_actions: List[ImageRecognitionAction] = field(default_factory=list)
    # Same "scroll x/y until found" feature, same semantics, as
    # ImageRecognitionEvent's own scroll_point/scroll_directions (see
    # that class's own docstring) -- the per-scroll-tick match check
    # here is _find_ocr_text_match against target_text above, same as
    # this event's own normal (non-scrolling) search already is,
    # rather than image-template matching.
    scroll_point: Optional[List[int]] = None
    scroll_directions: List[ScrollDirectionConfig] = field(default_factory=list)
    # A fuzzy STRING-similarity ratio (0.0-1.0) -- a different scale
    # and meaning than ImageRecognitionEvent's own confidence (an
    # image-correlation score), even though both are called
    # "confidence" and both are copied onto each step at record time
    # from the Record section's own global OCR sub-options, the same
    # "set once, applies to every step in this recording" convention
    # ImageRecognitionEvent's own docstring explains.
    confidence: float = 0.75
    timeout_ms: int = 10000
    poll_interval_ms: int = 300
    # Same "one more, gentler try" feature as ImageRecognitionEvent's
    # own identical field -- see that class's own docstring.
    relaxed_confidence_delta: float = 0.0
    # Same "which occurrence" feature as ImageRecognitionEvent's own
    # identical fields -- see that class's own match_mode/match_index
    # docstrings.
    match_mode: str = "best"
    match_index: int = 1
    # Same shared menu, same defaults, same "old steps behave exactly
    # as before" backward-compat reasoning as ImageRecognitionEvent's
    # own on_found/on_not_found -- see OUTCOME_CHOICES' own docstring
    # for the full menu and semantics (shared verbatim between both
    # event types).
    on_found: str = "continue"
    on_not_found: str = "continue"
    # Same "final step, both modes" delay feature as
    # ImageRecognitionEvent's own delay_before_ms/delay_after_ms --
    # see that class's own docstring for the full "why" and exact
    # semantics, identical here.
    delay_before_ms: int = 0
    delay_after_ms: int = 0
    # True by default -- see ocr.py's own extract_word_boxes.
    # optimize_for_ui_text docstring for exactly what this changes
    # (tesseract page-segmentation mode plus small-crop upscaling) and
    # why it defaults on. Per-step, same "recorded once, can be turned
    # off for a specific step that somehow reads worse with it on"
    # convention as confidence/poll_interval_ms above, rather than a
    # single global on/off switch -- a person may have several OCR
    # Text steps in one task with genuinely different-sized regions.
    optimize_for_ui_text: bool = True
    description: Optional[str] = None

    @property
    def is_wait_only(self) -> bool:
        """True when this step has NO actions registered on either
        list -- the "wait for this text to appear" use case (see this
        class's own docstring), not a step that's missing something it
        needs. Determined structurally from the two action lists
        rather than a separate stored flag, so there's exactly one
        source of truth for what a given step actually does."""
        return not self.primary_actions and not self.fallback_actions

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d


Event = ClickEvent  # type: ignore  # (union documented below for readability)
AnyEvent = ("ClickEvent | ScrollEvent | DragEvent | MoveEvent | KeyEvent | "
            "TypedTextEvent | SpecialActionEvent | WaitEvent | CaptureTextEvent | "
            "IfEvent | ElseIfEvent | ElseEvent | EndIfEvent | "
            "LoopStartEvent | LoopEndEvent | "
            "ImageRecognitionEvent | OcrTextEvent")


EVENT_CLASSES = {
    "click": ClickEvent,
    "scroll": ScrollEvent,
    "drag": DragEvent,
    "move": MoveEvent,
    "key": KeyEvent,
    "typed_text": TypedTextEvent,
    "special_action": SpecialActionEvent,
    "wait": WaitEvent,
    "capture_text": CaptureTextEvent,
    "if": IfEvent,
    "else_if": ElseIfEvent,
    "else": ElseEvent,
    "end_if": EndIfEvent,
    "loop_start": LoopStartEvent,
    "loop_end": LoopEndEvent,
    "image_recognition": ImageRecognitionEvent,
    "ocr_text": OcrTextEvent,
}


def event_from_dict(d: Dict[str, Any]):
    cls = EVENT_CLASSES.get(d.get("type"))
    if cls is None:
        raise ValueError(f"Unknown event type: {d.get('type')}")
    d = dict(d)
    if cls is DragEvent:
        d["start_context"] = ElementContext.from_dict(d.get("start_context"))
        d["end_context"] = ElementContext.from_dict(d.get("end_context"))
    elif cls is SpecialActionEvent:
        pass  # no ElementContext field to rebuild
    elif cls is WaitEvent:
        pass  # no ElementContext field to rebuild -- same as SpecialActionEvent above
    elif cls is CaptureTextEvent:
        pass  # no ElementContext field to rebuild -- same reasoning as WaitEvent above
    elif cls in (IfEvent, ElseIfEvent, LoopStartEvent):
        # Reconstructs the nested Condition dataclass from its own
        # plain dict form -- same pattern as ImageRecognitionEvent/
        # OcrTextEvent's own scroll_directions just below (a list of
        # ScrollDirectionConfig instead of a single nested dataclass,
        # but the same "asdict() flattened it, from_dict() rebuilds
        # it" round trip). LoopStartEvent's own condition field is
        # unused for kind="count" (see that class' own docstring) but
        # still needs reconstructing regardless -- it's still a plain
        # dict at this point either way, and a "count" loop keeps its
        # own (unused, default) Condition object around rather than
        # None, matching every other dataclass field's own "always a
        # real value, just possibly an unused/default one" convention.
        cond = d.get("condition")
        d["condition"] = cond if isinstance(cond, Condition) else Condition.from_dict(cond or {})
    elif cls in (ElseEvent, EndIfEvent, LoopEndEvent):
        pass  # no nested Condition or ElementContext field to rebuild -- pure markers
    elif cls is ImageRecognitionEvent:
        d["primary_actions"] = [
            a if isinstance(a, ImageRecognitionAction) else ImageRecognitionAction.from_dict(a)
            for a in d.get("primary_actions") or []
        ]
        d["fallback_actions"] = [
            a if isinstance(a, ImageRecognitionAction) else ImageRecognitionAction.from_dict(a)
            for a in d.get("fallback_actions") or []
        ]
        d["scroll_directions"] = [
            sd if isinstance(sd, ScrollDirectionConfig) else ScrollDirectionConfig.from_dict(sd)
            for sd in d.get("scroll_directions") or []
        ]
    elif cls is OcrTextEvent:
        # Same action-list shape/reconstruction as ImageRecognitionEvent
        # above (both reuse ImageRecognitionAction) -- no context field
        # to rebuild here either, same as that branch.
        d["primary_actions"] = [
            a if isinstance(a, ImageRecognitionAction) else ImageRecognitionAction.from_dict(a)
            for a in d.get("primary_actions") or []
        ]
        d["fallback_actions"] = [
            a if isinstance(a, ImageRecognitionAction) else ImageRecognitionAction.from_dict(a)
            for a in d.get("fallback_actions") or []
        ]
        d["scroll_directions"] = [
            sd if isinstance(sd, ScrollDirectionConfig) else ScrollDirectionConfig.from_dict(sd)
            for sd in d.get("scroll_directions") or []
        ]
    else:
        ctx = d.get("context")
        d["context"] = ElementContext.from_dict(ctx) if ctx else None
    return cls(**d)


def region_to_relative(region: List[int], desktop_size: List[int]) -> List[float]:
    """Converts an absolute-pixel [x1, y1, x2, y2] region into
    percentages (0-100) of desktop_size's own [width, height] -- the
    "pixels" -> "relative" direction of ImageRecognitionEvent's own
    region_mode. Returns the region unchanged (still whatever it was)
    if desktop_size is missing/degenerate (width or height <= 0) --
    that's a "can't convert, don't silently produce garbage" case, not
    something this should ever raise over."""
    if not region or len(region) != 4 or not desktop_size or len(desktop_size) != 2:
        return list(region)
    w, h = desktop_size
    if w <= 0 or h <= 0:
        return list(region)
    x1, y1, x2, y2 = region
    return [x1 / w * 100.0, y1 / h * 100.0, x2 / w * 100.0, y2 / h * 100.0]


def region_to_absolute(region: List[float], desktop_size: List[int]) -> List[int]:
    """The inverse of region_to_relative -- given a percentage region
    and the desktop_size to resolve it against (the CURRENT screen's
    size at playback time, not necessarily the one it was recorded
    at -- that's the entire point of region_mode == "relative"),
    returns absolute pixel [x1, y1, x2, y2] ints. Same degenerate-input
    fallback as region_to_relative (returns the input, best-effort
    rounded to int, rather than raising)."""
    if not region or len(region) != 4 or not desktop_size or len(desktop_size) != 2:
        return [int(round(v)) for v in region] if region else [0, 0, 0, 0]
    w, h = desktop_size
    if w <= 0 or h <= 0:
        return [int(round(v)) for v in region]
    x1, y1, x2, y2 = region
    return [int(round(x1 / 100.0 * w)), int(round(y1 / 100.0 * h)),
            int(round(x2 / 100.0 * w)), int(round(y2 / 100.0 * h))]


def resolve_event_region(evt) -> List[int]:
    """Returns `evt`'s own region as absolute pixels ready to use for
    a real search/comparison, regardless of which region_mode it was
    stored in -- "pixels" events (every task recorded before this
    feature existed, and any new one that didn't opt in) pass through
    unchanged; "relative" events get converted against the CURRENT
    screen's size (see overlay.py's _physical_screen_size), falling
    back to the region as-is if that can't be determined (better a
    possibly-stale absolute box than no box at all). Only
    ImageRecognitionEvent currently has region_mode -- any other event
    type (or one predating this field) is treated as "pixels", the
    same as its own actual default."""
    region = getattr(evt, "region", None) or [0, 0, 0, 0]
    if getattr(evt, "region_mode", "pixels") != "relative":
        return list(region)
    try:
        from . import overlay as _overlay
        current_size = _overlay._physical_screen_size()
    except Exception:
        current_size = None
    if current_size is None:
        return [int(round(v)) for v in region]
    return region_to_absolute(region, list(current_size))


def now_relative(start_time: float) -> float:
    return time.monotonic() - start_time
