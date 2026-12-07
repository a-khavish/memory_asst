// The actual documentation content for memory_asst --doc. One entry
// per section; `group` controls which nav header it's listed under.
// Loaded before doc.js, which builds the nav/switching from this
// array -- see that file's own comment.

const DOC_SECTIONS = [

// ============================================================
// GETTING STARTED
// ============================================================
{
  id: "overview",
  group: "Getting Started",
  title: "Overview",
  html: `
    <h1>What is memory_asst?</h1>
    <p class="doc-subtitle">Desktop automation you build by demonstrating it, not by writing code.</p>
    <p>
      memory_asst records real mouse clicks, keystrokes, and scrolling into a saved
      <strong>task</strong>, then replays that exact sequence back later &mdash; on your own
      machine, on a schedule, in a queue with other tasks, or triggered from outside the app
      entirely (see <a href="#cli">Command Line</a>).
    </p>
    <p>
      A task on its own is a straight line: step 1, step 2, step 3. Everything past that &mdash;
      finding a button that moved, reading text off the screen, branching on what you find,
      repeating a block of steps &mdash; is built on top of that same simple idea, one feature at
      a time. This documentation covers each of those in the same order you'd naturally reach
      for them.
    </p>
    <h2>The basic building blocks</h2>
    <ul>
      <li><strong>A step</strong> &mdash; one recorded action: a click, a keystroke, a scroll, a
        pause, or one of the more advanced step types covered later in these docs.</li>
      <li><strong>A task</strong> &mdash; an ordered list of steps, saved as a named file you can
        replay, edit, schedule, queue, export, or run from the command line.</li>
      <li><strong>Playback</strong> &mdash; runs a task's own steps back in order, timed to match
        (roughly) how it was originally recorded.</li>
    </ul>
    <div class="doc-callout doc-warn">
      <strong>On Linux, check your session first.</strong> If your desktop runs on
      <strong>Wayland</strong>, memory_asst cannot record or replay anything at all &mdash;
      Wayland deliberately stops any application from seeing input sent to other windows,
      which is exactly what this tool does. The app window still opens normally, so this is
      easy to mistake for a bug. Run <code>echo $XDG_SESSION_TYPE</code> in a terminal: if it
      says <code>wayland</code>, log in to an X11 session instead. Ubuntu 25.10 and 26.04 ship
      no X11 session, so there you need a desktop that still offers one (XFCE, MATE, Cinnamon,
      or KDE Plasma's X11 session). X11 sessions are unaffected.
    </div>
    <div class="doc-callout doc-tip">
      <strong>Where to go next:</strong> if this is your first time using the app, read
      <a href="#recording">Recording a Task</a> and <a href="#playing">Playing a Task</a> first
      &mdash; everything else in these docs builds on those two.
    </div>
  `,
},

// ============================================================
// CORE WORKFLOW
// ============================================================
{
  id: "recording",
  group: "Core Workflow",
  title: "Recording a Task",
  html: `
    <h1>Recording a Task</h1>
    <p>
      Recording captures your real mouse and keyboard activity between a start hotkey and a
      stop hotkey, and saves it as a task.
    </p>
    <img class="doc-img" src="doc-images/record-section.png" alt="The Record section" />
    <div class="doc-img-caption">The Record section, ready to start a new recording.</div>
    <h2>The basic flow</h2>
    <ol>
      <li>Open the <strong>Record</strong> section and give the task a name.</li>
      <li>Choose a <strong>Task priority</strong>.</li>
      <li>Optionally set a delay before recording starts, giving you time to switch to the
        window you actually want to record.</li>
      <li>Press the start hotkey (Ctrl+Alt+Shift+R by default &mdash; see
        <a href="#hotkeys">Hotkeys</a> to change it) and do whatever you want captured.</li>
      <li>Press the stop hotkey (Ctrl+Alt+Shift+T by default) when you're done.</li>
    </ol>
    <h2>Every field on this screen</h2>
    <table class="doc-table">
      <tr><th>Field</th><th>What it does</th></tr>
      <tr><td>Name of task</td><td>The task's saved name &mdash; required.</td></tr>
      <tr><td>Task priority</td><td>Extreme / High / Medium / Low. Only matters if this task
        ever competes with others in Queue or Schedule for the same time slot, or if you enable
        the interrupt option below on some other task &mdash; higher priority runs/interrupts
        first.</td></tr>
      <tr><td>Allow a higher-priority scheduled item to interrupt this task mid-run</td>
        <td>Off by default. If on, a higher-priority Queue/Schedule item becoming due while this
        task is running pauses it at its own next clean step (never mid-click or mid-keystroke),
        runs the other item to completion, then resumes this one. Whatever the interrupting task
        did to the screen is still there when this one resumes &mdash; only enable this for a
        task whose later steps can tolerate that.</td></tr>
      <tr><td>Delay before / after recording (seconds)</td><td>A countdown before recording
        starts (time to switch windows), and a pause after you stop before the recording is
        finalized.</td></tr>
      <tr><td>Record mouse events / keyboard events</td><td>Turn off either entirely if you only
        need the other. Each has its own sub-options: mouse movements and delays between clicks;
        delays during/between keyboard actions.</td></tr>
      <tr><td>Record other delays</td><td>Covers idle time not already covered by the two delay
        checkboxes above &mdash; most notably, time between finishing one Screen IR/OCR step and
        starting the next. Turn off if you tend to pause mid-recording (switching windows,
        thinking) and don't want that real elapsed time becoming an actual wait on every future
        playback.</td></tr>
      <tr><td>Include delay before/after recording in recording</td><td>Whether the two delay
        fields above are actually replayed as real waits during playback, or were just there to
        give you time to get ready and don't need to be repeated later.</td></tr>
      <tr><td>Screen record for debugging</td><td>Records a video of your screen alongside the
        task itself, viewable later from Edit Task &mdash; useful for seeing exactly what
        happened if a step doesn't behave the way you expected.</td></tr>
      <tr><td>Screen IR</td><td>Arms the Screen IR hotkey for this recording session &mdash; see
        <a href="#screen-ir">Screen IR &amp; OCR Text</a>.</td></tr>
    </table>
    <div class="doc-callout">
      <strong>Raw coordinates vs. Screen IR:</strong> an ordinary recorded click is a fixed pixel
      position. If the window moves, resizes, or the target shifts even slightly, that click can
      miss. For anything that needs to survive a changed screen, use
      <a href="#screen-ir">Screen IR</a> instead of (or in addition to) plain recording.
    </div>
  `,
},
{
  id: "playing",
  group: "Core Workflow",
  title: "Playing a Task",
  html: `
    <h1>Playing a Task</h1>
    <p>
      The Play section replays a saved task's own steps in order. You can run it once, a set
      number of times, watch a dry-run preview that highlights each step without actually
      pressing anything, or save it into a Queue for later.
    </p>
    <img class="doc-img" src="doc-images/play-section.png" alt="The Play section" />
    <div class="doc-img-caption">The Play section, with a task loaded.</div>
    <h2>Loading a task</h2>
    <p>
      Pick a task from the list at the top. Its own saved delays and settings appear as
      read-only fields once loaded (Name, Delay before/after recording) &mdash; to change those,
      edit the task itself in <a href="#editing">Edit Task</a> instead.
    </p>
    <h2>Every button</h2>
    <table class="doc-table">
      <tr><th>Button / field</th><th>What it does</th></tr>
      <tr><td>Number of times to perform the task</td><td>Runs the whole task back to back this
        many times in a row.</td></tr>
      <tr><td>PLAY</td><td>Starts a real run &mdash; actual mouse/keyboard control.</td></tr>
      <tr><td>STOP</td><td>Ends the run immediately, wherever it currently is.</td></tr>
      <tr><td>PAUSE / RESUME</td><td>Pauses at the next clean step (never mid-click or
        mid-keystroke) and resumes from exactly there.</td></tr>
      <tr><td>PREVIEW</td><td>A dry run &mdash; steps through the task showing what each step
        would do (including which conditional branch or loop iteration runs) without moving the
        mouse or pressing anything for real. Useful for confirming a task with conditions or
        loops still makes sense before running it live.</td></tr>
      <tr><td>SAVE TO QUEUE</td><td>Adds this task to a Queue instead of running it now &mdash;
        see <a href="#queue-schedule">Queue &amp; Scheduling</a>.</td></tr>
    </table>
    <h2>Playback tuning</h2>
    <p>These settings apply to Play, Queue, and Preview alike &mdash; click SAVE SETTINGS for a
      change to take effect on the next run.</p>
    <table class="doc-table">
      <tr><th>Setting</th><th>What it does</th></tr>
      <tr><td>Click delay (ms)</td><td>A short pause added after every click, before the next
        action -- gives a slow-to-respond app time to actually register the click.</td></tr>
      <tr><td>Playback speed</td><td>A multiplier on the recorded timing; 2&times; plays twice
        as fast, 0.5&times; plays at half speed.</td></tr>
      <tr><td>Pause if the recorded window isn't focused</td><td>Stops playback from clicking
        into the wrong window if focus shifted somewhere else since the run started.</td></tr>
      <tr><td>Restore window position/size before replaying</td><td>Moves/resizes the target
        window back to where it was when this task was recorded, before the first step
        runs.</td></tr>
    </table>
    <div class="doc-callout doc-warn">
      <strong>Playback takes over your mouse and keyboard.</strong> Don't use your computer for
      anything else while a real (non-preview) run is in progress &mdash; moving the mouse or
      typing yourself can interfere with a running task.
    </div>
  `,
},
{
  id: "editing",
  group: "Core Workflow",
  title: "Editing a Task",
  html: `
    <h1>Editing a Task</h1>
    <p>
      Edit Task shows every step in a recorded task as a plain, top-to-bottom list. From here
      you can rename the task, reorder steps, delete steps, and insert new ones &mdash; special
      actions, waits, Screen IR/OCR/Capture Text steps, conditional blocks, and loops all get
      inserted the same basic way: pick a position, fill in the form for what you want, insert.
    </p>
    <img class="doc-img" src="doc-images/edit-task-step-list.png"
         alt="The Edit Task step list, with a conditional block and a loop" />
    <div class="doc-img-caption">
      A task's own step list, showing a conditional block (orange) containing a loop (blue) --
      indentation shows the nesting.
    </div>
    <h2>Editing a step's own fields</h2>
    <p>
      Most steps show a few plain, editable fields right below their own description --
      <strong>Wait before (s)</strong> on nearly every step, plus whatever's specific to that
      step type: X/Y for a click, start/end X/Y for a drag, Duration (ms) for a Wait step.
      Changes take effect once you SAVE, same as every other edit here.
    </p>
    <p>
      A click or key-press step also has a <strong>Repeat</strong> field -- 0 (the default) is
      an ordinary single click/keypress; entering a number repeats the whole thing that many
      ADDITIONAL times, back to back, so "3" means 4 in total. Useful for something like a
      "load more" button you'd otherwise click several separate times, or a key that needs
      pressing repeatedly (paging down several screens, for instance).
    </p>
    <img class="doc-img" src="doc-images/click-repeat-field.png"
         alt="A click step with its own Repeat field set to 2, showing 3 clicks in total" />
    <div class="doc-img-caption">
      Repeat set to 2 on this click -- the step's own description confirms 3 clicks in total.
    </div>
    <img class="doc-img" src="doc-images/key-repeat-field.png"
         alt="A key-press step with its own Repeat field set to 2, showing 3 presses in total" />
    <div class="doc-img-caption">
      The same field on a key press -- Repeat set to 2 here presses Enter 3 times in total.
    </div>
    <h2>Moving and deleting steps</h2>
    <p>
      Most steps move and delete individually. A few step types are grouped and move/delete as
      a unit instead, because splitting them apart would leave something broken:
    </p>
    <ul>
      <li>A Screen IR/OCR/Capture Text step and its own paired wait-before/wait-after steps
        always travel together.</li>
      <li>An <code>IF</code> or <code>END IF</code> marker always deletes the <em>whole</em>
        conditional block with it. An <code>ELSE IF</code> or <code>ELSE</code> branch deletes
        just that one branch, leaving the rest of the block intact. Moving any part of a
        conditional block always moves the whole thing.</li>
      <li>Same rules for loops: a <code>REPEAT</code>/<code>END REPEAT</code> pair always
        deletes or moves together, as a whole loop.</li>
    </ul>
    <p>
      Steps belonging to a conditional block or loop are visually indented under their own
      <code>IF</code>/<code>REPEAT</code> marker, so nesting is visible at a glance in the list
      itself.
    </p>
    <h2>Inserting a new step</h2>
    <p>
      Every "Insert..." section in Edit Task works the same way: choose the <strong>Insert
      position</strong> dropdown near the top of the page (this applies to whichever insert
      button you click next), fill in that step type's own form, then click its own INSERT
      button. The Conditional logic and Loops forms are shown together below the position
      picker:
    </p>
    <img class="doc-img" src="doc-images/edit-task-conditional-form.png"
         alt="The conditional logic and loop insertion forms" />
    <div class="doc-img-caption">
      Both forms sit one after another in Edit Task -- pick a position once above, then use
      whichever form matches what you're inserting.
    </div>
    <h2>Visual overview</h2>
    <p>
      The <strong>View as flowchart</strong> button (near the top of Edit Task) generates a
      read-only diagram of the task's own conditional and loop structure &mdash; branches shown
      side by side, loops as their own bordered box. It's regenerated from your actual steps
      every time you open it, not a separate thing you edit directly.
    </p>
    <img class="doc-img" src="doc-images/edit-task-flowchart.png"
         alt="The flowchart overview of a task with nested conditionals and a loop" />
    <div class="doc-img-caption">
      The same task's own flowchart -- the loop (blue) sits inside the IF branch (orange),
      matching the step list's own nesting exactly.
    </div>
  `,
},

// ============================================================
// ADVANCED FEATURES
// ============================================================
{
  id: "screen-ir",
  group: "Advanced Features",
  title: "Screen IR & OCR Text",
  html: `
    <h1>Screen IR &amp; OCR Text</h1>
    <p>
      An ordinary recorded click is a fixed pixel position &mdash; if the target moves, the
      window resizes, or the screen looks even slightly different at playback time, it can miss.
      Screen IR ("image recognition") finds a target by what it <em>looks like</em> instead, so
      playback still works if its position changed. OCR Text does the same thing, but by
      matching the actual <em>text</em> on screen rather than its appearance.
    </p>
    <h2>How it works</h2>
    <ol>
      <li>Trigger the Screen IR hotkey (from Record, live, or from Edit Task's own "Insert Screen
        IR" button). The screen freezes.</li>
      <li>Perform a fallback action &mdash; what to do at the raw, fixed position if the real
        target can't be found later. This is your safety net.</li>
      <li>Select the region containing your actual target.</li>
      <li>Choose how to recognize it: by appearance, by text, or (see
        <a href="#variables">Variables</a>) read its text into a variable instead of matching
        anything at all.</li>
      <li>Perform the real action(s) you want to happen when the target <em>is</em> found.</li>
      <li>Configure what happens on found vs. not-found, and any delay before/after.</li>
    </ol>
    <div class="doc-callout">
      <strong>Fallback matters.</strong> Every Screen IR/OCR step has both a "found" path (its
      real action, at the live matched position) and a fallback (the raw recorded position, used
      if matching fails). This is what makes the step resilient rather than just another way to
      fail outright.
    </div>
    <h2>What happens next: found / not found</h2>
    <p>
      Every step configures these two independently -- what the step does when the target is
      found, and separately what it does when it isn't:
    </p>
    <table class="doc-table">
      <tr><th>Choice</th><th>Meaning</th></tr>
      <tr><td>Continue normally</td><td>Found: perform the real action(s) you registered.
        Not found: fall back to the raw, fixed-position action(s) instead.</td></tr>
      <tr><td>Click the static location instead</td><td>Ignore the match outcome and always use
        the fixed fallback position.</td></tr>
      <tr><td>Skip (do nothing)</td><td>Move on to the next step without acting at all.</td></tr>
      <tr><td>Stop the task (mark as failed)</td><td>Ends the whole task run here, recorded as a
        failure.</td></tr>
      <tr><td>Stop the task (mark as done)</td><td>Ends the whole task run here, recorded as a
        success -- useful for a step whose real purpose is just checking whether something is
        already in the state you want.</td></tr>
    </table>
    <h2>Fine-tuning a step</h2>
    <img class="doc-img" src="doc-images/screen-ir-outcome-form.png"
         alt="The Screen IR outcome and matching-tuning form" />
    <div class="doc-img-caption">
      Timeout, confidence, and matching-tolerance options -- all optional overrides on top of
      this recording's own defaults.
    </div>
    <table class="doc-table">
      <tr><th>Setting</th><th>What it does</th></tr>
      <tr><td>Search timeout (ms)</td><td>How long to keep looking before treating it as "not
        found".</td></tr>
      <tr><td>Match confidence (0.10&ndash;1.00)</td><td>How close a match needs to be. Lower
        catches more variation but risks false matches; a "Test now" button suggests a value
        based on what actually matched.</td></tr>
      <tr><td>Poll interval (ms)</td><td>How often to re-check the screen while searching.</td></tr>
      <tr><td>Match using grayscale</td><td>Ignores color, comparing shape/contrast only --
        useful if lighting or a display's own color calibration can shift, at the cost of
        potentially confusing differently-colored elements that share the same shape.</td></tr>
      <tr><td>Also try alternate display-scale factors</td><td>Only useful if the recording and
        playback machines use genuinely different display-scale settings (e.g. 125% vs 150%) --
        slower and slightly more prone to false matches, worth leaving off otherwise.</td></tr>
      <tr><td>Also try slight rotation</td><td>For a genuinely tilted monitor or capture setup --
        rarely needed.</td></tr>
      <tr><td>Look for more than one match</td><td>Off by default (act on the single best match).
        On: target one specific numbered occurrence, or run the action on
        <em>every</em> occurrence found, re-checking the screen fresh after each one -- e.g.
        deleting every row in a list.</td></tr>
    </table>
    <h2>Remembering a known location</h2>
    <p>
      Every ordinary Screen IR search scans the <em>entire</em> screen from scratch, every time
      -- accurate, but not the fastest option when an element genuinely tends to stay put.
      Three checkboxes, image matching only (not OCR text), stack on top of each other to let a
      step remember where it actually was, check there first, and even carry that forward into
      future runs:
    </p>
    <img class="doc-img" src="doc-images/remember-location-all-three-checkboxes.png"
         alt="All three location checkboxes checked, each nested under the one above it" />
    <div class="doc-img-caption">All three checked -- each one only appears once the checkbox above it is on.</div>
    <table class="doc-table">
      <tr><th>Checkbox</th><th>What it does</th></tr>
      <tr><td>Remember this item's position and check there first</td><td>Off by default. When
        on, playback tries a small search right around the recorded position BEFORE searching
        the whole screen. If found there, done -- meaningfully faster than a full-screen search,
        and less likely to accidentally match a similar-looking element elsewhere, since that
        narrowed search never even looks there first. If it's <em>not</em> found in that
        narrowed spot, the full search still runs exactly as it always has -- this checkbox only
        changes what's tried first, never what happens on a miss.</td></tr>
      <tr><td>Automatically update the remembered position when it moves</td><td>Off by default,
        and only appears once the checkbox above is on. When on, a successful full-screen search
        (the item wasn't in the remembered spot, but was found elsewhere) updates the remembered
        position for next time, so the step adapts as the element genuinely drifts across
        separate passes.</td></tr>
      <tr><td>Save a learned position to this task file, so it survives future runs too</td>
        <td>Off by default, and only appears once BOTH checkboxes above are on. Without this, a
        learned position only lasts for the current run -- useful within a loop, but a brand new,
        separate run always starts back from the original recorded position again. Turning this
        on re-saves the task's own file, at the end of a run that actually learned something new,
        so a future run also starts from the learned spot.</td></tr>
    </table>
    <div class="doc-callout">
      <strong>Why these are three separate checkboxes, not one.</strong> Each one trades a bit
      more caution for a bit more adaptiveness than the one above it. The first alone still gets
      the full speed benefit, but always tries the ORIGINAL recorded position -- safest, since a
      full-screen match landing on a similar-looking element by mistake can never redirect future
      searches at all. The second lets that same kind of match update where THIS run looks next,
      worth it for something that genuinely drifts between passes. The third goes one step
      further and writes that learned position back to disk, so it's not just this run that
      benefits -- worth it for a position that's expected to stay changed permanently (a window
      that got resized or moved and will likely stay that way), since a bad match here means
      every future run starts from the wrong spot too, not just the current one.
    </div>
    <div class="doc-callout">
      <strong>Works everywhere a task actually plays.</strong> The third checkbox re-saves a
      learned position whether the task is played from the command line
      (<code>memory_asst play</code> -- see <a href="#cli">Command Line</a>), the app's own Play
      section, Queue, or Schedule -- every real playback path checks for and saves a genuinely
      changed position the same way.
    </div>
  `,
},
{
  id: "variables",
  group: "Advanced Features",
  title: "Variables & Capture Text",
  html: `
    <h1>Variables &amp; Capture Text</h1>
    <p>
      A <strong>Capture Text</strong> step reads whatever text is currently in a region of the
      screen (via OCR) and stores it under a name you choose. Anywhere else in the same task,
      typing <code>{{name}}</code> into a text field substitutes in that real, captured value at
      playback time.
    </p>
    <h2>Creating one</h2>
    <p>
      A Capture Text step is one of the options inside the Screen IR wizard (triggered the same
      way as any Screen IR step -- see <a href="#screen-ir">Screen IR &amp; OCR Text</a>): after
      selecting a region, choose <strong>"Read text into a variable"</strong> instead of
      matching by appearance or text, then name the variable.
    </p>
    <img class="doc-img" src="doc-images/capture-text-form.png"
         alt="The Capture Text variable-naming form" />
    <div class="doc-img-caption">
      The last step of creating a Capture Text step -- naming the variable. Letters, digits,
      and underscores only.
    </div>
    <h2>A simple example</h2>
    <p>
      A task reads a price off screen into a variable called <code>price</code>, then types
      <code>{{price}}</code> into a spreadsheet field elsewhere in the same task &mdash; the
      spreadsheet ends up with whatever the actual price was, not a fixed recorded number.
    </p>
    <h2>Where variables come from</h2>
    <ul>
      <li><strong>Captured live</strong> during playback, via a Capture Text step.</li>
      <li><strong>Seeded from outside</strong> the app entirely, via the command line's own
        <code>--var</code> flag &mdash; see <a href="#cli">Command Line</a>. This is how another
        program can hand a value <em>into</em> a task run.</li>
    </ul>
    <div class="doc-callout">
      <strong>An unset variable is just an empty string.</strong> Referencing
      <code>{{name}}</code> before it's ever been captured or seeded doesn't error &mdash; it
      just substitutes to nothing. Keep this in mind when a typed field comes out unexpectedly
      blank.
    </div>
    <div class="doc-callout doc-warn">
      <strong>Capture Text reads pixels, not real text.</strong> It's OCR, not a true "read the
      field's actual value" &mdash; it works well for clean, clearly rendered text, but a blurry
      capture, an unusual font, or partially cut-off text can trip it up in a way copying real
      text (Ctrl+C on the real field) never would.
    </div>
  `,
},
{
  id: "conditionals",
  group: "Advanced Features",
  title: "Conditional Logic (IF / ELSE IF / ELSE)",
  html: `
    <h1>Conditional Logic</h1>
    <p>
      A conditional block runs a different set of steps depending on whether a condition is
      true when playback reaches it &mdash; found/not-found from the last Screen IR/OCR search,
      or a comparison against a <a href="#variables">captured variable</a>.
    </p>
    <h2>A simple example</h2>
    <pre><code>IF the last Screen IR/OCR search found its target:
    Click "Continue"
ELSE:
    Take a screenshot and stop</code></pre>
    <h2>Building one</h2>
    <p>
      In Edit Task, pick an insert position, then use the <strong>Conditional logic</strong>
      section: choose "Start a new IF block" and its condition to create an empty
      <code>IF...END IF</code> pair, then insert ordinary steps at a position between the two
      markers &mdash; that position <em>is</em> inside the block, there's no separate "insert
      into a branch" step. Use "Add ELSE IF / ELSE to an existing IF block" afterward to add more
      branches, one at a time, always stacking at the end of the chain.
    </p>
    <img class="doc-img" src="doc-images/conditional-form-only.png"
         alt="The conditional logic form, filled in with a variable comparison" />
    <div class="doc-img-caption">
      Starting a new IF block that compares a captured variable named <code>status</code>.
    </div>
    <h2>Condition types</h2>
    <table class="doc-table">
      <tr><th>Condition</th><th>Checks</th></tr>
      <tr><td>Last search found / not found</td><td>The most recently run Screen IR/OCR step's own outcome</td></tr>
      <tr><td>Compare a variable</td><td>A captured variable against text you type in, or another variable</td></tr>
    </table>
    <p>
      Comparison operators: equals, does not equal, contains, does not contain, greater than,
      less than, greater/less than or equal to. The numeric operators understand common
      formatting &mdash; a captured <code>"$1,234.56"</code> compares correctly as a number, not
      as text.
    </p>
    <h2>Nesting</h2>
    <p>
      Conditionals nest arbitrarily deep &mdash; an <code>IF</code> inside another
      <code>IF</code>'s own branch, as many levels as you actually need. The step list indents
      nested content so the structure is visible at a glance, and the flowchart overview (see
      <a href="#editing">Editing a Task</a>) shows the same nesting visually.
    </p>
  `,
},
{
  id: "loops",
  group: "Advanced Features",
  title: "Loops (REPEAT)",
  html: `
    <h1>Loops</h1>
    <p>
      A loop repeats the steps inside it multiple times &mdash; a fixed number of times, for as
      long as a condition stays true, or once per item in a list.
    </p>
    <img class="doc-img" src="doc-images/loop-for-each-form.png" alt="The loop insertion form, with For each item in a list selected" />
    <div class="doc-img-caption">The loop insertion form -- "For each item in a list" selected.</div>
    <h2>Repeat types</h2>
    <ul>
      <li><strong>A fixed number of times</strong> &mdash; runs the body exactly that many
        times, then continues.</li>
      <li><strong>While a condition stays true</strong> &mdash; re-checks the SAME kind of
        condition conditionals use (found/not-found, or a variable comparison), every single
        pass, including before the very first one. A condition that's false from the start
        never runs the body at all.</li>
      <li><strong>For each item in a list</strong> &mdash; runs once per item in a list
        variable, in order, stopping once the list is exhausted. See
        <a href="#variables">Variables &amp; Capture Text</a> for how a list variable gets
        seeded in the first place -- there's no step in this app that builds one from what it
        reads on screen, so a list always comes from outside: the command line's own
        <code>--var-list</code> flag.</li>
    </ul>
    <div class="doc-callout doc-tip">
      <strong>Retry-until-found is a real pattern.</strong> "While the last search did NOT find
      its target, keep trying" is a legitimate, common use of a while-loop &mdash; e.g. clicking
      refresh until something finally appears.
    </div>
    <h2>For each item in a list</h2>
    <p>
      Two names to fill in: the <strong>list variable</strong> being iterated (e.g.
      <code>files</code>, seeded from outside as <code>a.txt, b.txt, c.txt</code>), and what to
      call <strong>each item</strong> while the body runs (e.g. <code>file</code>) &mdash; the
      body then references <code>{{file}}</code> like any other variable, and it holds a
      different value each pass.
    </p>
    <pre><code>memory_asst play process_files --var-list files=a.txt,b.txt,c.txt</code></pre>
    <p>
      An empty list, or a list variable that was never seeded at all, runs the loop's own body
      zero times &mdash; not an error, just nothing to do.
    </p>
    <h2>Tracking which pass you're on</h2>
    <p>
      Every repeat type has an optional <strong>"Track pass number as"</strong> field &mdash;
      fill in a name (e.g. <code>i</code>) and the loop's own body can reference
      <code>{{i}}</code> to know "this is pass 1, 2, 3&hellip;" (1-based, not 0-based). Useful
      for clicking a slightly different position each pass, or just recording which pass
      produced a given screenshot/log entry. Combine it with a "for each" loop's own item name
      to get both at once &mdash; e.g. <code>{{i}}: {{file}}</code> reads as "1: a.txt", "2:
      b.txt", and so on.
    </p>
    <h2>Safety limit</h2>
    <p>
      Every loop has a max-iterations safety cap (1000 by default), enforced regardless of
      repeat type. If a while-loop's own condition somehow never becomes false &mdash; most
      often because nothing inside the loop actually updates the variable it depends on &mdash;
      the loop stops automatically once it hits this limit instead of running forever.
    </p>
    <h2>Nesting</h2>
    <p>
      A loop can contain a conditional block, a conditional block can contain a loop, and loops
      can nest inside other loops, mixing repeat types freely &mdash; a nested loop's own
      iteration count (and its own pass-number variable, and its own "for each" position)
      resets fresh every time its parent loop repeats it, so it always runs its full course on
      every single outer pass, not just the first one.
    </p>
  `,
},

// ============================================================
// AUTOMATION
// ============================================================
{
  id: "queue-schedule",
  group: "Automation",
  title: "Queue & Scheduling",
  html: `
    <h1>Queue &amp; Scheduling</h1>
    <h2>Queue</h2>
    <p>
      Runs a set of tasks back to back, one after another, in priority order (see each task's
      own Task priority, set when recording or editing it). Build a queue from the Play
      section's own SAVE TO QUEUE button, or by selecting tasks directly here.
    </p>
    <img class="doc-img" src="doc-images/queue-section.png" alt="The Queue section" />
    <div class="doc-img-caption">The Queue section.</div>
    <table class="doc-table">
      <tr><th>Button</th><th>What it does</th></tr>
      <tr><td>Change task order</td><td>Type two positions and SAVE to swap those two tasks'
        own place in the queue.</td></tr>
      <tr><td>DELETE TASKS</td><td>Removes the checked tasks from this queue.</td></tr>
      <tr><td>PLAY TASKS</td><td>Runs the whole queue from the top.</td></tr>
      <tr><td>STOP TASKS</td><td>Ends the run immediately.</td></tr>
      <tr><td>PAUSE / RESUME</td><td>Pauses at the current task's own next clean step.</td></tr>
      <tr><td>PREV / SKIP</td><td>Jumps backward or forward to the previous/next task in the
        queue without waiting for the current one to finish.</td></tr>
    </table>
    <h2>Schedule</h2>
    <p>
      Runs one or more tasks or queues at a specific date/time, optionally recurring
      afterward. You'll need to select at least one task or queue, then set a start day and
      time; a stop day/time and recurrence rule are both optional.
    </p>
    <img class="doc-img" src="doc-images/schedule-section.png" alt="The Schedule section" />
    <div class="doc-img-caption">The Schedule section.</div>
    <div class="doc-callout">
      <strong>Interrupt behavior:</strong> a task can optionally allow a higher-priority
      scheduled item to interrupt it mid-run. It pauses at its own next clean step (never
      mid-click or mid-keystroke), the higher-priority item runs to completion, then the
      original resumes. The real risk: whatever the interrupting task does to the screen (moving
      windows, changing focus) is still there when the paused task resumes &mdash; only enable
      this for tasks whose later steps can tolerate that.
    </div>
  `,
},
{
  id: "cli",
  group: "Automation",
  title: "Command Line",
  html: `
    <h1>Command Line</h1>
    <p>
      Beyond the GUI, memory_asst can be called directly from a terminal, a script, or another
      program &mdash; useful for triggering a specific task from outside the app entirely (a
      personal assistant, a scheduled job runner, another automation tool).
    </p>
    <h2>Playing a task</h2>
    <pre><code>memory_asst play my_task
memory_asst play my_task --times 3 --delay 5
memory_asst play my_task --speed 2</code></pre>
    <h2>Passing values in</h2>
    <p>
      <code>--var name=value</code> seeds a <a href="#variables">variable</a> before playback
      starts &mdash; repeat the flag for multiple variables. The task's own
      <code>{{name}}</code> placeholders pick up whatever was passed in, exactly like a captured
      value.
    </p>
    <pre><code>memory_asst play search_youtube --var search_term="cats"</code></pre>
    <h2>Getting values back out</h2>
    <p>
      <code>--output-json</code> prints the run's final variables &mdash; seeded values plus
      anything a Capture Text step read off screen along the way &mdash; as one JSON object on
      stdout, after the normal per-run summary lines. This is how an external caller gets an
      actual answer back, not just a "did it run" confirmation.
    </p>
    <pre><code>memory_asst play check_price --var product="widget" --output-json
# ... normal run summary ...
{"product": "widget", "price": "$19.99"}</code></pre>
    <h2>Remembering where an element was found</h2>
    <p>
      If a task has a Screen IR step with <strong>"Save a learned position to this task
      file"</strong> checked (see <a href="#screen-ir">Screen IR &amp; OCR Text</a>), playing it
      via <code>memory_asst play</code> automatically re-saves the task file whenever that run
      actually learns a new position -- no extra flag needed. A run that doesn't learn anything
      new never touches the file.
    </p>
    <h2>Declaring required inputs</h2>
    <p>
      A task can declare which variables it expects (set from Edit Task). If you try to play it
      from the command line without providing one, the CLI refuses up front with a clear error
      naming exactly what's missing, instead of silently running with an empty value where a
      real one was expected.
    </p>
    <h2>Other commands</h2>
    <table class="doc-table">
      <tr><th>Command</th><th>What it does</th></tr>
      <tr><td><code>memory_asst --help</code> (or <code>-h</code>, or no arguments at all)</td>
        <td>Shows a colored overview of every command -- the fastest way to remember the exact
        flag names above without coming back to this page.</td></tr>
      <tr><td><code>memory_asst --launch</code> (or <code>-l</code>)</td><td>Opens the main GUI
        (the default way to use the app).</td></tr>
      <tr><td><code>memory_asst --doc</code></td><td>Opens this documentation window.</td></tr>
    </table>
    <div class="doc-callout">
      <strong>Colors, when it makes sense to show them.</strong> The overview screen only uses
      color on a real, color-capable terminal -- piping the output to a file or another program
      gets clean, plain text automatically. Respects the <code>NO_COLOR</code> environment
      variable too, if you'd rather always see plain text.
    </div>
    <h2>record &mdash; record a new task from the terminal, no GUI</h2>
    <pre><code>memory_asst record my_task
memory_asst record my_task --rename false
memory_asst record my_task --no-sound</code></pre>
    <p>Starts with <code>Ctrl+Alt+Shift+R</code>, stops with <code>Ctrl+Alt+Shift+T</code>.</p>
    <table class="doc-table">
      <tr><th>Flag</th><th>What it does</th></tr>
      <tr><td><code>filename</code> (required)</td><td>Output task name -- <code>.json</code>
        added automatically.</td></tr>
      <tr><td><code>-r, --rename true|false</code></td><td>Interactively review/rename steps
        after recording (default: true).</td></tr>
      <tr><td><code>--no-sound</code></td><td>Disables the start/stop sound effects.</td></tr>
      <tr><td><code>--native</code></td><td>Windows only: uses native Raw Input capture for real
        drag-path fidelity instead of pynput, falling back to pynput automatically if not
        built.</td></tr>
    </table>
    <h2>describe &mdash; print a task's own human-readable steps</h2>
    <pre><code>memory_asst describe my_task
memory_asst describe my_task --update</code></pre>
    <table class="doc-table">
      <tr><th>Flag</th><th>What it does</th></tr>
      <tr><td><code>path</code> (required)</td><td>Task file -- extension optional.</td></tr>
      <tr><td><code>-u, --update</code></td><td>Interactively review/rename steps (same prompts
        as after recording) and save the changes.</td></tr>
    </table>
    <h2>play &mdash; replay a recorded task</h2>
    <pre><code>memory_asst play my_task
memory_asst play my_task --times 3 --delay 5
memory_asst play my_task --speed 2
memory_asst play search_youtube --var search_term="cats"
memory_asst play check_price --var product="widget" --output-json</code></pre>
    <table class="doc-table">
      <tr><th>Flag</th><th>What it does</th></tr>
      <tr><td><code>path</code> (required)</td><td>Task file -- extension optional.</td></tr>
      <tr><td><code>--times N</code></td><td>Number of times to replay (default: 1).</td></tr>
      <tr><td><code>--delay N</code></td><td>Seconds to wait between repeats (default: 0).</td></tr>
      <tr><td><code>--speed N</code></td><td>Playback speed multiplier -- 2 = twice as fast, 0.5
        = half speed (default: 1.0).</td></tr>
      <tr><td><code>--var NAME=VALUE</code></td><td>Seeds a <a href="#variables">variable</a>
        before playback starts -- repeatable for multiple variables. The task's own
        <code>{{name}}</code> placeholders pick up whatever was passed in, exactly like a
        captured value. The SAME seeded values are used for every repetition when
        <code>--times</code> &gt; 1, not carried over from one repetition's own end state into
        the next.</td></tr>
      <tr><td><code>--output-json</code></td><td>After playback, prints the run's own final
        variables (seeded values plus anything a Capture Text step read off screen along the
        way) as one JSON object on stdout, after the normal per-run summary lines -- this is how
        an external caller gets an actual answer back, not just a "did it run" confirmation.
        With <code>--times</code> &gt; 1, this is the LAST repetition's own final
        variables.</td></tr>
    </table>
    <pre><code># ... normal run summary ...
{"product": "widget", "price": "$19.99"}</code></pre>
    <div class="doc-callout">
      <strong>Declaring required inputs.</strong> A task can declare which variables it expects
      (set from Edit Task). If you try to play it from the command line without providing one,
      the CLI refuses up front with a clear error naming exactly what's missing, instead of
      silently running with an empty value where a real one was expected.
    </div>
    <h2>schedule &mdash; schedule recurring playback via cron</h2>
    <pre><code>memory_asst schedule my_task --cron "0 9 * * MON-FRI"
memory_asst schedule my_task --cron "0 9 * * MON-FRI" --times 2 --delay 3</code></pre>
    <table class="doc-table">
      <tr><th>Flag</th><th>What it does</th></tr>
      <tr><td><code>path</code> (required)</td><td>Task file -- extension optional.</td></tr>
      <tr><td><code>--cron "..."</code> (required)</td><td>A cron expression, e.g.
        <code>"0 9 * * MON-FRI"</code> for 9am on weekdays.</td></tr>
      <tr><td><code>--times N</code></td><td>Number of replays per trigger (default: 1).</td></tr>
      <tr><td><code>--delay N</code></td><td>Seconds between repeats within one trigger (default:
        0).</td></tr>
    </table>
    <div class="doc-callout">
      <strong>Runs in the foreground.</strong> Unlike <code>play</code>, this command doesn't
      exit after scheduling -- it stays running, waiting for the next trigger, until you press
      Ctrl+C.
    </div>
    <h2>hkstart / hkstop &mdash; view or change the record hotkeys</h2>
    <pre><code>memory_asst hkstart
memory_asst hkstart --update
memory_asst hkstart --reset
memory_asst hkstop --update</code></pre>
    <table class="doc-table">
      <tr><th>Flag</th><th>What it does</th></tr>
      <tr><td><code>-u, --update</code></td><td>Shows available hotkeys and lets you choose a
        new one.</td></tr>
      <tr><td><code>-d, --reset</code></td><td>Resets that hotkey back to its default.</td></tr>
    </table>
    <div class="doc-callout">
      <strong>No GUI needed.</strong> Every command on this page runs headless &mdash; none of
      them require a display, a working audio device, or the main app to already be open.
    </div>
  `,
},

// ============================================================
// DATA
// ============================================================
{
  id: "hotkeys",
  group: "Automation",
  title: "Hotkeys",
  html: `
    <h1>Hotkeys</h1>
    <p>
      Global keyboard shortcuts that work anywhere on your desktop, not just while this app's
      own window is focused -- how you actually start/stop recording, playing, and everything
      else without switching back to the app first.
    </p>
    <img class="doc-img" src="doc-images/hotkeys-section.png" alt="The Customize Hotkeys section" />
    <div class="doc-img-caption">The Customize Hotkeys section.</div>
    <h2>Every customizable hotkey</h2>
    <table class="doc-table">
      <tr><th>Action</th><th>Default</th></tr>
      <tr><td>Record &mdash; start/stop</td><td><code>Ctrl+Alt+Shift+R</code></td></tr>
      <tr><td>Cancel (recording)</td><td><code>Ctrl+Alt+Shift+C</code></td></tr>
      <tr><td>Pause/Resume (recording)</td><td><code>Ctrl+Alt+Shift+B</code></td></tr>
      <tr><td>Play &mdash; start/stop</td><td><code>Ctrl+Alt+Shift+P</code></td></tr>
      <tr><td>Pause/Resume (Play section)</td><td><code>Ctrl+Alt+Shift+A</code></td></tr>
      <tr><td>Save to Queue</td><td><code>Ctrl+Alt+Shift+V</code></td></tr>
      <tr><td>Play Tasks (Queue section) &mdash; start/stop</td><td><code>Ctrl+Alt+Shift+U</code></td></tr>
      <tr><td>Pause/Resume (Queue section)</td><td><code>Ctrl+Alt+Shift+Z</code></td></tr>
      <tr><td>Save Queue</td><td><code>Ctrl+Alt+Shift+Q</code></td></tr>
      <tr><td>Skip (Queue section)</td><td><code>Ctrl+Alt+Shift+K</code></td></tr>
      <tr><td>Previous (Queue section)</td><td><code>Ctrl+Alt+Shift+J</code></td></tr>
      <tr><td>Record Mouse/Keyboard Events &mdash; start/stop</td><td><code>F5</code></td></tr>
      <tr><td>Record Mouse/Keyboard Events &mdash; cancel</td><td>&mdash;</td></tr>
      <tr><td>Screen IR &mdash; start/stop/cancel</td><td>&mdash; (set during Recording setup)</td></tr>
    </table>
    <h2>Changing a hotkey</h2>
    <p>
      Type the new combination directly into its field, using <code>+</code> between each key
      (e.g. <code>Ctrl+Alt+Shift+R</code>). Every combination needs at least one modifier key
      (Ctrl/Alt/Shift) plus exactly one final key -- a bare letter with no modifier isn't
      accepted, to avoid accidentally hijacking ordinary typing.
    </p>
    <table class="doc-table">
      <tr><th>Button</th><th>What it does</th></tr>
      <tr><td>SAVE</td><td>Commits whatever combinations are currently typed into the fields.</td></tr>
      <tr><td>CANCEL</td><td>Discards unsaved changes, reverting every field to its last saved value.</td></tr>
      <tr><td>RESET ALL TO DEFAULTS</td><td>Wipes every hotkey on this screen back to its original default, immediately.</td></tr>
    </table>
    <div class="doc-callout doc-warn">
      <strong>Local desktop only.</strong> Global hotkeys control this computer's own keyboard,
      so they only work in the local desktop app -- they're not available over Network API or
      Public Access, and don't apply to a remote/web session at all.
    </div>
  `,
},
{
  id: "remote-access",
  group: "Automation",
  title: "Remote Access (Expose API)",
  html: `
    <h1>Remote Access (Expose API)</h1>
    <p>
      By default, memory_asst only runs on the computer it's installed on. Expose API lets you
      reach it from elsewhere -- your phone, another device on your network, or (optionally)
      the internet -- through the same interface you're using right now.
    </p>
    <img class="doc-img" src="doc-images/expose-api-section.png" alt="The Expose API section" />
    <div class="doc-img-caption">The Expose API section.</div>
    <h2>Network API</h2>
    <p>
      When checked and saved, this app becomes reachable from any device on the same local
      network at the address shown once saved. You'll still need to log in from that device --
      turning this on doesn't skip authentication.
    </p>
    <div class="doc-callout doc-warn">
      <strong>Plain HTTP.</strong> Login and every request travel over plain HTTP on your own
      network, not HTTPS -- only enable this on a network you actually trust.
    </div>
    <h2>Options visibility for network users</h2>
    <p>
      Every other section in this app (Record, Play, Schedule, ...) has its own checkbox here
      controlling whether someone connecting through Network API can see and use it. A checked
      section stays <strong>private</strong> to this computer; unchecked sections become visible
      to network users. Expose API's own settings always stay private and can't be changed
      remotely, no matter what -- a remote device can never grant itself more access than you
      gave it.
    </p>
    <p>
      Record defaults to private, but can be turned on: doing so lets a remote device
      start/stop/cancel a recording as a kind of remote control, though the recording itself
      still only ever captures <em>this</em> computer's own screen, not the remote device's.
    </p>
    <p>
      Account, Screen Recording, and Settings also default to private (the same "bigger blast
      radius than an ordinary section" reasoning as each other): Account changes your login
      credentials, Screen Recording shows actual screen-capture footage of this machine, and
      Settings covers the background/autostart toggle and the notifications/webhook
      configuration -- all things that keep affecting this computer even after whoever changed
      them has disconnected. Any of the three can still be turned on if you genuinely want them
      reachable remotely. Customize Hotkeys, like Expose API, always stays private and can't be
      changed here at all -- a hotkey only ever binds a key on this computer's own physical
      keyboard, so there's no remote version of it to expose in the first place.
    </p>
    <h2>SAVE and RESET</h2>
    <table class="doc-table">
      <tr><th>Button</th><th>What it does</th></tr>
      <tr><td>SAVE</td><td>Commits everything in this whole section as one action -- whether
        Network API is on, the port, and every section's own visibility checkbox above,
        together. Nothing here takes effect until you save.</td></tr>
      <tr><td>RESET</td><td>Different from an "undo" -- wipes this whole section back to its
        original factory defaults (Network API off, the default port, default visibility) and
        immediately turns off Network API and Public Access if either is currently running,
        regardless of what you'd last saved.</td></tr>
    </table>
    <h2>Public Access (Internet)</h2>
    <p>
      Makes the Network API address reachable from anywhere on the internet -- any network,
      mobile data included, not just your local Wi-Fi -- via a Cloudflare Tunnel, which needs no
      router or port-forwarding setup on your end.
    </p>
    <div class="doc-callout doc-warn">
      <strong>Anyone with the link can reach it.</strong> Meant for temporary/personal use, not
      a permanent public service -- anyone with the link can reach every section that isn't
      marked private above, from anywhere, for as long as this stays on.
    </div>
    <div class="doc-callout">
      <strong>Network settings can only be managed on this computer directly</strong> -- never
      changeable from a remote/network session itself, for the same reason Expose API's own
      visibility can't be.
    </div>
    <h2>Troubleshooting</h2>
    <table class="doc-table">
      <tr><th>Problem</th><th>Likely fix</th></tr>
      <tr><td>Link doesn't load on mobile data, but works fine on Wi-Fi</td>
        <td>Some mobile carriers block or filter unfamiliar domains like
        <code>trycloudflare.com</code> at the DNS level (common on prepaid or family-safety
        plans) -- not something this app can work around. A VPN, or a different network,
        routes around it.</td></tr>
      <tr><td>Enable Public Access fails immediately, or the address never appears</td>
        <td>Usually the same kind of DNS-level block, happening on this computer instead --
        something (router, ISP, antivirus, a work/school network) is preventing it from
        resolving <code>trycloudflare.com</code> at all. Confirmed fix in one real case:
        switching this computer's DNS server to <code>1.1.1.1</code> (Cloudflare) or
        <code>8.8.8.8</code> (Google) in your network adapter settings.</td></tr>
    </table>
  `,
},
{
  id: "import-export",
  group: "Data",
  title: "Import & Export",
  html: `
    <h1>Import &amp; Export</h1>
    <p>
      Export bundles a whole task &mdash; its steps plus any saved Screen IR template images
      &mdash; into a single <code>.memtask.zip</code> file you can back up, move to another
      machine, or share with someone else. Import brings one back in. Both live in the
      <strong>Manage</strong> section, alongside deleting tasks and queues (to rename a task,
      use its own "Name of Task" field in <a href="#editing">Edit Task</a> instead).
    </p>
    <img class="doc-img" src="doc-images/manage-section.png" alt="The Manage section" />
    <div class="doc-img-caption">The Manage section.</div>
    <table class="doc-table">
      <tr><th>Control</th><th>What it does</th></tr>
      <tr><td>Select all / individual checkboxes</td><td>Pick which tasks or queues DELETE
        SELECTED will remove -- the same checkboxes also drive EXPORT SELECTED, for tasks.</td></tr>
      <tr><td>Download icon (on a task's own row)</td><td>Exports just that one task as a
        <code>.memtask.zip</code>.</td></tr>
      <tr><td>EXPORT SELECTED TASK(S)</td><td>Exports every checked task together, in one
        <code>.zip</code>, instead of one download per task.</td></tr>
      <tr><td>IMPORT TASK...</td><td>Opens a file picker to bring a <code>.memtask.zip</code>
        back in -- one task, or several, depending on what the file itself contains (see
        below).</td></tr>
      <tr><td>DELETE SELECTED TASK(S) / QUEUE(S)</td><td>Permanently removes whatever's
        checked.</td></tr>
    </table>
    <h2>Exporting several tasks at once</h2>
    <p>
      Check the boxes beside several tasks, then click <strong>EXPORT SELECTED TASK(S)</strong>
      &mdash; every checked task goes into ONE <code>.zip</code>, each in its own folder inside
      it, rather than a separate download per task. Importing that same <code>.zip</code> later
      (see below) brings all of them back in together.
    </p>
    <img class="doc-img" src="doc-images/manage-two-tasks-selected.png"
         alt="Two tasks checked in Manage, with EXPORT SELECTED TASK(S) enabled" />
    <div class="doc-img-caption">Two tasks selected -- EXPORT SELECTED TASK(S) bundles both into one .zip.</div>
    <h2>Importing several tasks at once</h2>
    <p>
      IMPORT TASK... reads whichever kind of file you give it automatically -- a single task's
      own export, or a bundle of several exported together -- there's nothing separate to
      choose between the two. Every task inside a bundle imports independently: if one can't be
      read for some reason, the rest still import normally rather than the whole thing failing
      over one bad entry.
    </p>
    <h2>Resolution differences</h2>
    <p>
      If an imported task was recorded on a screen a different size than the one you're
      importing it into, you'll see a warning: raw coordinate clicks may be off, but Screen
      IR/OCR/Capture Text steps adapt automatically since they don't depend on fixed positions.
      Importing several tasks at once skips this warning (each one could have its own answer) --
      check an individual task's own Screen IR steps afterward in <a href="#editing">Edit
      Task</a> if you're unsure.
    </p>
    <div class="doc-callout doc-warn">
      <strong>Name collisions:</strong> importing a task whose name already exists asks for
      confirmation before overwriting anything. Importing several tasks at once collects every
      collision into ONE confirmation covering all of them, rather than a separate prompt per
      task.
    </div>
  `,
},

// ============================================================
// INSTALLING & REMOVING
// ============================================================
{
  id: "install-uninstall",
  group: "Data",
  title: "Installing & Uninstalling",
  html: `
    <h1>Installing &amp; Uninstalling</h1>
    <p class="doc-subtitle">Two ways in, and one button that takes it all back out again.</p>
    <h2>The two install methods</h2>
    <p>
      There's a packaged installer that needs nothing at all &mdash; no Python, no pip, no
      terminal &mdash; and a clone-and-install path for anyone who already has Python and
      would rather see what they're running.
    </p>
    <table class="doc-table">
      <tr><th>Method</th><th>What you run</th><th>Where it lands</th></tr>
      <tr><td><strong>Packaged installer</strong></td>
          <td>On Linux, <code>sh memory_asst-&lt;version&gt;-linux-x86_64.run</code>. On
          Windows, <code>memory_asst-&lt;version&gt;-windows-setup.exe</code>.</td>
          <td>Per-user, so it never asks for administrator rights:
          <code>~/.local/share/memory_asst</code>, or
          <code>%LOCALAPPDATA%\\Programs\\memory_asst</code>.</td></tr>
      <tr><td><strong>Clone and install</strong></td>
          <td><code>git clone</code>, then <code>pip install -r requirements.txt</code>,
          then <code>python setup.py</code>.</td>
          <td>Into whichever Python environment you ran it with. Use a virtual environment if
          you'd rather keep it isolated &mdash; the installer says which interpreter it's
          using before it does anything.</td></tr>
    </table>
    <p>
      Either way you get an entry in your applications menu (and a desktop icon, if you have a
      desktop), so launching the app is a click rather than a remembered command. The
      clone-and-install path's <code>setup.py</code> also checks for the one thing pip can't
      install for you on Linux &mdash; WebKit2GTK, which is what actually draws this window
      &mdash; and prints the exact command for your own distribution if it's missing.
    </p>
    <div class="doc-callout doc-tip">
      <strong>Either method can be re-run.</strong> Installing over an existing install
      replaces it rather than stacking a second copy beside it, and your recorded tasks,
      settings and credentials live in <code>~/.memory_asst</code>, separate from the program
      itself, so they survive a reinstall or an upgrade untouched.
    </div>
    <h2>Uninstalling from inside the app</h2>
    <p>
      Go to <strong>Account</strong> and use the <strong>Uninstall</strong> button at the
      bottom. It asks for your password first, the same re-verification every other sensitive
      action in that section uses, and then removes, in this order:
    </p>
    <ul>
      <li><strong>Your app data</strong> &mdash; recorded tasks, queues, schedules, settings
        and saved credentials. The same thing RESET EVERYTHING removes.</li>
      <li><strong>The startup registration</strong>, if you ever switched on "start in the
        background when I log in".</li>
      <li><strong>The shortcuts</strong> &mdash; the applications-menu entry and the desktop
        icon.</li>
      <li><strong>The program itself.</strong></li>
      <li><strong>The source folder</strong>, if you installed by cloning the repository.
        A packaged install has no separate source folder; its install directory is what gets
        removed above.</li>
    </ul>
    <p>
      The app closes itself partway through, on purpose. A running program can't reliably
      delete itself &mdash; on Windows the operating system holds its own executable locked
      for as long as it's running &mdash; so the uninstall hands off to a small separate
      helper, waits to be fully closed, and only then does the helper start removing things.
      Each step announces itself with a brief notification as it runs, and a final summary
      lists exactly what happened to every one of them, including anything it couldn't
      remove and what to do about it.
    </p>
    <div class="doc-callout doc-warn">
      <strong>This cannot be undone.</strong> Your recorded tasks are deleted along with
      everything else. If there's any chance you'll want them again, export them first from
      <a href="#import-export">Manage</a> &mdash; an exported
      <code>.memtask.zip</code> sits outside the app's own data folder and survives the
      uninstall.
    </div>
    <h2>If a step can't finish</h2>
    <p>
      Nothing is removed until the helper has genuinely started, so an uninstall that fails to
      begin leaves the app running exactly as it was, with nothing touched. After that point,
      each step reports its own outcome independently &mdash; one failing doesn't stop the
      rest &mdash; and the summary tells you which folder to delete yourself if it came to
      that. The most common reason is a terminal or file-manager window still sitting inside
      the folder being removed, which keeps the operating system from deleting it; closing
      that window and deleting the leftover folder finishes the job.
    </p>
    <p>
      On Windows you can also uninstall from <strong>Apps &amp; features</strong>. That
      removes the program and its shortcuts but deliberately leaves your recorded tasks
      alone &mdash; deleting your own work is this button's job, where it's a deliberate,
      password-confirmed choice rather than a side effect of removing software.
    </p>
  `,
},

];
