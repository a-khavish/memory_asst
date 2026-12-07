/* memory_asst web UI.
 *
 * State flows one way: Python computes the truth for each of the three
 * independent sections (Record / Play / Describe) and pushes a full
 * state snapshot via window.renderRecordState(...) / renderPlayState
 * (...) / renderDescribeState(...), called through window.evaluate_js()
 * from the Python side -- including from the global-hotkey reader
 * thread and from background worker threads, not just from button
 * clicks. This file never guesses at state on its own, and a section
 * being hidden (the user is looking at a different tab) never stops
 * Python from pushing updates to it -- that's what makes "recording
 * keeps going in the background while you're on another tab" work.
 */

function $(id) { return document.getElementById(id); }

// Scrolls a just-shown validation error into view -- so an error rendered
// off-screen below the fold (a long Settings/Edit Task/Account form, the
// special-actions picker, Schedule, ...) is always immediately visible
// after a bad/wrong user action, instead of silently sitting somewhere the
// user has to go hunting for it. Deferred one frame so the browser has
// already committed whatever DOM/visibility change came with the error
// (a panel that just became un-hidden, text that just got set) before
// asking for scroll geometry, which would otherwise sometimes measure the
// pre-update layout.
function scrollErrorIntoView(elementOrId) {
  const el = typeof elementOrId === "string" ? $(elementOrId) : elementOrId;
  if (!el) return;
  requestAnimationFrame(() => {
    // Deliberately does NOT call el.scrollIntoView() -- that walks the
    // FULL ancestor chain, including html/body, and on this page's
    // particular layout that's actively unsafe: html/body are
    // overflow:hidden (see style.css's own html,body rule) so the page
    // itself never shows an outer scrollbar, but overflow:hidden only
    // suppresses the user-facing scrollbar/wheel-scroll -- it does NOT
    // stop a script (or the browser's own scrollIntoView algorithm)
    // from moving that element's scrollTop, and documentElement here
    // can end up with a nonzero scrollHeight-vs-clientHeight delta
    // (harmless and invisible on its own) purely from unrelated fixed-
    // position overlay/toast layers, which register their own geometry
    // against the root rather than against body. scrollIntoView's own
    // block:"center" re-centers the target in EVERY scrolling box on
    // its way up -- including that root delta -- even when the target
    // was already fully visible at that level, which silently slides
    // the ENTIRE app (sidebar included) up inside the browser's layout
    // viewport, since nothing is rendered below the app's own 100%-
    // height box: exactly the "content squeezed into a sliver near the
    // top, huge dead space below" layout-collapse bug a real repro
    // caught right here (clicking Edit Task's Save with a validation
    // error showing). The fix isn't a gentler flag on that same call
    // (block:"nearest" still walks the identical chain, including
    // documentElement/body, and can still move them) -- it's to never
    // let the walk reach them at all: scroll only the real,
    // intentional inner scroll container(s) this error actually sits
    // inside (e.g. Edit Task's .section-box, or .content itself where
    // a section leaves that as the one outer scroller -- see style.css
    // on #screen-account/#screen-settings), found and moved by hand,
    // stopping the walk at document.body/documentElement rather than
    // ever scrolling through them.
    let node = el.parentElement;
    while (node && node !== document.body && node !== document.documentElement) {
      const style = getComputedStyle(node);
      const canScrollY = (style.overflowY === "auto" || style.overflowY === "scroll")
        && node.scrollHeight > node.clientHeight;
      if (canScrollY) {
        const elRect = el.getBoundingClientRect();
        const nodeRect = node.getBoundingClientRect();
        // "nearest" semantics, scoped to a container we trust: only
        // move it if the error isn't already fully visible inside
        // this particular container, and only by the amount actually
        // needed to bring it to the center of it.
        const above = elRect.top < nodeRect.top;
        const below = elRect.bottom > nodeRect.bottom;
        if (above || below) {
          const delta = above
            ? (elRect.top - nodeRect.top) - Math.max(0, (nodeRect.height - elRect.height) / 2)
            : (elRect.bottom - nodeRect.bottom) + Math.max(0, (nodeRect.height - elRect.height) / 2);
          node.scrollTo({ top: node.scrollTop + delta, behavior: "smooth" });
        }
      }
      node = node.parentElement;
    }
  });
}

// Sets a field-level error element's message -- the shared "show this
// validation error" call every such call site in this file funnels
// through, instead of poking .textContent directly, so the auto-scroll
// above applies everywhere uniformly rather than needing to be wired into
// each call site by hand. Auto-scrolls only on the transition from
// empty/hidden to actually showing a message (not on every state-poll
// re-render of an error that was already visible, and not when an error
// is being cleared back to "").
function setFieldError(elementOrId, message) {
  const el = typeof elementOrId === "string" ? $(elementOrId) : elementOrId;
  if (!el) return;
  const text = message || "";
  const wasShowing = !!el.textContent;
  el.textContent = text;
  if (text && !wasShowing) {
    scrollErrorIntoView(el);
  }
}

// True only when running through pywebview_shim.js (a plain browser
// tab connected via the Network API), never in the real desktop
// window -- see the shim's own isRemoteShim comment. Used wherever
// app.js needs to know whether a Python-side push is coming on its
// own (desktop) or not (remote, see the shim's KNOWN LIMITATION
// note), so it doesn't duplicate/race a render the desktop's own
// push already handles correctly.
function isRemoteSession() { return !!(window.pywebview && window.pywebview.isRemoteShim); }

// Populates (and thereby shows -- see .toast-info:empty in style.css)
// the Record screen's remote-only info box, explaining the current
// tradeoff of triggering a recording from here: this session can
// start/stop/cancel it, but can't yet see it happen, since that would
// need a live video feed back to this device (a planned VNC/RDP-style
// follow-up feature) that doesn't exist yet. Left genuinely empty (not
// just hidden) on the desktop -- there's nothing to explain there,
// since the person watching this screen and the screen actually being
// recorded are the same screen.
// Shown when the session itself cannot support input capture at all
// -- currently only Wayland (see display_server.py). Rendered up front,
// not after a failed recording, because on Wayland the recording was
// never going to capture anything and a countdown spent finding that
// out is a countdown wasted. Uses the warning style, not the error
// style: nothing has gone wrong yet, and the rest of the app (editing,
// queues, docs, settings) genuinely does work here.
function setupEnvironmentWarning(message) {
  const box = $("record-environment-warning");
  if (!box) return;
  if (!message) {
    box.textContent = "";
    box.hidden = true;
    return;
  }
  box.textContent = message;
  box.hidden = false;
}

function setupRecordRemoteNotice() {
  if (!isRemoteSession()) return;
  $("record-remote-notice").textContent =
    "You're controlling this recording remotely -- Start/Stop/Cancel here " +
    "actually run on your PC, but the recording itself only captures your " +
    "PC's own screen; this device can't see it happen yet. A full remote-" +
    "viewing feature (VNC/RDP-style) is planned for a future release.";
}

// Disables a button synchronously the instant it's clicked, before
// any async call even starts -- render*State's own disabled-state
// logic (stopBtnEnabled, etc.) takes back over on the very next state
// update regardless of whether that's a desktop push or (for a remote
// session) the refreshRemoteState() round trip, but that update
// always arrives at least one round trip later, and longer over a
// slow/remote connection. Without this, a fast double-click -- or
// someone clicking again out of impatience while a slower connection
// catches up -- can fire the same action a second time before the
// button's real state ever reflects the first click. That's what
// actually causes an action to seem to silently need two clicks: the
// first click DID work, but the second one raced in before the
// button looked like it had, landing on top of (and for something
// like Play/Stop, potentially undoing) the first click's own
// in-progress effect.
function guardedClick(elementId, handler, safetyTimeoutMs = 6000) {
  $(elementId).addEventListener("click", () => {
    const btn = $(elementId);
    if (btn.disabled) return;
    btn.disabled = true;
    // Safety net: if nothing ever re-renders this button's real
    // disabled state (a dropped response, a network hiccup on a
    // remote session, ...), don't leave it stuck disabled forever --
    // one click landing while the button's true state was briefly
    // stale is a far smaller problem than a button that silently
    // stops responding to every click after the first.
    //
    // safetyTimeoutMs may be a function instead of a fixed number --
    // evaluated fresh on EVERY click, not baked in once at page load.
    // record-btn needs this specifically: confirmed as a real bug, not
    // theoretical -- the delay-before-recording field has no upper
    // bound (see gui_helpers.py's own parse_delay), so any single
    // fixed number here could always be beaten by a long enough
    // configured delay, silently re-enabling Record WHILE the
    // countdown it just started was still genuinely running.
    //
    // What actually fires once that timeout elapses is deliberately
    // NOT a blind "just re-enable this one button" anymore -- that
    // was a real, confirmed-live bug of its own: an operation genuinely
    // taking longer than the timeout (Play/Queue/Preview's own Stop,
    // all still on the 6s default -- a task can easily still be mid-
    // stop well past that) meant this same setTimeout unconditionally
    // flipped the button back to looking normal/clickable, with
    // nothing ever correcting it afterward, since state is only ever
    // PUSHED on real backend events, never polled -- so the button
    // stayed wrong indefinitely, not just for a moment. Re-querying
    // the real, current state here (the same get_initial_state() +
    // renderAllSectionStates() pair loadMainAppState/refreshRemoteState
    // already use) and re-rendering EVERY section from it fixes that
    // at the root: whatever comes back is authoritative, not a guess,
    // so this is correct regardless of how long the real operation
    // actually took. Only falls back to the old blind re-enable if
    // that re-query itself fails or the session turns out to no longer
    // be authenticated -- preserving this function's own original
    // purpose (never leave a button stuck disabled forever) for the
    // one case it's actually still needed: a genuinely broken
    // connection, not a slow-but-working one.
    const effectiveTimeout = (typeof safetyTimeoutMs === "function") ? safetyTimeoutMs() : safetyTimeoutMs;
    setTimeout(() => {
      if (typeof pywebview === "undefined" || !pywebview.api
          || typeof pywebview.api.get_initial_state !== "function") {
        btn.disabled = false;
        return;
      }
      pywebview.api.get_initial_state()
        .then((state) => {
          if (state && state.authenticated) {
            renderAllSectionStates(state);
          } else {
            btn.disabled = false;
          }
        })
        .catch(() => { btn.disabled = false; });
    }, effectiveTimeout);
    handler();
  });
}

// -- sidebar navigation ---------------------------------------------------

function switchToSection(name) {
  document.querySelectorAll(".screen").forEach((el) => {
    el.classList.toggle("active", el.id === `screen-${name}`);
  });
  document.querySelectorAll(".nav-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.section === name);
  });
  // Drives .content's own outer scrollbar color (see the body.section-X
  // rules in style.css) -- the one place that needs JS help to know
  // the active section, since .content is the *parent* of every
  // #screen-X, not a descendant of one, so it can't pick up their
  // scoped --section-accent variables through normal CSS inheritance.
  document.body.className = document.body.className
    .split(" ").filter((c) => !c.startsWith("section-")).join(" ");
  document.body.classList.add(`section-${name}`);
  // The active .nav-item's own color is set directly here too, not
  // left to inherit body's own copy of --section-accent the line
  // above just set -- .nav-item *would* pick that up through ordinary
  // CSS inheritance (it's a descendant of <body>), but doing so
  // relies on the browser correctly re-resolving a var()-dependent
  // value on one element at the *exact* same instant a *different*
  // element (body, several levels up) changes the custom property
  // backing it -- and a class toggle happening in that same instant.
  // That combination turned out not to be reliably observable in this
  // app's own WebView (confirmed by direct testing: the previously-
  // resolved color could get stuck showing whichever section was
  // active *first*, for every section switched to afterward, for the
  // rest of the session). Reading the color straight off the section
  // that's actually becoming active, right now, and setting it as an
  // inline custom property on the one nav item that needs it sidesteps
  // that entirely -- no inheritance-through-a-changing-ancestor
  // involved, and still only one place (the #screen-X rules in
  // style.css) that actually defines what each section's color is;
  // this just *copies* that value, it doesn't duplicate it by hand.
  const activeScreen = document.getElementById(`screen-${name}`);
  const activeNavItem = document.querySelector(`.nav-item[data-section="${name}"]`);
  if (activeScreen && activeNavItem) {
    const screenStyle = window.getComputedStyle(activeScreen);
    ["--section-accent", "--section-accent-bright", "--section-accent-dim"].forEach((prop) => {
      const value = screenStyle.getPropertyValue(prop).trim();
      if (value) activeNavItem.style.setProperty(prop, value);
    });
  }
  // Task list (Play/Describe/Edit Task all show the same Recorded
  // Tasks folder) is only refreshed on demand, not on every state push
  // -- see refresh_recorded_task_list's docstring -- so pick it up
  // fresh whenever one of those three screens is actually opened,
  // in case a task was recorded, renamed, or deleted since last shown.
  if (name === "play" || name === "describe" || name === "edit") {
    pywebview.api.refresh_recorded_task_list();
  }
  if (name === "record") {
    // Same on-demand-refresh idea as refresh_recorded_task_list above
    // -- the mic list is cached, not re-queried on every state push
    // (see refresh_microphones' own docstring in webui_app.py), so
    // pick up whatever's actually plugged in right now whenever the
    // Record screen is actually opened.
    pywebview.api.refresh_microphones();
  }
  if (name === "queue") {
    pywebview.api.refresh_saved_queue_list();
  }
  if (name === "schedule") {
    // Needs both lists -- Schedule is the one screen that shows
    // recorded tasks and saved queues side by side.
    pywebview.api.refresh_recorded_task_list();
    pywebview.api.refresh_saved_queue_list();
  }
  if (name === "manage") {
    pywebview.api.refresh_manage_state();
  }
  if (name === "screen-recording") {
    pywebview.api.refresh_screen_recording_list();
  }
  if (name === "expose-api") {
    pywebview.api.get_expose_api_state().then(renderExposeApiState);
  }
  if (name === "account") {
    loadAccountState();
  }
  if (name === "customize-hotkeys") {
    pywebview.api.get_hotkey_customize_state().then(renderHotkeyCustomizeState);
  }
  if (name === "task-hotkeys") {
    // Same on-demand-refresh idea as Customize Hotkeys just above --
    // reflects any task/queue renamed or deleted elsewhere (Manage)
    // since this was last shown. Live updates in between (a
    // Customize Hotkeys save/reset, or this section's own Save/Reset)
    // arrive on their own via window.renderTaskHotkeysState (see
    // webui_app.py's own _push_task_hotkeys_state), not through this.
    pywebview.api.refresh_recorded_task_list();
    pywebview.api.refresh_saved_queue_list();
    pywebview.api.get_task_hotkeys_state().then(renderTaskHotkeysState);
  }
  if (name === "settings") {
    loadSettingsSectionState();
  }
}
window.switchToSection = switchToSection;

function setupNav() {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchToSection(btn.dataset.section));
  });
}

function setCountdown(el, value) {
  const showing = value !== "" && value !== null && value !== undefined;
  if (showing) {
    el.textContent = value;
    el.classList.add("showing");
    el.classList.remove("tick");
    void el.offsetWidth; // force reflow so re-adding the class restarts the animation
    el.classList.add("tick");
  } else {
    el.classList.remove("showing", "tick");
    el.textContent = "";
  }
}

// One-shot transient success toasts: Python sends a non-empty message
// exactly once (then resets its own field to "" before the next push),
// so this file owns showing it and hiding it again a couple seconds
// later -- the backend never needs to know whether it's still visible.
const _toastTimers = {};
// `kind` only matters if the element's own base CSS class doesn't
// already fully determine its color (e.g. an element that's always
// ".toast-success" in the HTML never needs it) -- it exists for the
// handful of elements (like the unload toasts) that are used with a
// non-default color and need that reflected in case the element's
// class list was ever reset elsewhere. Passing "success" is a no-op
// for a plain ".toast-success hidden" element already styled that way
// in the HTML.
function showToast(elementId, message, ms = 2500, kind = "success") {
  if (!message) return;
  const el = $(elementId);
  el.textContent = message;
  el.classList.remove("toast-success", "toast-info", "field-error");
  el.classList.add(kind === "info" ? "toast-info" : kind === "error" ? "field-error" : "toast-success");
  el.classList.remove("hidden");
  if (_toastTimers[elementId]) clearTimeout(_toastTimers[elementId]);
  _toastTimers[elementId] = setTimeout(() => el.classList.add("hidden"), ms);
}

// Dismisses a showToast'd element early -- e.g. reopening a form whose
// own live-validation error (see confirmScreenRecordingInsert/
// confirmStopRecordingInsert) was still showing from a previous attempt,
// so it doesn't linger stale over a freshly-opened form. Safe to call on
// an element that was never shown (a no-op -- clearing an unset timer,
// hiding an already-hidden element).
function hideToast(elementId) {
  const el = $(elementId);
  if (!el) return;
  if (_toastTimers[elementId]) {
    clearTimeout(_toastTimers[elementId]);
    delete _toastTimers[elementId];
  }
  el.classList.add("hidden");
  el.textContent = "";
}

// Floating notifications -- see style.css's own #floating-toast-container
// comment for how this differs from showToast above (inline, section-
// scoped) and when to use which. Reserved for messages worth seeing
// regardless of which section is currently on screen: cross-cutting
// confirmations (a task was saved, playback settings were saved, an
// automatic reload just happened) -- NOT field-level validation
// ("Name must not be blank"), which belongs right next to the field
// it's about, not floating disconnected from it in a corner.
//
// kind: "success" (default) | "error" | "info" -- reuses the exact
// same three-way color language as showToast's own `kind` parameter.
// ms: auto-dismiss delay. Errors default to a longer, deliberately
// generous window (8s) since they're often worth actually reading,
// not just glimpsed -- success/info default to the same 2.5s the
// inline toasts already use. Pass ms=0 for a toast that never auto-
// dismisses (still closable via its own × button) -- not used by
// anything today, but available for a future genuinely-must-
// acknowledge message.
function showFloatingToast(message, kind = "success", ms = null) {
  if (!message) return;
  const container = $("floating-toast-container");
  if (!container) return;
  if (ms === null) ms = kind === "error" ? 8000 : 2500;

  const toast = document.createElement("div");
  toast.className = `floating-toast floating-toast-${kind}`;

  const text = document.createElement("span");
  text.className = "floating-toast-message";
  text.textContent = message;
  toast.appendChild(text);

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "floating-toast-close";
  closeBtn.setAttribute("aria-label", "Dismiss");
  closeBtn.textContent = "\u00d7";
  toast.appendChild(closeBtn);

  let dismissTimer = null;
  const dismiss = () => {
    if (dismissTimer) clearTimeout(dismissTimer);
    toast.classList.add("leaving");
    // Waits for the leave animation to actually finish before removing
    // the element -- removing it immediately would cut the fade/slide
    // out short, an abrupt disappearance rather than a smooth one.
    toast.addEventListener("animationend", () => toast.remove(), { once: true });
  };
  closeBtn.addEventListener("click", dismiss);

  container.appendChild(toast);
  if (ms > 0) {
    dismissTimer = setTimeout(dismiss, ms);
  }
}

// -- RECORD section --------------------------------------------------------

const QUALITY_LABELS_FALLBACK = ["Smallest file", "Small file", "Balanced", "High quality", "Highest quality"];
let lastQualityLabels = QUALITY_LABELS_FALLBACK;

let _ffmpegPollTimer = null;
// The most recent state object handed to renderRecordState -- stored
// so the screen-record checkbox's own "change" listener (see near the
// bottom of this file) can immediately re-run renderFfmpegAvailability
// with the person's own just-clicked checkbox value, without waiting
// for Python to push a fresh state first. Confirmed as a real, not
// just theoretical, gap: that listener already toggles its own sub-
// options panel's visibility directly and instantly (see its own
// "instant local reveal/hide, no round trip" comment) for exactly this
// immediacy reason -- but didn't also refresh the ffmpeg-missing
// warning/download button alongside it, so checking the box for the
// first time left that warning/button invisible until some UNRELATED
// state push happened to arrive afterward, which could be anywhere
// from instant to never.
let _lastRecordState = null;

// Shows/hides the "ffmpeg missing" warning and (on Windows/Linux, see
// ffmpegDownloadSupported) the Download ffmpeg button + progress bar,
// based on current record state -- called from renderRecordState
// itself, and again on every ffmpeg-download poll tick (see
// startFfmpegDownloadPolling) so a remote session's progress bar keeps
// moving without waiting for a full page-state refresh.
function renderFfmpegAvailability(state, subOptionsVisible) {
  const warningEl = $("ffmpeg-missing-warning");
  const downloadBlock = $("ffmpeg-download-block");
  const showAtAll = !state.ffmpegAvailable && subOptionsVisible;

  // Shown independently of everything below -- see this element's own
  // HTML comment for why a success confirmation can't live inside the
  // block that gets hidden the instant ffmpegAvailable flips to true.
  showToast("ffmpeg-download-toast", state.ffmpegDownloadToast);

  if (!showAtAll) {
    warningEl.classList.add("hidden");
    downloadBlock.classList.add("hidden");
    stopFfmpegDownloadPolling();
    return;
  }

  warningEl.classList.remove("hidden");
  warningEl.textContent = state.ffmpegDownloadSupported
    ? "ffmpeg wasn't found -- download it below to use screen recording, or install it yourself and make sure it's on PATH."
    : "ffmpeg wasn't found on PATH -- install it yourself (e.g. `brew install ffmpeg` on macOS) and make sure it's on PATH to use screen recording.";

  downloadBlock.classList.toggle("hidden", !state.ffmpegDownloadSupported);
  if (!state.ffmpegDownloadSupported) return;

  const btn = $("ffmpeg-download-btn");
  const progressWrap = $("ffmpeg-download-progress-wrap");
  setFieldError("ffmpeg-download-error", state.ffmpegDownloadError || "");

  if (state.ffmpegDownloadActive) {
    btn.disabled = true;
    btn.textContent = "DOWNLOADING...";
    progressWrap.classList.remove("hidden");
    const pct = state.ffmpegDownloadPercent || 0;
    $("ffmpeg-download-progress-bar").style.width = `${pct}%`;
    $("ffmpeg-download-progress-label").textContent =
      state.ffmpegDownloadStage === "extracting" ? "Extracting..." : `Downloading... ${pct}%`;
    startFfmpegDownloadPolling();
  } else {
    btn.disabled = false;
    btn.textContent = "DOWNLOAD FFMPEG";
    progressWrap.classList.add("hidden");
    stopFfmpegDownloadPolling();
  }
}

function downloadFfmpeg() {
  const btn = $("ffmpeg-download-btn");
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "DOWNLOADING...";
  setFieldError("ffmpeg-download-error", "");
  pywebview.api.download_ffmpeg().then((result) => {
    if (result && result.ok === false) {
      // Rejected immediately (e.g. unsupported platform, or a
      // download was already running) -- renderRecordState's next
      // update (desktop push, or this same response for remote)
      // carries the real reason in ffmpegDownloadError.
      btn.disabled = false;
      btn.textContent = "DOWNLOAD FFMPEG";
    }
    if (isRemoteSession()) startFfmpegDownloadPolling();
  });
}

// A remote/web session never receives Python's own push updates (see
// pywebview_shim.js's own docstring), so a download's progress has to
// be actively polled for instead of just waiting on one -- the
// desktop window doesn't need this at all (its own push already
// updates the progress bar in real time), but polling here is
// harmless for it too, since it just re-applies values a moment
// before the real push would have anyway.
function startFfmpegDownloadPolling() {
  if (_ffmpegPollTimer !== null) return;  // already polling
  _ffmpegPollTimer = setInterval(() => {
    pywebview.api.get_ffmpeg_download_status().then((status) => {
      if (!status) return;
      const pct = status.percent || 0;
      $("ffmpeg-download-progress-bar").style.width = `${pct}%`;
      $("ffmpeg-download-progress-label").textContent =
        status.stage === "extracting" ? "Extracting..." : `Downloading... ${pct}%`;
      setFieldError("ffmpeg-download-error", status.error || "");
      if (!status.active) {
        stopFfmpegDownloadPolling();
        const btn = $("ffmpeg-download-btn");
        btn.disabled = false;
        btn.textContent = "DOWNLOAD FFMPEG";
        $("ffmpeg-download-progress-wrap").classList.add("hidden");
        // Picks up the now-updated ffmpegAvailable (so the whole
        // warning/download block disappears once it succeeded) the
        // same way any other action's result reaches a remote
        // session -- see refreshRemoteState.
        if (isRemoteSession()) refreshRemoteState();
      }
    });
  }, 800);
}

function stopFfmpegDownloadPolling() {
  if (_ffmpegPollTimer !== null) {
    clearInterval(_ffmpegPollTimer);
    _ffmpegPollTimer = null;
  }
}

// Shows/hides the "tesseract missing" warning and (on Windows, see
// tesseractDownloadSupported) the Download Tesseract button + progress
// bar -- same shape as renderFfmpegAvailability just above, see
// tesseract_installer.py's own module docstring for why this is
// Windows-only and can fail on a download it doesn't control (unlike
// ffmpeg's own, genuinely reliable, portable-archive download).
function renderTesseractAvailability(state, subOptionsVisible) {
  const warningEl = $("ocr-tesseract-warning");
  const downloadBlock = $("tesseract-download-block");
  const showAtAll = !state.ocrTesseractAvailable && subOptionsVisible;

  showToast("tesseract-download-toast", state.tesseractDownloadToast);

  if (!showAtAll) {
    warningEl.classList.add("hidden");
    downloadBlock.classList.add("hidden");
    stopTesseractDownloadPolling();
    return;
  }

  warningEl.classList.remove("hidden");
  warningEl.textContent = state.ocrTesseractMissingMessage || "";

  downloadBlock.classList.toggle("hidden", !state.tesseractDownloadSupported);
  if (!state.tesseractDownloadSupported) return;

  const btn = $("tesseract-download-btn");
  const progressWrap = $("tesseract-download-progress-wrap");
  setFieldError("tesseract-download-error", state.tesseractDownloadError || "");

  if (state.tesseractDownloadActive) {
    btn.disabled = true;
    btn.textContent = "DOWNLOADING...";
    progressWrap.classList.remove("hidden");
    const pct = state.tesseractDownloadPercent || 0;
    $("tesseract-download-progress-bar").style.width = `${pct}%`;
    $("tesseract-download-progress-label").textContent =
      state.tesseractDownloadStage === "installing" ? "Installing..." : `Downloading... ${pct}%`;
    startTesseractDownloadPolling();
  } else {
    btn.disabled = false;
    btn.textContent = "DOWNLOAD TESSERACT";
    progressWrap.classList.add("hidden");
    stopTesseractDownloadPolling();
  }
}

function downloadTesseract() {
  const btn = $("tesseract-download-btn");
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "DOWNLOADING...";
  setFieldError("tesseract-download-error", "");
  pywebview.api.download_tesseract().then((result) => {
    if (result && result.ok === false) {
      btn.disabled = false;
      btn.textContent = "DOWNLOAD TESSERACT";
    }
    if (isRemoteSession()) startTesseractDownloadPolling();
  });
}

let _tesseractPollTimer = null;

function startTesseractDownloadPolling() {
  if (_tesseractPollTimer !== null) return;
  _tesseractPollTimer = setInterval(() => {
    pywebview.api.get_tesseract_download_status().then((status) => {
      if (!status) return;
      const pct = status.percent || 0;
      $("tesseract-download-progress-bar").style.width = `${pct}%`;
      $("tesseract-download-progress-label").textContent =
        status.stage === "installing" ? "Installing..." : `Downloading... ${pct}%`;
      setFieldError("tesseract-download-error", status.error || "");
      if (!status.active) {
        stopTesseractDownloadPolling();
        const btn = $("tesseract-download-btn");
        btn.disabled = false;
        btn.textContent = "DOWNLOAD TESSERACT";
        $("tesseract-download-progress-wrap").classList.add("hidden");
        if (isRemoteSession()) refreshRemoteState();
      }
    });
  }, 800);
}

function stopTesseractDownloadPolling() {
  if (_tesseractPollTimer !== null) {
    clearInterval(_tesseractPollTimer);
    _tesseractPollTimer = null;
  }
}

// Kept in sync from every renderRecordState push -- used purely for
// the client-side "does a task with this name already exist" pre-
// check right before Record/Create actually runs (see beginRecord/
// createBlankTask below), the same "check first, confirm if needed"
// pattern every other risky action in this app already follows.
let recordScreenTaskList = [];

// Keeps "Record mouse movements"/"Record delays between clicks" in
// sync with their own master, "Record mouse events" -- and
// "Record delays during/between keyboard actions" in sync with ITS
// own master, "Record keyboard events" -- on both of two triggers:
// this whole section getting locked (a recording/countdown/create-task
// is active, same as every other option in this panel), and either
// master checkbox's own checked state changing. A sub-option disabled
// for either reason must actually reject input, not just look greyed
// -- setting the real `disabled` attribute (not just a CSS class)
// is what accomplishes that; the class is purely the visual half (see
// style.css's own .sub-options.disabled rule).
//
// Called from renderRecordState (covers the `locked` trigger, and
// keeps this correct on first render/page load) AND from each master
// checkbox's own change listener (covers the "master just got
// toggled" trigger without waiting on a round trip to Python and
// back -- same "instant local reveal", no round-trip, reasoning as
// record-opt-screen-record's own identical change listener above).
function syncMouseKeyboardSubOptions(locked) {
  const mouseMasterChecked = $("record-opt-mouse-events").checked;
  const keyboardMasterChecked = $("record-opt-keyboard-events").checked;

  const mouseSubDisabled = locked || !mouseMasterChecked;
  $("record-opt-mouse-movements").disabled = mouseSubDisabled;
  $("record-opt-click-delays").disabled = mouseSubDisabled;
  $("mouse-events-sub-options").classList.toggle("disabled", !mouseMasterChecked);

  const keyboardSubDisabled = locked || !keyboardMasterChecked;
  $("record-opt-keyboard-delays").disabled = keyboardSubDisabled;
  $("keyboard-events-sub-options").classList.toggle("disabled", !keyboardMasterChecked);
}

function renderRecordState(state) {
  _lastRecordState = state;
  $("record-btn").disabled = !state.recordBtnEnabled;
  $("stop-record-btn").disabled = !state.stopBtnEnabled;
  $("cancel-record-btn").disabled = !state.cancelBtnEnabled;
  $("pause-resume-record-btn").disabled = !state.pauseResumeBtnEnabled;
  $("pause-resume-record-btn").textContent = state.recordPaused ? "RESUME" : "PAUSE";
  $("create-task-btn").disabled = !state.createTaskBtnEnabled;
  $("record-status").textContent = state.statusText || "";
  setFieldError("record-field-error", state.errorText || "");
  setFieldError("create-task-error", state.createTaskError || "");
  showToast("create-task-toast", state.createTaskToast);
  setCountdown($("record-countdown"), state.countdownValue);
  showToast("cancel-record-toast", state.cancelToast);
  showToast("record-save-toast", state.saveToast);
  recordScreenTaskList = state.taskList || [];

  const locked = state.recording || state.countingDown || state.createTaskActive;
  $("name-of-task").disabled = locked;
  $("delay-before").disabled = locked;
  $("delay-after").disabled = locked;
  $("record-opt-mouse-movements").disabled = locked;
  $("record-opt-click-delays").disabled = locked;
  $("record-opt-keyboard-delays").disabled = locked;
  $("record-opt-other-delays").disabled = locked;
  $("record-opt-include-delay-before").disabled = locked;
  $("record-opt-include-delay-after").disabled = locked;

  // Record mouse/keyboard events (master switches) + their own nested
  // sub-options -- disabled outright once locked, same as every other
  // option above; independently, each master's OWN sub-options are
  // also disabled/greyed whenever that master itself is unchecked,
  // regardless of locked -- see syncMouseKeyboardSubOptions's own
  // docstring for why this needs recomputing here (not just in the
  // master checkboxes' own change listeners) too.
  $("record-opt-mouse-events").disabled = locked;
  $("record-opt-keyboard-events").disabled = locked;
  syncMouseKeyboardSubOptions(locked);

  // Screen-record checkbox + its sub-options: disabled only once
  // recording/counting down starts (mid-recording changes would be
  // meaningless -- the ScreenRecorder Python already started with
  // whatever was set at Record time). Deliberately NOT also disabled
  // when ffmpeg is missing: the user should still be able to check the
  // box, see its sub-options, and set up their preferred audio/
  // framerate/quality ahead of installing ffmpeg -- the actual "block"
  // (per this feature's own block-not-silently-skip design) happens
  // when Record is pressed with the box checked and ffmpeg still
  // missing (see begin_record), not by hiding the controls entirely.
  const screenRecordCheckbox = $("record-opt-screen-record");
  screenRecordCheckbox.disabled = locked;
  if (document.activeElement !== screenRecordCheckbox) {
    screenRecordCheckbox.checked = state.screenRecordEnabled;
  }
  $("screen-record-warning").textContent = state.screenRecordWarning || "";

  const subOptionsVisible = screenRecordCheckbox.checked;
  $("screen-record-sub-options").classList.toggle("hidden", !subOptionsVisible);
  // Contextual, not global: only worth mentioning once the user has
  // actually turned the feature on.
  renderFfmpegAvailability(state, subOptionsVisible);
  document.querySelectorAll('input[name="audio-mode"]').forEach((el) => {
    el.disabled = locked;
    if (document.activeElement !== el) el.checked = (el.value === state.audioMode);
  });
  $("record-framerate").disabled = locked;
  $("record-quality").disabled = locked;

  renderMicDeviceList(state.microphones || [], state.micDeviceIndex, locked);
  syncMicDeviceBlockVisibility();

  if (document.activeElement !== $("record-framerate")) {
    $("record-framerate").min = state.framerateMin || 5;
    $("record-framerate").max = state.framerateMax || 60;
    $("record-framerate").value = state.framerate || 15;
  }
  $("record-framerate-value").textContent = $("record-framerate").value;

  const qualityLabels = state.qualityLabels && state.qualityLabels.length
    ? state.qualityLabels : QUALITY_LABELS_FALLBACK;
  lastQualityLabels = qualityLabels;
  if (document.activeElement !== $("record-quality")) {
    $("record-quality").max = qualityLabels.length - 1;
    $("record-quality").value = state.qualityIndex ?? 2;
  }
  $("record-quality-value").textContent = qualityLabels[$("record-quality").value] || "";

  // Screen IR checkbox + its sub-options -- same "disabled once
  // recording/counting down starts" lock as the screen-record block
  // above (the values only matter at the moment a step gets captured,
  // via _pending_screen_ir_*/_pending_ocr_* on the Python side, so
  // there's nothing useful to change mid-recording anyway). The
  // checkbox does NOT gate whether the hotkey itself works (see
  // _hotkey_screen_ir_toggle's own docstring) -- it's this feature's
  // settings/documentation panel, shown collapsed until turned on,
  // same pattern as "Screen record for debugging" above. One
  // checkbox now covers BOTH sets of defaults (appearance-match and
  // text-match) together -- Option A means match type is chosen
  // per-step, inside the wizard itself, not by which of two separate
  // checkboxes/hotkeys was used to start it, so there's no longer a
  // separate "OCR text on screen recognition" checkbox of its own to
  // gate the text-match defaults independently.
  const screenIRCheckbox = $("record-opt-screen-ir");
  screenIRCheckbox.disabled = locked;
  if (document.activeElement !== screenIRCheckbox) {
    screenIRCheckbox.checked = state.screenIREnabled;
  }
  $("screen-ir-sub-options").classList.toggle("hidden", !screenIRCheckbox.checked);
  const confidenceEl = $("screen-ir-confidence");
  const timeoutEl = $("screen-ir-timeout");
  const pollEl = $("screen-ir-poll");
  [confidenceEl, timeoutEl, pollEl].forEach((el) => { el.disabled = locked; });
  if (document.activeElement !== confidenceEl) {
    confidenceEl.value = state.screenIRConfidence ?? 0.85;
  }
  $("screen-ir-confidence-value").textContent = confidenceEl.value;
  if (document.activeElement !== timeoutEl) {
    timeoutEl.value = state.screenIRTimeoutMs ?? 5000;
  }
  if (document.activeElement !== pollEl) {
    pollEl.value = state.screenIRPollMs ?? 200;
  }
  $("screen-ir-active-note").classList.toggle("hidden", !state.screenIRActive);

  // Text-match defaults -- same shared checkbox as the appearance-
  // match block just above (see that block's own comment); these
  // fields have no checkbox/gating of their own anymore.
  // Handles ocr-tesseract-warning's own visibility itself (see that
  // function's own comments) -- the line that used to just toggle it
  // directly here didn't account for the download button/progress
  // bar that need to show/hide alongside it.
  renderTesseractAvailability(state, screenIRCheckbox.checked);
  const ocrConfidenceEl = $("ocr-confidence");
  const ocrTimeoutEl = $("ocr-timeout");
  const ocrPollEl = $("ocr-poll");
  [ocrConfidenceEl, ocrTimeoutEl, ocrPollEl].forEach((el) => { el.disabled = locked; });
  if (document.activeElement !== ocrConfidenceEl) {
    ocrConfidenceEl.value = state.ocrConfidence ?? 0.75;
  }
  $("ocr-confidence-value").textContent = ocrConfidenceEl.value;
  if (document.activeElement !== ocrTimeoutEl) {
    ocrTimeoutEl.value = state.ocrTimeoutMs ?? 10000;
  }
  if (document.activeElement !== ocrPollEl) {
    ocrPollEl.value = state.ocrPollMs ?? 300;
  }

  const dot = $("nav-record-dot");
  dot.classList.toggle("pulse-accent", state.recording || state.countingDown);
}
window.renderRecordState = renderRecordState;

function renderMicDeviceList(microphones, selectedIndex, locked) {
  const container = $("mic-device-list");
  // Only rebuild the DOM when the device set actually changed --
  // rebuilding on every state push (which happens constantly during
  // countdown/recording) would steal focus and reset scroll position
  // for no reason, since the device list itself basically never
  // changes mid-session.
  const signature = microphones.map((m) => m.index).join(",");
  if (container.dataset.signature !== signature) {
    container.innerHTML = "";
    microphones.forEach((mic) => {
      const row = document.createElement("label");
      row.className = "radio-row";
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "mic-device";
      input.value = String(mic.index);
      input.addEventListener("change", pushScreenRecordOptions);
      row.appendChild(input);
      row.appendChild(document.createTextNode(
        mic.name + (mic.is_default ? " (system default)" : "")));
      container.appendChild(row);
    });
    container.dataset.signature = signature;
  }
  container.querySelectorAll('input[name="mic-device"]').forEach((el) => {
    el.disabled = locked;
    if (document.activeElement !== el) {
      el.checked = (Number(el.value) === selectedIndex);
    }
  });
}

function syncMicDeviceBlockVisibility() {
  // "both" also records the microphone (alongside internal audio), so
  // it needs the same device picker "microphone" alone does.
  const micNeeded = $("audio-mode-microphone").checked || $("audio-mode-both").checked;
  $("mic-device-block").classList.toggle("hidden", !micNeeded);
}

function pushScreenRecordOptions() {
  const audioModeEl = document.querySelector('input[name="audio-mode"]:checked');
  const micDeviceEl = document.querySelector('input[name="mic-device"]:checked');
  pywebview.api.set_screen_record_options(
    $("record-opt-screen-record").checked,
    audioModeEl ? audioModeEl.value : "internal",
    micDeviceEl ? Number(micDeviceEl.value) : null,
    Number($("record-framerate").value),
    Number($("record-quality").value),
  );
}

function pushScreenIROptions() {
  pywebview.api.set_screen_ir_options(
    $("record-opt-screen-ir").checked,
    Number($("screen-ir-confidence").value),
    Number($("screen-ir-timeout").value),
    Number($("screen-ir-poll").value),
  );
}

function pushOcrOptions() {
  pywebview.api.set_ocr_options(
    // No separate checkbox of its own anymore -- see renderRecordState's
    // own comment for the "one checkbox now covers both" reasoning;
    // this positional argument is otherwise unused Python-side now
    // (see set_ocr_options' own docstring), so the shared checkbox's
    // state is as reasonable a value as any to still send.
    $("record-opt-screen-ir").checked,
    Number($("ocr-confidence").value),
    Number($("ocr-timeout").value),
    Number($("ocr-poll").value),
  );
}

// True if a task with this exact name (case-insensitive -- matching
// how most people think about "the same name", not exact byte-for-
// byte casing) already exists in the current task list.
function taskNameCollides(name) {
  const normalized = (name || "").trim().toLowerCase();
  if (!normalized) return false;
  return recordScreenTaskList.some((t) => (t.name || "").trim().toLowerCase() === normalized);
}

function beginRecord() {
  const name = $("name-of-task").value;
  const delayBefore = $("delay-before").value;
  const delayAfter = $("delay-after").value;

  function actuallyRecord() {
    pywebview.api.begin_record(
      name, delayBefore, delayAfter,
      $("record-opt-mouse-movements").checked,
      $("record-opt-click-delays").checked,
      $("record-opt-keyboard-delays").checked,
      $("record-opt-include-delay-before").checked,
      $("record-opt-include-delay-after").checked,
      $("record-priority").value,
      $("record-allow-interrupt").checked,
      $("record-opt-mouse-events").checked,
      $("record-opt-keyboard-events").checked,
      $("record-opt-other-delays").checked,
    );
  }

  if (taskNameCollides(name)) {
    showConfirmDialog(
      `A task named '${name.trim()}' already exists. Continuing will overwrite it with `
      + "this new recording -- its previous content will be permanently replaced. Continue?",
      { title: "Overwrite existing task?", confirmLabel: "Overwrite", danger: true },
    ).then((proceed) => {
      if (proceed) {
        actuallyRecord();
      } else {
        // Confirmed real bug: guardedClick already disabled record-btn
        // the instant it was clicked, BEFORE this async confirm dialog
        // ever showed. Declining here means actuallyRecord() (and so
        // begin_record() itself) never runs at all -- no real backend
        // state push ever arrives to re-enable the button through the
        // normal renderRecordState path. Left alone, it stayed
        // disabled until guardedClick's own safety-net timeout
        // eventually fired -- which, for this specific button, is
        // calibrated to the CURRENT delay-before-recording field (see
        // that guardedClick call site: (delaySeconds + 15) * 1000,
        // 25s+ at the default 10s delay) -- a long, confusing "stuck"
        // button for something that should resolve instantly.
        // Explicitly re-enabling it here, right where the button's own
        // "an action is about to happen" assumption turns out to be
        // wrong, fixes that at the actual point of the problem instead
        // of waiting on the safety net meant for a genuinely different
        // failure mode (a dropped/hung response).
        $("record-btn").disabled = false;
      }
    });
  } else {
    actuallyRecord();
  }
}
window.beginRecord = beginRecord;

// Builds a task with no recorded actions at all -- just the Name/
// Delay before/after fields above, reused directly rather than a
// separate form, since they're the exact same fields a blank task
// needs and are already sitting right here. Recording-specific
// options (mouse/click/keyboard capture, screen recording, ...) don't
// apply to a task with nothing recorded, so they're disabled while
// this is in flight rather than shown as if they matter -- see
// renderRecordState's own `locked` handling just below, which this
// piggybacks on directly rather than duplicating. See webui_app.py's
// create_blank_task for the backend side and why it's guarded against
// running at the same time as an actual recording.
function createBlankTask() {
  const name = $("name-of-task").value;
  const delayBefore = $("delay-before").value;
  const delayAfter = $("delay-after").value;

  function actuallyCreate(overwriteConfirmed) {
    pywebview.api.create_blank_task(
      name, delayBefore, delayAfter, $("record-priority").value,
      $("record-allow-interrupt").checked, overwriteConfirmed);
  }

  if (taskNameCollides(name)) {
    showConfirmDialog(
      `A task named '${name.trim()}' already exists. Continuing will overwrite it with `
      + "this new blank task -- its previous content will be permanently replaced. Continue?",
      { title: "Overwrite existing task?", confirmLabel: "Overwrite", danger: true },
    ).then((proceed) => {
      if (proceed) {
        actuallyCreate(true);
      } else {
        // Same confirmed bug/fix as beginRecord's own identical
        // decline branch -- see that function's own comment for the
        // full "why" (in short: guardedClick already disabled
        // create-task-btn before this async dialog even showed, and
        // declining here means create_blank_task() never runs, so
        // nothing else re-enables it before its own safety-net
        // timeout eventually would).
        $("create-task-btn").disabled = false;
      }
    });
  } else {
    actuallyCreate(false);
  }
}

function stopRecord() {
  pywebview.api.stop_record();
}

function pauseResumeRecord() {
  pywebview.api.pause_resume_record();
}

function cancelRecord() {
  pywebview.api.cancel_record().then((result) => {
    if (result && result.ok) {
      // Cancel is the one action that resets the form back to blank --
      // Stop deliberately leaves it as-is in case you want to try the
      // same task again right away.
      $("name-of-task").value = "";
      $("delay-before").value = "10";
      $("delay-after").value = "0";
      $("record-priority").value = "low";
      $("record-allow-interrupt").checked = false;
    }
  });
}
window.cancelRecord = cancelRecord;

// -- shared picker (Play / Describe / Edit Task / Queue's Saved Queues) -----
//
// Renders a clickable, numbered, sortable list -- recorded tasks
// (state.taskList, from _discover_recorded_tasks) for Play/Describe/
// Edit, or saved queues (state.queueList, from _discover_saved_queues)
// for Queue. All four read-only-pick-one-from-a-folder lists share this
// exact same component; only what gets called on click differs.

const pickerSortState = {};   // pickerId -> {key: "name"|"date", dir: "asc"|"desc"}
const pickerSearchState = {}; // pickerId -> current search query (lowercased)
const pickerRegistry = {};    // pickerId -> {emptyId, list, selectedPath, onSelect} (for re-sorting/re-filtering in place)

function getPickerSortState(pickerId) {
  if (!pickerSortState[pickerId]) {
    // Newest-first by default -- matches _discover_recorded_tasks'/
    // _discover_saved_queues' own default ordering, so the initial
    // render needs no client-side re-sort to already look right.
    pickerSortState[pickerId] = { key: "date", dir: "desc" };
  }
  return pickerSortState[pickerId];
}

function getPickerSearchQuery(pickerId) {
  return pickerSearchState[pickerId] || "";
}

function setPickerSearchQuery(pickerId, query) {
  pickerSearchState[pickerId] = query;
  // Keep every search-input/clear-button pair sharing this pickerId in
  // sync -- Manage's own tasks/queues search boxes are driven by a
  // separate code path (see renderManageState below), but Play/
  // Describe/Edit Task/Queue's single-select pickers can, in
  // principle, have more than one control pointing at the same
  // pickerId, so this stays generic rather than assuming exactly one.
  document.querySelectorAll(`.picker-search-input[data-picker="${pickerId}"]`).forEach((el) => {
    if (el.value !== query) el.value = query;
  });
  document.querySelectorAll(`.picker-search-clear[data-picker="${pickerId}"]`).forEach((el) => {
    el.classList.toggle("hidden", query.length === 0);
  });
}

function filterPickerList(list, query) {
  if (!query) return list;
  return list.filter((t) => (t.name || "").toLowerCase().includes(query));
}

function sortPickerList(list, sortState) {
  const items = list.slice();
  items.sort((a, b) => {
    const cmp = sortState.key === "name"
      ? a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true })
      : (a.createdAt || "").localeCompare(b.createdAt || ""); // ISO 8601 sorts correctly as a plain string, time included
    return sortState.dir === "asc" ? cmp : -cmp;
  });
  return items;
}

function updateSortButtonUI(pickerId) {
  const state = getPickerSortState(pickerId);
  document.querySelectorAll(`.sort-controls[data-picker="${pickerId}"] .sort-btn`).forEach((btn) => {
    const isActive = btn.dataset.sortKey === state.key;
    btn.classList.toggle("active", isActive);
    const base = btn.dataset.sortKey === "name" ? "Name" : "Date";
    btn.textContent = isActive ? `${base} ${state.dir === "asc" ? "\u25B2" : "\u25BC"}` : base;
  });
}

function reRenderPickerById(pickerId) {
  // The two Manage pickers (multi-select, checkbox-based) don't go
  // through pickerRegistry/renderPicker like the single-select
  // pickers do -- see renderManagePicker below -- so sort/search
  // events targeting them need to be routed there instead. Same for
  // Schedule's own two multi-select pickers -- see renderSchedulePicker,
  // and Screen Recording's own hybrid (single-select-to-preview, but
  // with its own checkbox-based delete selection) -- see
  // renderScreenRecordingPicker.
  if (pickerId === "manage-tasks-picker") { renderManagePicker("tasks"); return; }
  if (pickerId === "manage-queues-picker") { renderManagePicker("queues"); return; }
  if (pickerId === "schedule-tasks-picker") { renderSchedulePicker("tasks"); return; }
  if (pickerId === "schedule-queues-picker") { renderSchedulePicker("queues"); return; }
  if (pickerId === "screen-recording-picker") { renderScreenRecordingPicker(); return; }
  const reg = pickerRegistry[pickerId];
  if (reg) renderPicker(pickerId, reg.emptyId, reg.list, reg.selectedPath, reg.onSelect);
}

document.addEventListener("click", (e) => {
  const btn = e.target.closest(".sort-btn");
  if (!btn) return;
  const pickerId = btn.closest(".sort-controls").dataset.picker;
  const key = btn.dataset.sortKey;
  const state = getPickerSortState(pickerId);
  if (state.key === key) {
    state.dir = state.dir === "asc" ? "desc" : "asc";
  } else {
    // Sensible default direction per key: A-first for names, newest-
    // first for dates -- matching what someone reaches for first.
    state.key = key;
    state.dir = key === "name" ? "asc" : "desc";
  }
  updateSortButtonUI(pickerId);
  reRenderPickerById(pickerId);
});

// Live, as-you-type filtering -- no submit button, matching the sort
// buttons' own instant/client-side re-render. Delegated on the
// document (rather than bound per-input at render time) since these
// inputs live in static HTML markup, not something renderPicker
// creates/destroys.
document.addEventListener("input", (e) => {
  const input = e.target.closest(".picker-search-input");
  if (!input) return;
  const pickerId = input.dataset.picker;
  setPickerSearchQuery(pickerId, input.value.trim().toLowerCase());
  reRenderPickerById(pickerId);
});

document.addEventListener("click", (e) => {
  const clearBtn = e.target.closest(".picker-search-clear");
  if (!clearBtn) return;
  const pickerId = clearBtn.dataset.picker;
  document.querySelectorAll(`.picker-search-input[data-picker="${pickerId}"]`).forEach((el) => {
    el.value = "";
  });
  setPickerSearchQuery(pickerId, "");
  reRenderPickerById(pickerId);
});

function formatPickerDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  return d.toLocaleString(undefined, {
    year: "numeric", month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

// Task/queue priority tag -- shown wherever a task or queue is listed
// (Play/Describe/Edit Task's own single-select pickers via
// renderPicker, Schedule/Manage's own multi-select checkbox lists,
// Queue's own entry rows) so priority is visible everywhere it
// affects behavior, not just on the Record/Edit Task screens where
// it's actually set. Reads directly off whatever object was handed
// to it (t.priority) -- every one of _recorded_tasks_cache/
// _saved_queues_cache's own entries already carries this (see
// webui_app.py's own _discover_recorded_tasks/_discover_saved_queues),
// falling back to "low" for anything saved before this field existed,
// the same default the backend itself already applies.
const PRIORITY_LABELS = { extreme: "Extreme", high: "High", medium: "Medium", low: "Low" };

function createPriorityTag(priority) {
  const level = PRIORITY_LABELS[priority] ? priority : "low";
  const tag = document.createElement("span");
  tag.className = `priority-tag priority-tag-${level}`;
  tag.textContent = PRIORITY_LABELS[level];
  return tag;
}

// A small, optional companion indicator for tasks that opted in to
// tier-2 preemption (see task.py's own allow_interrupt docstring) --
// null (nothing appended) for the common case where it's off, so this
// never adds visual noise to a list mostly full of tasks that never
// touched that checkbox. Queues never have this (preemption v1 is
// task-only -- see _preemption_watcher's own docstring), so callers
// working with queue entries simply never call this at all.
function createInterruptibleBadge(allowInterrupt) {
  if (!allowInterrupt) return null;
  const badge = document.createElement("span");
  badge.className = "interruptible-badge";
  badge.title = "Can be interrupted mid-run by a higher-priority scheduled item";
  badge.textContent = "\u26A1"; // lightning bolt
  return badge;
}

function renderPicker(pickerId, emptyId, rawList, selectedPath, onSelect) {
  pickerRegistry[pickerId] = { emptyId, list: rawList || [], selectedPath, onSelect };
  updateSortButtonUI(pickerId);

  const picker = $(pickerId);
  const empty = $(emptyId);
  const query = getPickerSearchQuery(pickerId);
  const filtered = filterPickerList(rawList || [], query);
  const list = sortPickerList(filtered, getPickerSortState(pickerId));

  // Distinguish "nothing recorded/saved at all" from "nothing matches
  // the current search" -- the empty-state element's own text swaps
  // between the two rather than always reading e.g. "No recorded
  // tasks yet." while a search with zero results is showing.
  const totalCount = (rawList || []).length;
  if (empty.dataset.baseText === undefined) {
    empty.dataset.baseText = empty.textContent;
  }
  empty.textContent = (totalCount > 0 && query)
    ? `No tasks or queues match "${query}".`
    : empty.dataset.baseText;
  empty.classList.toggle("hidden", list.length > 0);
  picker.classList.toggle("hidden", list.length === 0);

  // Signature includes sort order and the search query, not just
  // membership -- the same set of items in a different order (or
  // filtered down to a different subset) still needs a DOM rebuild.
  const signature = query + "|" + list.map((t) => t.path).join("|");
  if (picker.dataset.signature !== signature) {
    picker.innerHTML = "";
    list.forEach((t, i) => {
      const item = document.createElement("div");
      item.className = "task-picker-item";
      item.dataset.path = t.path;
      const number = document.createElement("div");
      number.className = "task-picker-item-number";
      number.textContent = `${i + 1}.`;
      const name = document.createElement("div");
      name.className = "task-picker-item-name";
      name.textContent = t.name;
      const date = document.createElement("div");
      date.className = "task-picker-item-date";
      date.textContent = formatPickerDate(t.createdAt);
      item.appendChild(number);
      item.appendChild(name);
      item.appendChild(createPriorityTag(t.priority));
      const interruptBadge = createInterruptibleBadge(t.allowInterrupt);
      if (interruptBadge) item.appendChild(interruptBadge);
      item.appendChild(date);
      item.addEventListener("click", () => onSelect(t.path));
      picker.appendChild(item);
    });
    picker.dataset.signature = signature;
  }
  picker.querySelectorAll(".task-picker-item").forEach((el) => {
    el.classList.toggle("selected", el.dataset.path === selectedPath);
  });
}

// -- PLAY section ------------------------------------------------------------

const PLAY_LOOP_FIELD_IDS = ["repeat-count"];

const DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

// Fills in (or clears) the read-only day-name field next to a
// Day/Month/Year group -- this field is never itself typed into (see
// its readonly attribute in index.html), only ever computed from
// whatever's in the three fields beside it, the instant any of them
// changes. `prefix` identifies which group, e.g. "schedule-start" or
// "schedule-stop" (see the Schedule section, the only place these
// fields live now).
function updateDayNameField(prefix) {
  const dayStr = $(`${prefix}-day`).value;
  const monthStr = $(`${prefix}-month`).value;
  const yearStr = $(`${prefix}-year`).value;
  const nameField = $(`${prefix}-day-name`);

  if (!dayStr || !monthStr || !yearStr) {
    nameField.value = "";
    return;
  }
  const day = Number(dayStr), month = Number(monthStr), year = Number(yearStr);
  if (!Number.isInteger(day) || !Number.isInteger(month) || !Number.isInteger(year)) {
    nameField.value = "";
    return;
  }
  const d = new Date(year, month - 1, day);
  // JS's Date silently rolls an invalid combination over into the
  // next valid one instead of rejecting it (e.g. Feb 30 becomes Mar
  // 2) -- checking the round trip is what catches that here, mirroring
  // the backend's own parse_date_fields, which rejects the exact same
  // invalid combinations via Python's date() constructor. Left blank
  // (not an error message -- this field only ever shows a name or
  // nothing) since the backend's own field-error box is what actually
  // reports "that's not a real date" once the person tries to use it.
  if (d.getFullYear() !== year || d.getMonth() !== month - 1 || d.getDate() !== day) {
    nameField.value = "";
    return;
  }
  nameField.value = DAY_NAMES[d.getDay()];
}

function resetPlayFormFieldsForNewSelection() {
  // Selecting a different task replaces whatever was loaded before --
  // so "how many times to run it" from the *previous* task needs to
  // reset to its default too, not silently carry over and apply to a
  // task it was never actually set for. Server-tracked errors/toasts
  // already reset on the backend (see _load_play_task) and arrive via
  // the next state push; this only needs to cover the one field that
  // lives purely client-side (start/stop scheduling now lives
  // entirely in the Schedule section instead -- see that section's
  // own reset logic).
  $("repeat-count").value = "1";
}

// -- Play section: "Create" moved to the Record section (it reuses
// Record's own Name/Delay fields directly instead of a separate form)
// -- see createBlankTask/renderRecordState below.

// Formats a count of (possibly fractional) seconds as HH:MM:SS,
// clamped to 0 -- shared by the screen-recording countdown below and
// nothing else yet, but kept generic (not tied to that one field)
// since "a duration as HH:MM:SS" is a plain enough need something
// else here will likely want later too.
function formatCountdownHMS(totalSeconds) {
  const clamped = Math.max(0, Math.round(totalSeconds));
  const h = Math.floor(clamped / 3600);
  const m = Math.floor((clamped % 3600) / 60);
  const s = clamped % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(h)}:${pad(m)}:${pad(s)}`;
}

// Play's own "screen recording in progress" panel -- started-at/
// ending-at/time-remaining, live during a task's Start/Stop Screen
// Recording special-action pair (see webui_app.py's on_step, which
// detects the pair and computes the expected duration from the task's
// own recorded timing). Ticks its "time remaining" field once a
// second entirely client-side, from a start timestamp + duration the
// backend only ever needs to send once (when the recording begins),
// rather than the backend re-pushing a fresh countdown string every
// second the way Schedule's own worker thread does for its "time
// remaining" column -- there's no equivalent free-running background
// thread here to drive that (the play worker thread is busy actually
// executing the task's events, not idling in a tick loop), and
// there's no need for one: a plain client-side setInterval computing
// "target time minus now" is simpler and exactly as accurate.
let _playScreenRecordingTicker = null;

function renderPlayScreenRecordingProgress(state) {
  const block = $("play-screen-recording-block");
  if (!state.screenRecordingActive) {
    if (_playScreenRecordingTicker !== null) {
      clearInterval(_playScreenRecordingTicker);
      _playScreenRecordingTicker = null;
    }
    block.classList.add("hidden");
    return;
  }

  block.classList.remove("hidden");
  const startedAt = new Date(state.screenRecordingStartedAt);
  const durationSeconds = state.screenRecordingDurationSeconds;
  const endingAt = durationSeconds != null
    ? new Date(startedAt.getTime() + durationSeconds * 1000) : null;

  const timeFmt = (d) => d.toLocaleTimeString([], { hour12: false });
  $("play-screen-recording-started-at").value = timeFmt(startedAt);
  $("play-screen-recording-ending-at").value = endingAt ? timeFmt(endingAt) : "Unknown";

  const tick = () => {
    if (!endingAt) {
      $("play-screen-recording-remaining").value = "Unknown";
      return;
    }
    const remainingSeconds = (endingAt.getTime() - Date.now()) / 1000;
    $("play-screen-recording-remaining").value = formatCountdownHMS(remainingSeconds);
  };
  tick();

  // Only (re)start the ticker once, on the transition into "active" --
  // renderPlayState/this function both fire on *every* state push
  // (a new action starting, a loop counter changing, ...), not just
  // when the recording itself starts, and starting a fresh
  // setInterval on every single one of those would pile up duplicate
  // tickers and never actually be a clean 1-second cadence.
  if (_playScreenRecordingTicker === null) {
    _playScreenRecordingTicker = setInterval(tick, 1000);
  }
}

function renderPlayState(state) {
  setFieldError("play-select-error", state.selectError || "");
  showToast("play-select-toast", state.selectToast);
  // Shown regardless of state.loaded (checked further below) --
  // unload always transitions loaded -> not-loaded, so this has to be
  // handled before that early return or the message confirming the
  // unload would never actually appear.
  showToast("play-unload-toast", state.unloadToast, 2500, "info");
  renderPicker("play-task-picker", "play-task-picker-empty",
    state.taskList, state.loadedPath, (path) => {
      resetPlayFormFieldsForNewSelection();
      pywebview.api.select_play_task_by_path(path);
    });
  $("play-task-picker").classList.toggle("locked", !state.selectBtnEnabled);

  // -- Playback tuning (click delay / speed / focus check) -- rendered
  // unconditionally, before the "not loaded -> return early" check
  // below, since these controls are usable whether or not a task
  // happens to be loaded right now (see _play_state_dict's own base
  // dict). Same "don't clobber what the user is mid-dragging" guard
  // record-framerate/record-quality already use.
  if (document.activeElement !== $("playback-settle-ms")) {
    $("playback-settle-ms").min = state.playbackMinSettleMs ?? 0;
    $("playback-settle-ms").max = state.playbackMaxSettleMs ?? 500;
    $("playback-settle-ms").value = state.playbackSettleMs ?? 30;
  }
  $("playback-settle-ms-value").textContent = $("playback-settle-ms").value;

  if (document.activeElement !== $("playback-speed")) {
    $("playback-speed").min = state.playbackMinSpeed ?? 0.1;
    $("playback-speed").max = state.playbackMaxSpeed ?? 5;
    $("playback-speed").value = state.playbackSpeed ?? 1;
  }
  $("playback-speed-value").textContent = Number($("playback-speed").value).toFixed(1);

  if (document.activeElement !== $("playback-verify-focus")) {
    $("playback-verify-focus").checked = !!state.playbackVerifyFocus;
  }
  if (document.activeElement !== $("playback-restore-window-state")) {
    $("playback-restore-window-state").checked = !!state.playbackRestoreWindowState;
  }

  $("playback-settle-ms").disabled = !state.playbackSettingsEditable;
  $("playback-speed").disabled = !state.playbackSettingsEditable;
  $("playback-verify-focus").disabled = !state.playbackSettingsEditable;
  $("playback-restore-window-state").disabled = !state.playbackSettingsEditable;
  $("save-playback-settings-btn").disabled = !state.playbackSettingsEditable;
  $("reset-playback-settings-btn").disabled = !state.playbackSettingsEditable;
  setFieldError("playback-settings-error", state.playbackSettingsError || "");
  showToast("playback-settings-toast", state.playbackSettingsToast);

  $("play-empty-state").classList.toggle("hidden", state.loaded);
  $("play-loaded-state").classList.toggle("hidden", !state.loaded);

  const dot = $("nav-play-dot");
  dot.classList.toggle("pulse-success", !!state.playing);

  setFieldError("repeat-count-error", state.repeatCountError || "");

  if (!state.loaded) return;

  $("play-ro-name").value = state.taskName;
  // "(not applied on playback)" when the task was recorded with
  // "Include delay before/after recording in recording" unchecked --
  // the number itself is still shown as-is (it's still true metadata
  // about how this task was recorded; the field's own label already
  // says "(seconds)"), but this makes clear it won't actually produce
  // a wait when the task plays.
  $("play-ro-delay-before").value = state.delayBefore
    + (state.includeDelayBefore === false ? " (not applied on playback)" : "");
  $("play-ro-delay-after").value = state.delayAfter
    + (state.includeDelayAfter === false ? " (not applied on playback)" : "");

  $("play-btn").disabled = !state.playBtnEnabled;
  $("stop-play-btn").disabled = !state.stopBtnEnabled;
  $("save-to-queue-btn").disabled = !state.saveToQueueBtnEnabled;
  $("play-status").textContent = state.statusText || "";
  setCountdown($("play-countdown"), state.countdownValue);
  showToast("queue-toast", state.queueToast);

  $("preview-btn").disabled = !state.previewBtnEnabled;
  setFieldError("preview-select-error", state.previewSelectError || "");

  $("play-focus-wait").classList.toggle("hidden", !state.focusWaitText);
  $("play-focus-wait").textContent = state.focusWaitText || "";

  // Stays visible for as long as Preview is actually running, plus a
  // little extra while its one-shot "Preview finished." toast is
  // still showing -- see previewFinishedToast's own docstring in
  // webui_app.py. Once that toast clears itself (a later push with
  // previewFinishedToast back to ""), this hides again.
  $("preview-panel").classList.toggle("hidden", !state.previewActive && !state.previewFinishedToast);
  $("preview-next-btn").disabled = !state.previewActive;
  $("preview-stop-btn").disabled = !state.previewActive;
  showToast("preview-finished-toast", state.previewFinishedToast);
  if (state.previewActive || state.previewFinishedToast) {
    renderPreviewProgress(state);
  }

  const pauseBtn = $("pause-resume-play-btn");
  pauseBtn.disabled = !state.pauseResumeBtnEnabled;
  if (state.paused) {
    pauseBtn.textContent = "RESUME";
    pauseBtn.classList.remove("btn-neutral");
    pauseBtn.classList.add("btn-success");
  } else {
    pauseBtn.textContent = "PAUSE";
    pauseBtn.classList.remove("btn-success");
    pauseBtn.classList.add("btn-neutral");
  }
  showToast("pause-resume-play-toast", state.pauseToast);

  // Loop config field is locked for the entire session, matching how
  // Schedule's own fields lock while a scheduled run is in progress --
  // Play's own form only has "Number of times" left now (start/stop
  // day/time moved to the Schedule section).
  PLAY_LOOP_FIELD_IDS.forEach((id) => { $(id).disabled = state.playing; });

  const loopEl = $("play-loop-counter");
  if (state.loopTotal > 1) {
    loopEl.textContent = `Loop ${state.loopCurrent || 0} of ${state.loopTotal}`;
    loopEl.classList.remove("hidden");
  } else {
    loopEl.classList.add("hidden");
  }

  const startWaitEl = $("play-start-wait-counter");
  if (state.startWaitDisplay) {
    startWaitEl.innerHTML = `Starts in: <strong>${state.startWaitDisplay}</strong>`;
    startWaitEl.classList.remove("hidden");
  } else {
    startWaitEl.classList.add("hidden");
  }

  const stopDeadlineEl = $("play-stop-deadline-counter");
  if (state.stopDeadlineDisplay) {
    stopDeadlineEl.innerHTML = `Auto-stops in: <strong>${state.stopDeadlineDisplay}</strong>`;
    stopDeadlineEl.classList.remove("hidden");
  } else {
    stopDeadlineEl.classList.add("hidden");
  }

  renderPlayScreenRecordingProgress(state);

  renderActionProgress(state);
}
window.renderPlayState = renderPlayState;

// The action list itself only changes when a *different* task gets
// loaded -- rebuilding these DOM nodes on every single progress tick
// (which can fire once per action during fast playback) would be
// wasteful and could flicker, so the list is only rebuilt when the
// underlying text actually differs from what's already rendered;
// every other push just toggles done/current classes on the existing
// elements and auto-scrolls.
let _lastRenderedActionTextsJson = null;

function renderActionProgress(state) {
  const total = state.totalActionsForTask || 0;
  const current = state.currentActionIndex || 0;
  $("play-action-progress").innerHTML = `<strong>${current} / ${total}</strong>`;

  const box = $("play-actions-box");
  const texts = state.actionTexts || [];
  const textsJson = JSON.stringify(texts);

  if (_lastRenderedActionTextsJson !== textsJson) {
    box.innerHTML = "";
    texts.forEach((text, idx) => {
      const line = document.createElement("div");
      line.className = "action-progress-line";
      const textSpan = document.createElement("span");
      textSpan.className = "action-progress-text";
      textSpan.textContent = `${idx + 1}. ${text}`;
      line.appendChild(textSpan);
      // A Screen IR step's own outcome badge -- see below. Created
      // once here (empty) and only its own text/class get updated on
      // every subsequent render, same as done/current below, since
      // WHICH step (if any) has a known outcome changes far more
      // often than the underlying action list itself does.
      const badge = document.createElement("span");
      badge.className = "ir-outcome-badge";
      line.appendChild(badge);
      box.appendChild(line);
    });
    _lastRenderedActionTextsJson = textsJson;
  }

  // {step_index: "found"|"fallback"} for this run's own
  // ImageRecognitionEvent steps -- see webui_app.py's own
  // _play_image_recognition_outcomes docstring. JSON object keys are
  // always strings, but plain-object bracket access auto-coerces a
  // numeric idx the same way, so outcomes[idx] below just works.
  const outcomes = state.imageRecognitionOutcomes || {};
  // Same shape, same step-index scheme, for OcrTextEvent's own
  // equivalent field -- see webui_app.py's own _play_ocr_text_outcomes
  // docstring. A given step index can only ever appear in ONE of
  // these two dicts, never both (a step is either an
  // ImageRecognitionEvent or an OcrTextEvent, never both at once), so
  // the single shared badge element below just checks whichever one
  // actually has an entry for that index.
  const ocrOutcomes = state.ocrTextOutcomes || {};

  let currentEl = null;
  Array.from(box.children).forEach((line, i) => {
    const idx = i + 1;
    line.classList.toggle("done", idx <= current);
    const isCurrent = idx === current;
    line.classList.toggle("current", isCurrent);
    if (isCurrent) currentEl = line;

    const badge = line.querySelector(".ir-outcome-badge");
    if (badge) {
      const outcome = outcomes[idx] ?? ocrOutcomes[idx];
      if (outcome === "found") {
        badge.textContent = " (Found)";
        badge.className = "ir-outcome-badge ir-found";
      } else if (outcome === "fallback") {
        badge.textContent = " (Not found \u2014 used static coordinates)";
        badge.className = "ir-outcome-badge ir-fallback";
      } else {
        badge.textContent = "";
        badge.className = "ir-outcome-badge";
      }
    }
  });
  if (currentEl) {
    currentEl.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

// Same rebuild-only-when-changed strategy as renderActionProgress
// above, kept as its own separate function (rather than a shared
// helper) and its own separate memoization variable -- Preview and a
// real Play run are two independent sessions with their own DOM
// elements (#preview-actions-box vs #play-actions-box) and can be
// mid-run at completely different points in the same task, so their
// "what's already rendered" caches must never be shared.
let _lastRenderedPreviewActionTextsJson = null;

function renderPreviewProgress(state) {
  const total = state.previewTotalSteps || 0;
  const current = state.previewCurrentIndex || 0;
  $("preview-progress").innerHTML = `<strong>${current} / ${total}</strong>`;

  const box = $("preview-actions-box");
  const texts = state.previewActionTexts || [];
  const textsJson = JSON.stringify(texts);

  if (_lastRenderedPreviewActionTextsJson !== textsJson) {
    box.innerHTML = "";
    texts.forEach((text, idx) => {
      const line = document.createElement("div");
      line.className = "action-progress-line";
      line.textContent = `${idx + 1}. ${text}`;
      box.appendChild(line);
    });
    _lastRenderedPreviewActionTextsJson = textsJson;
  }

  let currentEl = null;
  Array.from(box.children).forEach((line, i) => {
    const idx = i + 1;
    line.classList.toggle("done", idx <= current);
    const isCurrent = idx === current;
    line.classList.toggle("current", isCurrent);
    if (isCurrent) currentEl = line;
  });
  if (currentEl) {
    currentEl.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  $("preview-focus-wait").classList.toggle("hidden", !state.previewFocusWaitText);
  $("preview-focus-wait").textContent = state.previewFocusWaitText || "";
}

function beginPlay() {
  // Play's own form only ever collects "how many times" now -- see
  // begin_play's own docstring for why every other (now-removed)
  // param defaults to blank/immediate on the backend.
  const repeatCount = $("repeat-count").value;
  pywebview.api.begin_play(repeatCount);
}
window.beginPlay = beginPlay;

function stopPlay() {
  pywebview.api.stop_play();
}

function pauseResumePlay() {
  pywebview.api.pause_resume_play();
}
window.pauseResumePlay = pauseResumePlay;

function saveToQueue() {
  // Same simplification as beginPlay above -- see
  // save_current_to_queue's own docstring.
  const repeatCount = $("repeat-count").value;
  pywebview.api.save_current_to_queue(repeatCount);
}
window.saveToQueue = saveToQueue;

// -- Preview (dry-run step-through of the loaded Play task) ------------------

function beginPreview() {
  pywebview.api.begin_preview();
}

function previewNextStep() {
  pywebview.api.preview_next_step();
}

function stopPreview() {
  pywebview.api.stop_preview();
}

// -- Playback tuning (click delay / speed / focus check) ---------------------

function savePlaybackSettings() {
  const settleMs = $("playback-settle-ms").value;
  const speed = $("playback-speed").value;
  const verifyFocus = $("playback-verify-focus").checked;
  const restoreWindowState = $("playback-restore-window-state").checked;
  pywebview.api.save_playback_settings(settleMs, speed, verifyFocus, restoreWindowState);
}

function resetPlaybackSettings() {
  pywebview.api.reset_playback_settings();
}

// -- DESCRIBE section --------------------------------------------------------

// Shared by Edit Task's and Describe's own debug-recording preview --
// both use the exact same element-naming convention (`${prefix}-video`,
// `${prefix}-video-block`, `${prefix}-video-open-link`), just with a
// different prefix ("edit" / "describe").
function renderDebugVideo(prefix, videoUrl) {
  const hasVideo = !!videoUrl;
  $(`${prefix}-video-block`).classList.toggle("hidden", !hasVideo);
  if (!hasVideo) return;
  const video = $(`${prefix}-video`);
  // Only reassign src (which restarts playback) when it actually
  // changed -- this render function fires on every edit/refresh, not
  // just on load.
  if (video.dataset.src !== videoUrl) {
    video.src = videoUrl;
    video.dataset.src = videoUrl;
  }
  $(`${prefix}-video-open-link`).href = videoUrl;
}

// Jumps the Describe screen's debug-recording preview to an exact
// moment -- called from a timestamp link built in renderDescribeActions
// below. Scrolls the video into view too: clicking a timestamp deep in
// a long action list shouldn't also require manually scrolling down
// just to see the seek actually happened.
function seekDescribeVideoTo(seconds) {
  const video = $("describe-video");
  if (!video || !video.dataset.src) return;
  video.currentTime = seconds;
  video.scrollIntoView({ behavior: "smooth", block: "center" });
}

// Builds the Recorded Actions box from structured per-line data (see
// webui_app.py's format_steps_structured) instead of one plain-text
// blob -- each real action (not a "Wait/delay of ..." line, which
// spans a duration rather than being a single instant) gets its own
// clickable start-timestamp at the end of its line, wired to
// seekDescribeVideoTo above.
// -- Recorded Actions filter (Describe screen) --------------------------------
// Client-side only: filtering doesn't need a backend round-trip since
// state.actionsStructured (see webui_app.py's own _describe_state_dict)
// already carries every entry's eventType -- toggling a checkbox just
// re-renders from the same data already in memory.

let describeAllEntries = [];       // full, unfiltered actionsStructured from the last push
let describeFilterEnabled = null;  // Set of enabled eventType values, or null = "no filter, show everything"

function renderDescribeActions(entries) {
  describeAllEntries = entries || [];
  const box = $("describe-actions-box");
  box.innerHTML = "";

  const visibleEntries = describeFilterEnabled
    ? describeAllEntries.filter((e) => describeFilterEnabled.has(e.eventType))
    : describeAllEntries;

  const nothingVisible = describeAllEntries.length > 0 && visibleEntries.length === 0;
  $("describe-filter-empty").classList.toggle("hidden", !nothingVisible);
  box.classList.toggle("hidden", nothingVisible);

  visibleEntries.forEach((entry) => {
    const line = document.createElement("div");
    line.className = "actions-line" + (entry.isWaitLine ? " wait-line" : "");

    const textSpan = document.createElement("span");
    textSpan.className = "actions-line-text";
    let text = `${entry.lineNumber}. ${entry.text}`;
    if (entry.lowConfidence) text += "  (uncertain -- please review)";
    textSpan.textContent = text;
    line.appendChild(textSpan);

    if (entry.timestampSeconds !== null && entry.timestampSeconds !== undefined) {
      const link = document.createElement("a");
      link.className = "actions-timestamp-link";
      link.href = "#";
      link.textContent = entry.timestampLabel;
      link.title = "Jump the recording preview to this moment";
      link.addEventListener("click", (e) => {
        e.preventDefault();
        seekDescribeVideoTo(entry.timestampSeconds);
      });
      line.appendChild(link);
    }
    if (entry.imageRecognitionTemplateUrl) {
      const thumb = document.createElement("img");
      thumb.className = "edit-step-ir-thumb";
      thumb.src = entry.imageRecognitionTemplateUrl;
      thumb.alt = "Recognized element";
      thumb.title = "The element this Screen IR step looks for";
      line.appendChild(document.createElement("br"));
      line.appendChild(thumb);
    }
    box.appendChild(line);
  });
}

function positionDescribeFilterPanel() {
  const trigger = $("describe-filter-btn");
  const panel = $("describe-filter-panel");
  const rect = trigger.getBoundingClientRect();
  // A zero-size rect means the trigger hasn't actually been laid out
  // yet (or was momentarily detached) -- see
  // positionSpecialActionPositionList's own identical guard for why
  // this bails out rather than positioning from bad data.
  if (rect.width <= 0 || rect.height <= 0) return false;

  const viewportWidth = window.innerWidth || document.documentElement.clientWidth || rect.right;
  const viewportHeight = window.innerHeight || document.documentElement.clientHeight || rect.bottom;

  const panelMaxHeight = 260;
  const minUsableHeight = 100;
  const panelWidth = Math.max(200, Math.min(260, viewportWidth - 8));
  const spaceBelow = viewportHeight - rect.bottom;
  const spaceAbove = rect.top;
  const openUpward = spaceBelow < panelMaxHeight + 12 && spaceAbove > spaceBelow;

  // Right-aligned to the trigger (the button sits at the right edge of
  // the actions header), clamped so it always stays fully inside the
  // viewport horizontally.
  const left = Math.min(Math.max(rect.right - panelWidth, 4), Math.max(4, viewportWidth - panelWidth - 4));
  panel.style.left = `${left}px`;
  panel.style.width = `${panelWidth}px`;

  if (openUpward) {
    const maxHeight = Math.max(minUsableHeight, Math.min(panelMaxHeight, spaceAbove - 12));
    panel.style.top = "";
    panel.style.bottom = `${Math.max(4, viewportHeight - rect.top + 6)}px`;
    panel.style.maxHeight = `${maxHeight}px`;
  } else {
    const maxHeight = Math.max(minUsableHeight, Math.min(panelMaxHeight, spaceBelow - 12));
    panel.style.bottom = "";
    panel.style.top = `${Math.min(rect.bottom + 6, viewportHeight - minUsableHeight - 4)}px`;
    panel.style.maxHeight = `${maxHeight}px`;
  }
  return true;
}

function onDescribeFilterOutsideClick(e) {
  const panel = $("describe-filter-panel");
  const btn = $("describe-filter-btn");
  if (panel.contains(e.target) || btn.contains(e.target)) return;
  closeDescribeFilterPanel();
}

function openDescribeFilterPanel() {
  const panel = $("describe-filter-panel");
  // Reparented to <body> for the same reason
  // openSpecialActionPositionList reparents its own list -- see that
  // function's own long comment for the full reasoning (escaping
  // .section-box's overflow clipping reliably across every WebView
  // engine this app might be running under, not just ones that
  // implement position:fixed's spec-correct clipping behavior).
  if (panel.parentElement !== document.body) {
    panel.dataset.homeParentId = panel.parentElement.id;
    document.body.appendChild(panel);
  }
  panel.classList.remove("hidden");
  $("describe-filter-btn").classList.add("open");
  // Positioned twice for the same reason positionSpecialActionPositionList
  // is: avoids a visible flash of an unpositioned panel, and a second
  // pass on the next frame in case the first one read a not-yet-
  // settled layout right after reparenting.
  positionDescribeFilterPanel();
  requestAnimationFrame(() => { positionDescribeFilterPanel(); });
  document.addEventListener("mousedown", onDescribeFilterOutsideClick, true);
}

function closeDescribeFilterPanel() {
  const panel = $("describe-filter-panel");
  panel.classList.add("hidden");
  $("describe-filter-btn").classList.remove("open");
  const homeParent = document.getElementById(panel.dataset.homeParentId || "");
  if (homeParent && panel.parentElement === document.body) {
    homeParent.appendChild(panel);
  }
  document.removeEventListener("mousedown", onDescribeFilterOutsideClick, true);
}

function toggleDescribeFilterPanel() {
  if ($("describe-filter-panel").classList.contains("hidden")) {
    openDescribeFilterPanel();
  } else {
    closeDescribeFilterPanel();
  }
}

function updateDescribeFilterBadge() {
  const container = $("describe-filter-checkboxes");
  const total = container.querySelectorAll("input[type=checkbox]").length;
  const enabledCount = describeFilterEnabled ? describeFilterEnabled.size : total;
  const badge = $("describe-filter-badge");
  if (enabledCount >= total) {
    badge.classList.add("hidden");
    badge.textContent = "";
  } else {
    badge.classList.remove("hidden");
    badge.textContent = String(enabledCount);
  }
}

function onDescribeFilterCheckboxChange() {
  const container = $("describe-filter-checkboxes");
  const checkboxes = Array.from(container.querySelectorAll("input[type=checkbox]"));
  describeFilterEnabled = new Set(
    checkboxes.filter((cb) => cb.checked).map((cb) => cb.dataset.eventType));
  updateDescribeFilterBadge();
  renderDescribeActions(describeAllEntries);
}

function setDescribeFilterAll(enabled) {
  const container = $("describe-filter-checkboxes");
  Array.from(container.querySelectorAll("input[type=checkbox]")).forEach((cb) => {
    cb.checked = enabled;
  });
  onDescribeFilterCheckboxChange();
}

// Built once from state.actionTypeOptions (see webui_app.py's own
// _describe_state_dict) -- the category list is static for the life
// of the app, so there's nothing to rebuild on every state push.
function buildDescribeFilterCheckboxes(options) {
  const container = $("describe-filter-checkboxes");
  if (container.dataset.built === "true") return;
  container.innerHTML = "";
  (options || []).forEach((opt) => {
    const label = document.createElement("label");
    label.className = "checkbox-row";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = true;
    input.dataset.eventType = opt.value;
    input.addEventListener("change", onDescribeFilterCheckboxChange);
    label.appendChild(input);
    label.appendChild(document.createTextNode(opt.label));
    container.appendChild(label);
  });
  container.dataset.built = "true";
}

function renderDescribeState(state) {
  setFieldError("describe-select-error", state.selectError || "");
  showToast("describe-select-toast", state.selectToast);
  showToast("describe-unload-toast", state.unloadToast, 2500, "info");
  renderPicker("describe-task-picker", "describe-task-picker-empty",
    state.taskList, state.loadedPath, (path) => pywebview.api.select_describe_task_by_path(path));
  buildDescribeFilterCheckboxes(state.actionTypeOptions);
  $("describe-empty-state").classList.toggle("hidden", state.loaded);
  $("describe-loaded-state").classList.toggle("hidden", !state.loaded);
  if (!state.loaded) return;

  $("describe-ro-name").value = state.taskName;
  $("describe-ro-delay-before").value = state.delayBefore;
  $("describe-ro-delay-after").value = state.delayAfter;
  $("describe-total-actions").innerHTML =
    `Total actions: <strong>${state.totalActions}</strong>`;
  // Stashed on the box itself (not re-derived from box.textContent,
  // which would run every line's text together into a single blob --
  // block-level <div>s per line don't insert a newline into
  // .textContent the way visually stacking them does) so
  // copyDescribeActionsText below can copy the exact same plain-text
  // rendering the backend already produces (see
  // webui_app.py/gui_helpers.py's format_steps_plain), independent of
  // however renderDescribeActions happens to build the DOM.
  $("describe-actions-box").dataset.plainText = state.actionsText || "";
  renderDescribeActions(state.actionsStructured);
  renderDebugVideo("describe", state.videoUrl);
}
window.renderDescribeState = renderDescribeState;

// Shared by every "copy to clipboard" button in the app (describe's
// own actions text, the Network API link, the Public Access URL) --
// navigator.clipboard can be entirely *undefined*, not just present-
// and-rejecting: a non-secure context (this app is reachable over
// plain http:// on a local network, not just https://, via Network
// API/Public Access) is exactly where some browsers omit the whole
// API rather than providing one that just rejects calls. A missing
// property throws synchronously the moment .writeText is accessed,
// before any promise/.catch() even exists to protect against it --
// checking for the API's existence first, rather than trusting a
// .catch() alone to save it, is what actually covers that case.
function copyTextToClipboard(text, btnId) {
  if (!text) return;
  const btn = $(btnId);
  const showCopied = () => {
    const original = btn.textContent;
    btn.textContent = "COPIED";
    setTimeout(() => { btn.textContent = original; }, 1200);
  };
  if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
    pywebview.api.copy_to_clipboard_fallback(text);
    return;
  }
  navigator.clipboard.writeText(text).then(showCopied).catch(() => {
    pywebview.api.copy_to_clipboard_fallback(text);
  });
}

function copyDescribeActionsText() {
  const text = $("describe-actions-box").dataset.plainText || "";
  copyTextToClipboard(text, "describe-copy-btn");
}

// -- QUEUE section ------------------------------------------------------------

let queueSelecting = false;
const queueSelectedPositions = new Set();

function queueCardSummaryHtml(entry) {
  // "(not applied)" mirrors the same note Play's own read-only delay
  // fields show -- see renderPlayState -- for the same reason: these
  // numbers are still true metadata about how the task was recorded,
  // but won't produce an actual wait during this queue run unless the
  // task was recorded with "Include delay before/after recording in
  // recording" checked.
  const beforeNote = entry.includeDelayBefore === false ? " (not applied)" : "";
  const afterNote = entry.includeDelayAfter === false ? " (not applied)" : "";
  const lines = [
    `<strong>Name:</strong> ${entry.taskName}`,
    `<strong>Priority:</strong> ${PRIORITY_LABELS[entry.priority] || "Low"}`,
    `<strong>Source file:</strong> ${entry.sourceFile}`,
    `<strong>Number of actions for the task:</strong> ${entry.totalActions}`,
    `<strong>Delay before recording:</strong> ${entry.delayBefore}s${beforeNote}`,
    `<strong>Delay after recording:</strong> ${entry.delayAfter}s${afterNote}`,
    `<strong>Number of times to perform:</strong> ${entry.repeatCount}`,
    `<strong>Starts at:</strong> ${entry.startDisplay || "right away"}`,
    `<strong>Auto-stops at:</strong> ${entry.stopDisplay || "no automatic deadline"}`,
  ];
  return lines.join("<br>");
}

function buildQueueCard(entry) {
  const card = document.createElement("div");
  card.className = "queue-card"
    + (entry.completed ? " completed" : "")
    + (entry.skipped ? " skipped" : "");
  card.dataset.position = entry.position;

  const top = document.createElement("div");
  top.className = "queue-card-top";

  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.className = "queue-checkbox";
  checkbox.checked = queueSelectedPositions.has(entry.position);
  checkbox.addEventListener("change", () => {
    if (checkbox.checked) queueSelectedPositions.add(entry.position);
    else queueSelectedPositions.delete(entry.position);
    updateDeleteButtonState();
  });

  const name = document.createElement("div");
  name.className = "queue-card-name";
  name.textContent = entry.taskName;

  const id = document.createElement("div");
  id.className = "queue-card-id";
  id.textContent = `${entry.position}.`;

  top.appendChild(checkbox);
  top.appendChild(id);
  top.appendChild(name);
  top.appendChild(createPriorityTag(entry.priority));

  const toggleBtn = document.createElement("button");
  toggleBtn.className = "queue-toggle-btn";
  toggleBtn.textContent = "\u25BC"; // down arrow
  toggleBtn.type = "button";

  const summary = document.createElement("div");
  summary.className = "queue-card-summary hidden";
  summary.innerHTML = queueCardSummaryHtml(entry);

  toggleBtn.addEventListener("click", () => {
    const expanded = !summary.classList.contains("hidden");
    summary.classList.toggle("hidden", expanded);
    toggleBtn.textContent = expanded ? "\u25BC" : "\u25B2"; // down : up
  });

  card.appendChild(top);
  card.appendChild(toggleBtn);
  card.appendChild(summary);
  return card;
}

function renderQueueState(state) {
  const listEl = $("queue-list");
  const hasEntries = state.entries.length > 0;
  $("queue-empty-state").classList.toggle("hidden", hasEntries);

  $("queue-name-block").classList.toggle("hidden", !state.queueName);
  if (state.queueName) $("queue-name-ro").value = state.queueName;
  // Always visible (not gated on a loaded queue name) and always up
  // to date -- entries.length is exactly the same list the cards
  // below are built from, so it never drifts out of sync with what's
  // actually shown.
  $("queue-task-count-ro").value = String(state.entries.length);

  setFieldError("load-queue-error", state.loadError || "");
  showToast("load-queue-toast", state.loadToast);
  showToast("queue-unload-toast", state.unloadToast, 2500, "info");
  renderPicker("queue-picker", "queue-picker-empty",
    state.queueList, state.loadedPath,
    (path) => selectSavedQueueByPath(path, path === state.loadedPath));
  $("queue-picker").classList.toggle("locked", !state.loadQueueBtnEnabled);

  // Drop any selected positions that no longer exist (e.g. after a
  // delete) so a stale checkmark can't linger into the next render.
  const validPositions = new Set(state.entries.map((e) => e.position));
  Array.from(queueSelectedPositions).forEach((p) => {
    if (!validPositions.has(p)) queueSelectedPositions.delete(p);
  });

  listEl.innerHTML = "";
  listEl.classList.toggle("selecting", queueSelecting);
  state.entries.forEach((entry) => {
    const card = buildQueueCard(entry);
    if (state.activePosition === entry.position) card.classList.add("active-now");
    listEl.appendChild(card);
  });

  $("queue-select-all-row").classList.toggle("hidden", !queueSelecting || !hasEntries);
  $("queue-select-all").checked =
    hasEntries && queueSelectedPositions.size === state.entries.length;

  setFieldError("reorder-error", state.reorderError || "");
  setFieldError("delete-error", state.deleteError || "");
  showToast("reorder-toast", state.reorderToast);
  showToast("delete-toast", state.deleteToast);

  const editable = state.editEnabled;
  $("reorder-pos-1").disabled = !editable;
  $("reorder-pos-2").disabled = !editable;
  $("reorder-save-btn").disabled = !editable;
  $("delete-tasks-btn").disabled = !editable;
  if (!editable && queueSelecting) exitQueueSelectionMode();

  $("play-tasks-btn").disabled = !state.playTasksBtnEnabled;
  $("stop-tasks-btn").disabled = !state.stopTasksBtnEnabled;
  const queueStartWaitEl = $("queue-start-wait-counter");
  if (state.startWaitDisplay) {
    queueStartWaitEl.innerHTML = `Starts in: <strong>${state.startWaitDisplay}</strong>`;
    queueStartWaitEl.classList.remove("hidden");
  } else {
    queueStartWaitEl.classList.add("hidden");
  }
  const queueStopDeadlineEl = $("queue-stop-deadline-counter");
  if (state.stopDeadlineDisplay) {
    queueStopDeadlineEl.innerHTML = `Auto-stops in: <strong>${state.stopDeadlineDisplay}</strong>`;
    queueStopDeadlineEl.classList.remove("hidden");
  } else {
    queueStopDeadlineEl.classList.add("hidden");
  }
  $("queue-status").textContent = state.status || "";

  const queuePauseBtn = $("pause-resume-queue-btn");
  queuePauseBtn.disabled = !state.pauseResumeBtnEnabled;
  if (state.paused) {
    queuePauseBtn.textContent = "RESUME";
    queuePauseBtn.classList.remove("btn-neutral");
    queuePauseBtn.classList.add("btn-success");
  } else {
    queuePauseBtn.textContent = "PAUSE";
    queuePauseBtn.classList.remove("btn-success");
    queuePauseBtn.classList.add("btn-neutral");
  }
  showToast("pause-resume-queue-toast", state.pauseToast);

  $("prev-queue-btn").disabled = !state.skipPrevBtnEnabled;
  $("skip-queue-btn").disabled = !state.skipPrevBtnEnabled;
  showToast("skip-prev-toast", state.skipPrevToast);

  $("save-queue-btn").disabled = !state.saveQueueBtnEnabled;
  $("save-queue-name").disabled = !state.editEnabled;
  setFieldError("save-queue-error", state.saveError || "");
  showToast("save-queue-toast", state.saveToast);

  $("nav-queue-dot").classList.toggle("pulse-success", !!state.playing);

  updateDeleteButtonState();
}
window.renderQueueState = renderQueueState;

function updateDeleteButtonState() {
  const btn = $("delete-tasks-btn");
  btn.classList.toggle("armed", queueSelecting && queueSelectedPositions.size > 0);
}

function enterQueueSelectionMode() {
  queueSelecting = true;
  queueSelectedPositions.clear();
  $("queue-list").classList.add("selecting");
  $("queue-select-all-row").classList.remove("hidden");
  $("queue-select-all").checked = false;
  updateDeleteButtonState();
}

function exitQueueSelectionMode() {
  queueSelecting = false;
  queueSelectedPositions.clear();
  $("queue-list").classList.remove("selecting");
  $("queue-select-all-row").classList.add("hidden");
  updateDeleteButtonState();
}

let _queueDeleteInFlight = false;
function handleDeleteTasksClick() {
  if (!queueSelecting) {
    enterQueueSelectionMode();
    return;
  }
  if (queueSelectedPositions.size === 0) {
    // Nothing checked -- treat as "cancel selection mode" rather than
    // a no-op delete click.
    exitQueueSelectionMode();
    return;
  }
  if (_queueDeleteInFlight) return;  // a previous click's request hasn't resolved yet
  _queueDeleteInFlight = true;
  $("delete-tasks-btn").disabled = true;
  pywebview.api.delete_queue_tasks(Array.from(queueSelectedPositions)).then(() => {
    _queueDeleteInFlight = false;
    $("delete-tasks-btn").disabled = false;
    exitQueueSelectionMode();
  });
}

function handleSelectAllChange() {
  const checked = $("queue-select-all").checked;
  document.querySelectorAll("#queue-list .queue-checkbox").forEach((cb) => {
    cb.checked = checked;
    const pos = parseInt(cb.closest(".queue-card").dataset.position, 10);
    if (checked) queueSelectedPositions.add(pos);
    else queueSelectedPositions.delete(pos);
  });
  updateDeleteButtonState();
}

function saveReorder() {
  pywebview.api.swap_queue_tasks($("reorder-pos-1").value, $("reorder-pos-2").value)
    .then((result) => {
      if (result && result.ok) {
        $("reorder-pos-1").value = "";
        $("reorder-pos-2").value = "";
      }
    });
}

function playQueue() {
  pywebview.api.play_queue();
}

function stopQueue() {
  pywebview.api.stop_queue();
}

function pauseResumeQueue() {
  pywebview.api.pause_resume_queue();
}
window.pauseResumeQueue = pauseResumeQueue;

function skipQueue() {
  pywebview.api.skip_queue_tasks(1);
}
window.skipQueue = skipQueue;

function prevQueue() {
  pywebview.api.prev_queue_tasks(1);
}
window.prevQueue = prevQueue;

function saveQueue() {
  const name = $("save-queue-name").value;
  const priority = $("save-queue-priority").value;
  pywebview.api.save_queue(name, priority).then((result) => {
    if (result && result.ok) $("save-queue-name").value = "";
  });
}
window.saveQueue = saveQueue;

function resetQueueFormFieldsForNewSelection() {
  // Loading a different saved queue replaces the whole in-memory
  // queue (see selectSavedQueueByPath) -- so form fields left over
  // from working with the *previous* queue's contents (reorder
  // positions referring to a task count that no longer applies, a
  // half-typed save name, a stale delete-selection) need to reset
  // too, not linger describing a queue that isn't loaded anymore.
  // Server-tracked errors/toasts already reset on the backend (see
  // select_saved_queue_by_path) and arrive via the next state push;
  // this only needs to cover the fields that live purely client-side.
  $("reorder-pos-1").value = "";
  $("reorder-pos-2").value = "";
  $("save-queue-name").value = "";
  if (queueSelecting) exitQueueSelectionMode();
}

function selectSavedQueueByPath(path, isCurrentlyLoaded) {
  // Toggling the already-loaded queue back off (see
  // select_saved_queue_by_path's own docstring) doesn't need the
  // "this will replace N tasks" confirmation below -- there's nothing
  // being *replaced*, just cleared, by a deliberate click on the same
  // item that's already selected; asking to confirm clearing what was
  // just explicitly clicked to unload would be a pointless extra
  // step, not a safety net.
  if (isCurrentlyLoaded) {
    pywebview.api.select_saved_queue_by_path(path);
    return;
  }
  pywebview.api.get_current_queue_length().then((count) => {
    if (count > 0) {
      showConfirmDialog(
        `This will replace the ${count} task(s) currently in the queue. Continue?`,
        { title: "Replace current queue?", confirmLabel: "Replace", danger: true },
      ).then((proceed) => {
        if (!proceed) return;
        resetQueueFormFieldsForNewSelection();
        pywebview.api.select_saved_queue_by_path(path);
      });
      return;
    }
    resetQueueFormFieldsForNewSelection();
    pywebview.api.select_saved_queue_by_path(path);
  });
}

// -- EDIT TASK section ---------------------------------------------------------

function buildEditFieldGroup(label, value, onCommit, options) {
  options = options || {};
  const group = document.createElement("div");
  group.className = "edit-field-group";
  const lbl = document.createElement("span");
  lbl.textContent = `${label}:`;
  const input = document.createElement("input");
  input.type = "number";
  input.step = "any";
  input.value = value;
  if (options.min !== undefined) input.min = String(options.min);
  if (options.hint) input.title = options.hint;
  input.addEventListener("change", () => onCommit(input.value));
  group.appendChild(lbl);
  group.appendChild(input);
  return group;
}

// Compact "recent tries" readout for a Screen IR/OCR Text step's own
// matchScoreHistory (see webui_app.py's own _edit_step_dict) -- real
// PLAYBACK runs only, oldest first (left to right), so a person can
// see at a glance whether this step's confidence has been trending
// down over recent runs, often the first sign a template/target text
// needs recapturing before it starts failing outright. Deliberately a
// plain row of small colored marks, not a full chart -- there's no
// charting library loaded in this window, and a trend at this scale
// (at most 20 points) reads perfectly well as a simple bar row.
// Small inline SVG sparkline of recent match confidence (see
// match_history.py's own get_recent_scores) -- a "not found" try has
// no real score to plot, so its point sits at the very bottom of the
// line (0%) rather than breaking the line/being skipped, keeping one
// continuous trend a person can read at a glance; its own dot is still
// colored/tooltipped differently so "not found" doesn't get confused
// for "found at 0% confidence". No charting library -- a handful of
// SVG elements is plenty for this.
const SPARKLINE_WIDTH = 90;
const SPARKLINE_HEIGHT = 18;

function buildMatchScoreHistoryEl(history) {
  const wrap = document.createElement("span");
  wrap.className = "edit-step-match-history";
  const label = document.createElement("span");
  label.className = "edit-step-match-history-label";
  label.textContent = "Recent tries: ";
  wrap.appendChild(label);

  const svgNs = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNs, "svg");
  svg.setAttribute("class", "edit-step-match-sparkline");
  svg.setAttribute("width", SPARKLINE_WIDTH);
  svg.setAttribute("height", SPARKLINE_HEIGHT);
  svg.setAttribute("viewBox", `0 0 ${SPARKLINE_WIDTH} ${SPARKLINE_HEIGHT}`);

  const n = history.length;
  const points = history.map((entry, i) => {
    const x = n <= 1 ? SPARKLINE_WIDTH / 2 : (i / (n - 1)) * (SPARKLINE_WIDTH - 4) + 2;
    const pct = (entry.found && typeof entry.score === "number")
      ? Math.max(0, Math.min(1, entry.score)) : 0;
    // SVG y grows downward -- invert so a higher score plots higher.
    const y = SPARKLINE_HEIGHT - 2 - pct * (SPARKLINE_HEIGHT - 4);
    return { x, y, entry };
  });

  if (points.length > 1) {
    const polyline = document.createElementNS(svgNs, "polyline");
    polyline.setAttribute("class", "edit-step-match-sparkline-line");
    polyline.setAttribute("points", points.map((p) => `${p.x},${p.y}`).join(" "));
    svg.appendChild(polyline);
  }

  points.forEach((p) => {
    const dot = document.createElementNS(svgNs, "circle");
    dot.setAttribute("class", "edit-step-match-sparkline-dot " + (p.entry.found ? "found" : "not-found"));
    dot.setAttribute("cx", p.x);
    dot.setAttribute("cy", p.y);
    dot.setAttribute("r", 2);
    const when = p.entry.t ? new Date(p.entry.t * 1000).toLocaleString() : "";
    const scoreText = (p.entry.found && typeof p.entry.score === "number")
      ? `${Math.round(p.entry.score * 100)}% match`
      : "not found";
    const titleEl = document.createElementNS(svgNs, "title");
    titleEl.textContent = when ? `${scoreText} -- ${when}` : scoreText;
    dot.appendChild(titleEl);
    svg.appendChild(dot);
  });

  wrap.appendChild(svg);

  const last = history[history.length - 1];
  if (last && last.found && typeof last.score === "number") {
    const lastLabel = document.createElement("span");
    lastLabel.className = "edit-step-match-history-last";
    lastLabel.textContent = ` (last: ${Math.round(last.score * 100)}%)`;
    wrap.appendChild(lastLabel);
  }
  return wrap;
}

// Real previews/detail panels for Screenshot and Screen Recording
// start/stop steps -- replaces the small icon+label badge these three
// step types used to show (removed on request: it read as an
// unfinished placeholder rather than a real preview). A Screenshot
// step gets an actual thumbnail image, exactly like a Screen IR
// step's own template thumbnail (see the imageRecognitionTemplateUrl
// handling just above); a Screen Recording start/stop step gets a
// small text detail panel instead, since there's no single
// representative image for "will record the screen for the next N
// seconds" the way there is for "here's the region that gets
// screenshotted".

function buildMissingMediaPlaceholder(labelText) {
  const placeholder = document.createElement("span");
  placeholder.className = "media-step-badge edit-step-missing-media";
  placeholder.title = "The saved image for this step is missing from disk.";
  const iconEl = document.createElement("span");
  iconEl.className = "media-step-badge-icon";
  iconEl.textContent = "⚠";
  placeholder.appendChild(iconEl);
  placeholder.appendChild(document.createTextNode(labelText));
  return placeholder;
}

function buildScreenshotPreview(step) {
  if (!step.screenshotPreviewUrl) return null;
  const thumb = document.createElement("img");
  thumb.className = "edit-step-ir-thumb";
  thumb.src = step.screenshotPreviewUrl;
  thumb.alt = "Screenshot preview";
  thumb.title = "A preview of what this step captures";
  thumb.addEventListener("error", function onThumbError() {
    thumb.removeEventListener("error", onThumbError);
    thumb.replaceWith(buildMissingMediaPlaceholder("Image missing"));
  });
  return thumb;
}

// One dynamic info line + a small static details block for a Screen
// Recording start/stop step -- see webui_app.py's own
// _recording_info_dict for exactly what each field means and how
// fixed-duration ("Mode A") vs. action-bounded ("Mode B") is worked
// out (purely structural, no new task-JSON field).
function buildRecordingInfoPanel(info) {
  const panel = document.createElement("div");
  panel.className = "recording-info-panel";

  if (info.role === "start") {
    const rows = [
      ["Name", info.name],
      ["Audio", { none: "Off", internal: "Internal (system) audio", microphone: "Microphone", both: "Internal + microphone" }[info.audioMode] || info.audioMode],
      ["Frame rate", `${info.framerate} fps`],
    ];
    if (info.qualityLabel) rows.push(["Quality", info.qualityLabel]);
    rows.push(["Saves to", info.saveDir]);
    rows.forEach(([label, value]) => {
      const row = document.createElement("div");
      row.className = "recording-info-row";
      row.textContent = `${label}: ${value}`;
      panel.appendChild(row);
    });
    const dynamic = document.createElement("div");
    dynamic.className = "recording-info-row recording-info-dynamic";
    if (info.fixedDuration != null) {
      dynamic.textContent = `Will stop automatically after ${info.fixedDuration}s.`;
    } else if (info.hasMatchingStop) {
      dynamic.textContent = "Will stop when the matching Stop Screen Recording step runs.";
    } else {
      dynamic.textContent = "No matching Stop Screen Recording step yet -- add one, or this task can't be saved.";
    }
    panel.appendChild(dynamic);
  } else {
    const dynamic = document.createElement("div");
    dynamic.className = "recording-info-row recording-info-dynamic";
    if (!info.hasMatchingStart) {
      dynamic.textContent = "No matching Start Screen Recording step before this one -- this task can't be saved until one is added.";
    } else if (info.fixedDuration != null) {
      dynamic.textContent = `Will stop automatically after the configured duration (${info.fixedDuration}s).`;
    } else {
      dynamic.textContent = "Will stop after all actions between this and the matching Start Screen "
        + "Recording step have finished.";
    }
    panel.appendChild(dynamic);
  }
  return panel;
}

function buildEditStepRow(step, i, total) {
  const row = document.createElement("div");
  row.className = "edit-step-row";
  // Nesting indentation for conditional blocks (see webui_app.py's
  // own _edit_conditional_depths docstring for the exact convention:
  // a block's own IF/ELSE IF/ELSE/END IF markers sit at their
  // CONTAINING level, only the body between them is one level
  // deeper) -- a CSS custom property rather than a fixed set of
  // classes, since nesting can go arbitrarily deep.
  if (step.conditionalDepth) {
    row.style.setProperty("--depth", step.conditionalDepth);
    row.classList.add("edit-step-indented");
  }
  const isConditionalMarker = step.isIfEvent || step.isElseIfEvent || step.isElseEvent || step.isEndIfEvent;
  const isLoopMarker = step.isLoopStartEvent || step.isLoopEndEvent;
  if (isConditionalMarker) {
    row.classList.add("edit-step-conditional-marker");
  }
  if (isLoopMarker) {
    row.classList.add("edit-step-loop-marker");
  }

  const top = document.createElement("div");
  top.className = "edit-step-top";

  const idx = document.createElement("div");
  idx.className = "edit-step-index";
  idx.textContent = `${step.position}.`;

  const text = document.createElement("div");
  text.className = "edit-step-text";
  text.textContent = step.text;
  if (step.isSessionEnding) {
    const badge = document.createElement("span");
    badge.className = "session-ending-badge";
    badge.title = "This ends the session -- nothing after it will run unless it's the last step.";
    badge.textContent = "\u26A0 ends session";
    text.appendChild(document.createTextNode(" "));
    text.appendChild(badge);
  }
  if (step.imageRecognitionTemplateUrl) {
    const thumb = document.createElement("img");
    thumb.className = "edit-step-ir-thumb";
    thumb.src = step.imageRecognitionTemplateUrl;
    thumb.alt = "Recognized element";
    thumb.title = "The element this Screen IR step looks for";
    // The template file this points at can go missing on disk (moved/
    // deleted the task's own folder by hand, a partial copy, ...) --
    // without this, a dead <img> src just shows the browser's own
    // broken-image icon with no explanation. Swaps in a small, clearly-
    // labeled placeholder instead of ever leaving that broken icon
    // showing, and only ever runs once (removing its own listener)
    // so a load error can't loop back into another error.
    thumb.addEventListener("error", function onThumbError() {
      thumb.removeEventListener("error", onThumbError);
      const placeholder = document.createElement("span");
      placeholder.className = "media-step-badge edit-step-missing-media";
      placeholder.title = "The saved image for this step is missing from disk.";
      const iconEl = document.createElement("span");
      iconEl.className = "media-step-badge-icon";
      iconEl.textContent = "⚠";
      placeholder.appendChild(iconEl);
      placeholder.appendChild(document.createTextNode("Image missing"));
      thumb.replaceWith(placeholder);
    });
    text.appendChild(document.createElement("br"));
    text.appendChild(thumb);
  }
  if (step.specialActionId === "screenshot") {
    const shot = buildScreenshotPreview(step);
    if (shot) {
      text.appendChild(document.createElement("br"));
      text.appendChild(shot);
    }
  }
  if (step.recordingInfo) {
    text.appendChild(document.createElement("br"));
    text.appendChild(buildRecordingInfoPanel(step.recordingInfo));
  }
  if (step.matchScoreHistory && step.matchScoreHistory.length > 0) {
    text.appendChild(document.createElement("br"));
    text.appendChild(buildMatchScoreHistoryEl(step.matchScoreHistory));
  }
  if (step.isScreenIrStep) {
    text.appendChild(document.createElement("br"));
    const note = document.createElement("span");
    note.className = "edit-step-screen-ir-note";
    note.textContent =
      "This step type can't be edited directly -- delete and re-record it if changes are "
      + "needed. Its own delay before/after (if any) shows as a separate, editable Wait step "
      + "immediately next to it below.";
    text.appendChild(note);
  }
  if (step.isCaptureTextStep) {
    text.appendChild(document.createElement("br"));
    const note = document.createElement("span");
    note.className = "edit-step-screen-ir-note";
    note.textContent =
      "This step type can't be edited directly -- delete and re-record it if changes are "
      + "needed. Its own region and variable name were set when you recorded it.";
    text.appendChild(note);
  }
  if (step.isIfEvent || step.isEndIfEvent) {
    text.appendChild(document.createElement("br"));
    const note = document.createElement("span");
    note.className = "edit-step-screen-ir-note";
    note.textContent =
      "Deleting this removes the WHOLE block, including everything nested inside it. To add "
      + "steps to this block, use any \"Insert...\" button below at a position between here and "
      + "the matching END IF. To add another branch, use \"Add ELSE IF / ELSE\" below.";
    text.appendChild(note);
  }
  if (step.isElseIfEvent || step.isElseEvent) {
    text.appendChild(document.createElement("br"));
    const note = document.createElement("span");
    note.className = "edit-step-screen-ir-note";
    note.textContent =
      "Deleting this removes just this branch -- the rest of the block stays intact. Moving it "
      + "moves the WHOLE block (branch order can't be changed once added).";
    text.appendChild(note);
  }
  if (step.isLoopStartEvent || step.isLoopEndEvent) {
    text.appendChild(document.createElement("br"));
    const note = document.createElement("span");
    note.className = "edit-step-screen-ir-note";
    note.textContent =
      "Deleting this removes the WHOLE loop, including everything nested inside it. To add "
      + "steps to it, use any \"Insert...\" button below at a position between here and the "
      + "matching END REPEAT.";
    text.appendChild(note);
  }

  const actions = document.createElement("div");
  actions.className = "edit-step-actions";

  const upBtn = document.createElement("button");
  upBtn.type = "button";
  upBtn.textContent = "\u25B2";
  upBtn.title = "Move up";
  upBtn.disabled = i === 0;
  upBtn.addEventListener("click", () => pywebview.api.edit_move_step(i, "up"));

  const downBtn = document.createElement("button");
  downBtn.type = "button";
  downBtn.textContent = "\u25BC";
  downBtn.title = "Move down";
  downBtn.disabled = i === total - 1;
  downBtn.addEventListener("click", () => pywebview.api.edit_move_step(i, "down"));

  const delBtn = document.createElement("button");
  delBtn.type = "button";
  delBtn.textContent = "\u2715";
  delBtn.title = "Delete this step";
  delBtn.className = "edit-delete-btn";
  delBtn.addEventListener("click", () => pywebview.api.edit_delete_step(i));

  actions.appendChild(upBtn);
  actions.appendChild(downBtn);
  actions.appendChild(delBtn);

  top.appendChild(idx);
  top.appendChild(text);
  top.appendChild(actions);
  row.appendChild(top);

  const fields = document.createElement("div");
  fields.className = "edit-step-fields";
  // Displayed/edited in milliseconds for consistency with every other
  // timing field in Edit Task (Duration (ms) below, etc.) -- the
  // underlying task-JSON/edit_update_gap API still stores/accepts
  // whole SECONDS (a float), unchanged, so this is purely a display-
  // layer conversion: multiply by 1000 to show, divide back down
  // before calling the backend. An already-saved task's own gap
  // values keep meaning exactly what they always did; only how this
  // one field is labeled/typed-into changes.
  //
  // Hidden entirely for a Stop Screen Recording step (see
  // webui_app.py's own "hideWaitBefore" comment) -- its timing is
  // fully controlled by its pairing with Start instead, shown in its
  // own recordingInfo panel below.
  if (!step.hideWaitBefore) {
    fields.appendChild(buildEditFieldGroup("Wait before (ms)", Math.round(step.gapBefore * 1000),
      (val) => pywebview.api.edit_update_gap(i, Number(val) / 1000)));
  }

  if (step.coords) {
    if (step.coords.kind === "point") {
      fields.appendChild(buildEditFieldGroup("X", step.coords.x,
        (val) => pywebview.api.edit_update_coords(i, "x", val)));
      fields.appendChild(buildEditFieldGroup("Y", step.coords.y,
        (val) => pywebview.api.edit_update_coords(i, "y", val)));
    } else if (step.coords.kind === "drag") {
      fields.appendChild(buildEditFieldGroup("Start X", step.coords.startX,
        (val) => pywebview.api.edit_update_coords(i, "start_x", val)));
      fields.appendChild(buildEditFieldGroup("Start Y", step.coords.startY,
        (val) => pywebview.api.edit_update_coords(i, "start_y", val)));
      fields.appendChild(buildEditFieldGroup("End X", step.coords.endX,
        (val) => pywebview.api.edit_update_coords(i, "end_x", val)));
      fields.appendChild(buildEditFieldGroup("End Y", step.coords.endY,
        (val) => pywebview.api.edit_update_coords(i, "end_y", val)));
    }
  }
  if (step.waitDurationMs !== null && step.waitDurationMs !== undefined) {
    fields.appendChild(buildEditFieldGroup("Duration (ms)", step.waitDurationMs,
      (val) => pywebview.api.edit_update_wait_duration(i, val)));
  }
  if (step.repeatCount !== null && step.repeatCount !== undefined) {
    fields.appendChild(buildEditFieldGroup("Repeat", step.repeatCount,
      (val) => pywebview.api.edit_update_repeat_count(i, val),
      { min: 0, hint: "0 = just this one click; 3 = this click plus 3 more, back to back" }));
  }
  row.appendChild(fields);
  return row;
}

// -- Edit Task undo/redo (in-memory only, this edit session) ---------------
//
// A client-side stack of the whole task's events snapshots (see
// webui_app.py's _edit_state_dict "eventsSnapshot" field, and
// edit_restore_events_snapshot, the one backend call that plays one
// back) -- every real edit mutation already round-trips through a
// pywebview.api.edit_* call and comes back through a fresh
// renderEditState(state) push, so rather than wrapping every single
// call site individually, this just watches each incoming state's own
// eventsSnapshot for a genuine change and pushes the PREVIOUS one onto
// the undo stack when it sees one -- one shared place instead of N.
let editUndo = { path: null, stack: [], redo: [], last: undefined, suppress: false };

function handleEditUndoRedoStateUpdate(state) {
  const path = state.loadedPath;
  if (editUndo.path !== path) {
    // A different task just got loaded (or this is the very first
    // load) -- undo history from the previous task makes no sense
    // here, start fresh.
    editUndo.path = path;
    editUndo.stack = [];
    editUndo.redo = [];
    editUndo.last = state.eventsSnapshot;
  } else if (editUndo.suppress) {
    // This push is the direct result of our own undo/redo call
    // restoring a snapshot -- already handled by editUndoAction/
    // editRedoAction moving things between the two stacks, so just
    // record the new "current" without treating it as a fresh edit.
    editUndo.last = state.eventsSnapshot;
    editUndo.suppress = false;
  } else if (editUndo.last !== state.eventsSnapshot) {
    // A genuine new edit (delete/move/insert/update/... any edit_*
    // call) -- archive what was current a moment ago so Undo can get
    // back to it, and any previously-available Redo is now stale.
    editUndo.stack.push(editUndo.last);
    editUndo.redo = [];
    if (editUndo.stack.length > 100) editUndo.stack.shift(); // bounded, not unbounded memory growth
    editUndo.last = state.eventsSnapshot;
  }
  updateEditUndoRedoButtons();
}

function updateEditUndoRedoButtons() {
  const undoBtn = $("edit-undo-btn");
  const redoBtn = $("edit-redo-btn");
  if (undoBtn) undoBtn.disabled = editUndo.stack.length === 0;
  if (redoBtn) redoBtn.disabled = editUndo.redo.length === 0;
}

function editUndoAction() {
  if (editUndo.stack.length === 0) return;
  const prev = editUndo.stack.pop();
  editUndo.redo.push(editUndo.last);
  editUndo.suppress = true;
  pywebview.api.edit_restore_events_snapshot(prev);
}

function editRedoAction() {
  if (editUndo.redo.length === 0) return;
  const next = editUndo.redo.pop();
  editUndo.stack.push(editUndo.last);
  editUndo.suppress = true;
  pywebview.api.edit_restore_events_snapshot(next);
}

// -- Edit Task version history (see webui_app.py's list_task_versions/
// restore_task_version, and the snapshot save_edit_task takes before
// each overwrite) ------------------------------------------------------

function toggleVersionHistoryPanel() {
  const panel = $("edit-version-history-panel");
  const opening = panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !opening);
  if (opening) refreshVersionHistoryPanel();
}

function refreshVersionHistoryPanel() {
  const path = currentEditLoadedPath;
  if (!path) return;
  pywebview.api.list_task_versions(path).then((result) => {
    const list = $("edit-version-history-list");
    const empty = $("edit-version-history-empty");
    list.innerHTML = "";
    const versions = (result && result.versions) || [];
    empty.classList.toggle("hidden", versions.length > 0);
    versions.forEach((v) => {
      const row = document.createElement("div");
      row.className = "edit-version-history-row";
      const label = document.createElement("div");
      label.textContent = v.savedAt;
      const restoreBtn = document.createElement("button");
      restoreBtn.type = "button";
      restoreBtn.className = "btn btn-neutral";
      restoreBtn.textContent = "Restore";
      restoreBtn.addEventListener("click", () => {
        showConfirmDialog(
          "Restore this version into the editor? Your current in-editor changes " +
          "will be replaced (still not saved to disk until you press Save).",
          { title: "Restore version?", confirmLabel: "Restore" },
        ).then((proceed) => {
          if (!proceed) return;
          pywebview.api.restore_task_version(path, v.filename);
        });
      });
      row.appendChild(label);
      row.appendChild(restoreBtn);
      list.appendChild(row);
    });
  });
}

let currentEditLoadedPath = null;

// The currently-loaded task's own steps, as last pushed by renderEditState
// -- kept here (not just a local inside that function) so the live insert-
// time screen-recording nesting check can read it instantly, entirely
// client-side, with no round trip to the backend. Each entry's own shape
// matches webui_app.py's _edit_step_dict: "position" is the 1-based number
// already shown in the list, "specialActionId" is the action_id string
// ("screen_recording_start"/"screen_recording_stop"/... ) or null for every
// non-special-action step.
let currentEditSteps = [];

// Mirrors webui_app.py's own _screen_recording_open_depth_before, but
// walking THIS in-memory steps list instead of the backend's raw events --
// lets Edit Task's "Insert" buttons reject an invalid Start/Stop Screen
// Recording placement immediately, before ever calling into the Api, with
// an error that names the specific conflicting step by the same 1-based
// number already shown in the list. `position` uses the exact same
// insertion-boundary convention insert_special_action itself does (0 =
// before the first step, steps.length = append after the last) -- steps
// strictly BEFORE that boundary are what "already placed" means here.
//
// Returns {depth, openStartPosition}: depth is how many Start Screen
// Recording steps are still open (no matching Stop yet) at this point --
// 0 means none (a new Start is safe; a Stop has nothing to stop), >0 means
// at least one (a new Start would nest/overlap; a Stop is safe to close the
// innermost one). openStartPosition is that innermost still-open Start's
// own 1-based position, for naming it in an error message -- null when
// depth is 0 (nothing to name).
function screenRecordingOpenBefore(steps, position) {
  let depth = 0;
  let openStartPosition = null;
  const boundary = Math.max(0, Math.min(steps.length, position));
  for (let i = 0; i < boundary; i++) {
    const id = steps[i] ? steps[i].specialActionId : null;
    if (id === "screen_recording_start") {
      depth += 1;
      openStartPosition = steps[i].position;
    } else if (id === "screen_recording_stop") {
      if (depth > 0) depth -= 1;
      if (depth === 0) openStartPosition = null;
    }
  }
  return { depth, openStartPosition };
}

function renderEditState(state) {
  setFieldError("edit-select-error", state.selectError || "");
  showToast("edit-select-toast", state.selectToast);
  showToast("edit-unload-toast", state.unloadToast, 2500, "info");
  // Always kept in sync, loaded task or not -- this is static/global
  // info (see webui_app.py's _edit_state_dict), not something that
  // depends on which task (if any) is currently open.
  $("recording-save-location-info").textContent = state.playRecordingsDir
    ? `Screen recordings inserted via this special action are saved to: ${state.playRecordingsDir}`
    : "";
  renderSpecialActionRecordingStatus(state);
  renderScreenIREditStatus(state);
  renderPicker("edit-task-picker", "edit-task-picker-empty",
    state.taskList, state.loadedPath, (path) => {
      // Loading a different task leaves any "insert a special action"
      // sub-form open for whichever position/value it was mid-way
      // through on the *previous* task -- none of that still applies
      // to a freshly-loaded set of steps, so close it out rather than
      // leaving it open (and pointed at a now-stale step index) over
      // the newly-loaded task.
      closeSpecialActionValueForm();
      closeScreenshotForm();
      closeScreenRecordingForm();
      closeStopRecordingForm();
      // Same reasoning -- a flowchart overview left open would keep
      // showing the PREVIOUS task's own stale tree until manually
      // toggled off and back on; reset to the step list instead.
      editOverviewVisible = false;
      $("edit-overview-container").classList.add("hidden");
      $("edit-steps-list").classList.remove("hidden");
      $("edit-overview-toggle-btn").textContent = "VIEW AS FLOWCHART";
      pywebview.api.select_edit_task_by_path(path);
    });
  $("edit-empty-state").classList.toggle("hidden", state.loaded);
  $("edit-loaded-state").classList.toggle("hidden", !state.loaded);
  if (!state.loaded) {
    editUndo = { path: null, stack: [], redo: [], last: undefined, suppress: false };
    updateEditUndoRedoButtons();
    currentEditLoadedPath = null;
    $("edit-version-history-panel").classList.add("hidden");
    return;
  }
  handleEditUndoRedoStateUpdate(state);
  if (currentEditLoadedPath !== state.loadedPath) {
    currentEditLoadedPath = state.loadedPath;
    $("edit-version-history-panel").classList.add("hidden");
  }

  $("edit-ro-name").value = state.taskName;
  $("edit-priority").value = state.priority || "low";
  $("edit-allow-interrupt").checked = !!state.allowInterrupt;
  setFieldError("edit-save-error", state.saveError || "");
  showToast("edit-save-toast", state.saveToast);
  // guardedClick (see its own comment) disables this button the instant
  // it's clicked, purely to block a double-submit while the save call is
  // in flight -- it relies on the very next authoritative render of this
  // button's own state to set the real disabled value back, exactly like
  // every other guardedClick button's render function does. Save has no
  // "in progress"/cooldown concept of its own in state -- it's clickable
  // any time a task is loaded, whether the previous save just succeeded,
  // just failed, or nothing has changed since -- so unlike a button whose
  // disabled state is data-driven (Stop only enabled while playing, etc.)
  // this is unconditional. Without this line nothing ever reset it: this
  // function ran on every push already (including the one right after
  // save_edit_task's own response) but never touched .disabled at all, so
  // the button stayed greyed out forever after the first click, on every
  // save regardless of outcome, until a full page reload.
  $("edit-save-btn").disabled = false;

  renderDebugVideo("edit", state.videoUrl);

  const list = $("edit-steps-list");
  list.innerHTML = "";
  const steps = state.steps || [];
  // Kept around (not just a local here) so the live, pre-insert
  // screen-recording nesting check below (screenRecordingOpenBefore)
  // can run instantly against whatever's currently on screen, without
  // a round trip to the backend -- see that function's own comment.
  currentEditSteps = steps;
  steps.forEach((step, i) => {
    list.appendChild(buildEditStepRow(step, i, steps.length));
  });
  // See style.css's own #edit-steps-list.edit-steps-list-empty
  // comment: a brand-new blank task has no steps to reserve this
  // list's usual 560px of guaranteed height FOR -- without dropping
  // it here, that much dead space sat between the top of Edit Task and
  // "Insert a special action" (confirmed as a real, reported bug: it
  // read as that section "not showing" until something else, like
  // toggling VIEW AS FLOWCHART, happened to scroll it back into view).
  list.classList.toggle("edit-steps-list-empty", steps.length === 0);
  if (steps.length === 0) {
    const empty = document.createElement("p");
    empty.className = "muted-note edit-steps-empty-note";
    empty.textContent =
      "No steps yet -- use “Insert a special action” below to start building this task.";
    list.appendChild(empty);
  }

  $("session-ending-warning").textContent = state.sessionEndingWarning
    ? "A Restart/Power Off/Sleep step isn't last -- nothing after it will run, since the session ends there."
    : "";

  showToast("special-action-insert-toast", state.insertToast);

  renderSpecialActionPositionOptions(steps.length);
  renderSpecialActionCatalog(state.specialActionCatalog || []);
  populateConditionalBranchIfSelect(steps);

  const qualityLabels = state.qualityLabels && state.qualityLabels.length
    ? state.qualityLabels : QUALITY_LABELS_FALLBACK;
  lastEditQualityLabels = qualityLabels;
  if (document.activeElement !== $("recording-framerate")) {
    $("recording-framerate").min = state.framerateMin || 5;
    $("recording-framerate").max = state.framerateMax || 60;
    $("recording-framerate").value = state.framerateDefault || 15;
  }
  $("recording-framerate-value").textContent = $("recording-framerate").value;
  if (document.activeElement !== $("recording-quality")) {
    $("recording-quality").max = qualityLabels.length - 1;
    $("recording-quality").value = state.qualityDefaultIndex ?? 2;
  }
  $("recording-quality-value").textContent = qualityLabels[$("recording-quality").value] || "";
  renderRecordingFormMicList(state.microphones || []);
  syncRecordingMicBlockVisibility();
}
window.renderEditState = renderEditState;

// -- Edit Task: insert-a-special-action picker -------------------------------

function renderSpecialActionPositionOptions(stepCount) {
  const select = $("special-action-position");
  // Rebuild only when the step count changes -- otherwise every edit
  // (even one unrelated to steps, like renaming) would reset whatever
  // position the user had just picked.
  const signature = String(stepCount);
  if (select.dataset.signature === signature) return;
  const previous = select.value;

  const options = [{ value: "0", text: "At the very beginning" }];
  for (let n = 1; n <= stepCount; n++) {
    options.push({
      value: String(n),
      text: n === stepCount ? `After step ${n} (at the end)` : `After step ${n}`,
    });
  }

  select.innerHTML = "";
  options.forEach(({ value, text }) => {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = text;
    select.appendChild(opt);
  });
  select.dataset.signature = signature;
  // Default to "at the end", the common case -- but keep the user's
  // existing choice if it's still a valid option after the rebuild.
  select.value = options.some((o) => o.value === previous) ? previous : String(stepCount);

  buildSpecialActionPositionList(options);
  syncSpecialActionPositionTrigger();
}

// -- Custom dropdown for "Insert position" -----------------------------
//
// The real <select id="special-action-position"> above stays in the
// DOM (hidden) purely to hold the value/options -- its native open
// dropdown is OS-rendered, not a themable HTML element, so it can't be
// given a matching scrollbar/colors the rest of this app has. This
// custom trigger+list pair is what's actually shown; every click here
// writes straight back to the hidden select so nothing else in the
// codebase needs to know this isn't a plain <select> being read.

function buildSpecialActionPositionList(options) {
  // Only the options container is rebuilt here -- the search input
  // just above it (#special-action-position-search) is a permanent
  // fixture of the list markup (see index.html), not regenerated on
  // every rebuild the way the options themselves are whenever the
  // step count changes.
  const container = $("special-action-position-options");
  container.innerHTML = "";
  options.forEach(({ value, text }) => {
    const item = document.createElement("div");
    item.className = "custom-select-option";
    item.dataset.value = value;
    item.dataset.searchText = text.toLowerCase();
    item.textContent = text;
    item.setAttribute("role", "option");
    item.addEventListener("click", () => {
      $("special-action-position").value = value;
      syncSpecialActionPositionTrigger();
      closeSpecialActionPositionList();
    });
    container.appendChild(item);
  });
  // A rebuild (step count changed) should show every option again,
  // not silently keep applying whatever filter was left over from
  // before -- particularly since the previously-matching options may
  // not even exist any more after the rebuild.
  filterSpecialActionPositionList();
}

// Live filter for the "Insert position" dropdown's own search box --
// same case-insensitive substring match against each option's own
// text (e.g. "After step 12") as filterSpecialActionCatalog uses for
// the special-action catalog above, so someone with a long task can
// type "12" and jump straight to it instead of scrolling.
function filterSpecialActionPositionList() {
  const container = $("special-action-position-options");
  if (!container) return;
  const searchInput = $("special-action-position-search");
  const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
  container.querySelectorAll(".custom-select-option").forEach((item) => {
    const matches = !query || (item.dataset.searchText || "").includes(query);
    item.classList.toggle("hidden", !matches);
  });
}

function syncSpecialActionPositionTrigger() {
  const select = $("special-action-position");
  const selectedOption = select.options[select.selectedIndex];
  $("special-action-position-label").textContent = selectedOption ? selectedOption.textContent : "";
  $("special-action-position-list").querySelectorAll(".custom-select-option").forEach((el) => {
    el.classList.toggle("selected", el.dataset.value === select.value);
  });
}

function toggleSpecialActionPositionList() {
  const list = $("special-action-position-list");
  if (list.classList.contains("hidden")) {
    openSpecialActionPositionList();
  } else {
    closeSpecialActionPositionList();
  }
}

// Computes and applies the list's fixed left/top-or-bottom/width/
// max-height from the trigger's current on-screen rect, clamped so it
// can never end up placed off-screen or with a non-positive size --
// see openSpecialActionPositionList's own comment for why clamping
// (rather than trusting the raw numbers) matters specifically for the
// native desktop window.
function positionSpecialActionPositionList() {
  const trigger = $("special-action-position-trigger");
  const list = $("special-action-position-list");
  const rect = trigger.getBoundingClientRect();

  // A zero-size rect means the trigger hasn't actually been laid out
  // yet (or was momentarily detached) -- rather than positioning the
  // list from that bad data (which is how it ends up parked at
  // (0,0) with a 0-width list, effectively invisible even though
  // "open"), bail out and let the caller retry once layout catches
  // up instead.
  if (rect.width <= 0 || rect.height <= 0) return false;

  const viewportWidth = window.innerWidth || document.documentElement.clientWidth || rect.right;
  const viewportHeight = window.innerHeight || document.documentElement.clientHeight || rect.bottom;

  const listMaxHeight = 220;
  const minUsableHeight = 80; // below this, a scrollable list stops being usable at all
  const spaceBelow = viewportHeight - rect.bottom;
  const spaceAbove = rect.top;
  // Prefer opening downward (the common case, and what this always
  // did before); only flip upward when there's genuinely more room
  // that direction AND not enough room below for the full list --
  // avoids flipping for a handful of pixels' difference when both
  // directions already comfortably fit.
  const openUpward = spaceBelow < listMaxHeight + 12 && spaceAbove > spaceBelow;

  // Clamp left/width so the list always stays fully inside the
  // viewport horizontally, even if the trigger's own rect is
  // momentarily reporting a position outside current bounds (seen on
  // embedded WebView controls right after a window resize/DPI change,
  // before every subsequent layout read has caught up -- window size
  // and element rects can briefly disagree there in a way a real
  // browser tab, which owns its whole window, doesn't hit).
  const width = Math.max(1, Math.min(rect.width, viewportWidth - 8));
  const left = Math.min(Math.max(rect.left, 4), Math.max(4, viewportWidth - width - 4));

  list.style.left = `${left}px`;
  list.style.width = `${width}px`;
  if (openUpward) {
    const maxHeight = Math.max(minUsableHeight, Math.min(listMaxHeight, spaceAbove - 12));
    list.style.top = "";
    list.style.bottom = `${Math.max(4, viewportHeight - rect.top + 6)}px`;
    list.style.maxHeight = `${maxHeight}px`;
  } else {
    const maxHeight = Math.max(minUsableHeight, Math.min(listMaxHeight, spaceBelow - 12));
    list.style.bottom = "";
    list.style.top = `${Math.min(rect.bottom + 6, viewportHeight - minUsableHeight - 4)}px`;
    list.style.maxHeight = `${maxHeight}px`;
  }
  return true;
}

function openSpecialActionPositionList() {
  const trigger = $("special-action-position-trigger");
  const list = $("special-action-position-list");

  // Actually reparented to <body> (not just given position:fixed and
  // left in place) the moment it opens -- and moved back afterward,
  // see closeSpecialActionPositionList. position:fixed escaping an
  // ancestor's overflow clipping is correct per spec and is what the
  // very first version of this fix relied on alone, but that still
  // depends on every rendering engine implementing that one specific
  // corner of the spec exactly right, and this app runs inside
  // whatever WebView happens to be installed on a given Windows/Linux
  // machine (WebView2, WebKitGTK, ...), not one single browser this
  // was tested against. Being a literal child of <body> with no
  // clipped ancestor at all removes any dependency on that -- it
  // can't be clipped by .section-box's overflow-y:auto no matter how
  // any particular engine handles position:fixed, because it isn't
  // inside .section-box's subtree anymore, period.
  if (list.parentElement !== document.body) {
    list.dataset.homeParentId = list.parentElement.id;
    document.body.appendChild(list);
  }

  list.classList.remove("hidden");
  $("special-action-position-wrap").classList.add("open");

  // Reset the step-number search box back to empty (showing every
  // option) each time this dropdown opens, rather than silently
  // keeping whatever filter was left over from the last time it was
  // used -- someone reopening this to pick a completely different
  // step shouldn't have to first notice and clear a stale query.
  const searchInput = $("special-action-position-search");
  if (searchInput) {
    searchInput.value = "";
    filterSpecialActionPositionList();
    requestAnimationFrame(() => searchInput.focus());
  }

  // Positioned twice: once synchronously right now (so there's no
  // visible flash of an unpositioned list), and once more on the next
  // frame. The second pass matters on its own, not just as a nicety:
  // the list was *just* reparented to <body> a moment ago, and this
  // embedded app's WebView control doesn't always guarantee that the
  // trigger's getBoundingClientRect()/window.innerHeight reads
  // immediately after a DOM change like that already reflect a fully
  // settled layout (the exact same caveat this function already
  // relied on to justify deferring scrollIntoView below by one frame
  // -- previously that deferral covered the scroll-into-view call but
  // not the position/visibility of the list itself, which is what
  // actually needs to be right for it to be seen at all). If the
  // synchronous pass had to bail out on a zero-size rect (trigger not
  // laid out yet), the deferred pass is what actually places it.
  positionSpecialActionPositionList();
  requestAnimationFrame(() => { positionSpecialActionPositionList(); });

  const selected = list.querySelector(".custom-select-option.selected");
  if (selected) {
    // Deferred to the next frame, not called synchronously here --
    // the list was *just* reparented to <body> and given its fixed
    // position via the inline styles set immediately above, and the
    // browser hasn't necessarily finished applying/laying out that
    // yet at this exact point in the same synchronous click handler.
    // Calling scrollIntoView before that layout settles can make it
    // decide the selected option needs the *page* scrolled to reach
    // it (since the list doesn't look like it's really fixed in place
    // yet) rather than just the list's own internal overflow -- which
    // fires as an ordinary page scroll event and immediately triggers
    // this same dropdown's own "closes on ancestor scroll" listener
    // just below, undoing the open that was mid-flight. Waiting one
    // frame lets layout catch up first, so the scroll this triggers
    // (if any) is confined to the list's own internal scrollbar the
    // way it's supposed to be.
    requestAnimationFrame(() => selected.scrollIntoView({ block: "nearest" }));
  }
  // A short-lived grace flag, not just the deferral above -- belt and
  // suspenders for the exact same race, in case *any* scroll (from
  // scrollIntoView or otherwise) lands in the same tick this list
  // opens in. See the "scroll" listener's own check on this flag.
  _positionListJustOpened = true;
  requestAnimationFrame(() => { _positionListJustOpened = false; });
}

let _positionListJustOpened = false;

function closeSpecialActionPositionList() {
  const list = $("special-action-position-list");
  list.classList.add("hidden");
  $("special-action-position-wrap").classList.remove("open");
  // Moved back into its original spot in the form -- not strictly
  // required for anything to keep working (every lookup uses
  // getElementById, which doesn't care where in the DOM an element
  // actually lives), but leaving it parked under <body> indefinitely
  // would mean it silently survives a full renderEditState() re-render
  // of the form around it, and (harmlessly, but confusingly) show up
  // as a stray, always-hidden <body> child if anyone goes looking in
  // devtools.
  const homeParent = document.getElementById(list.dataset.homeParentId || "");
  if (homeParent && list.parentElement === document.body) {
    homeParent.appendChild(list);
  }
}

let pendingSpecialAction = null; // {actionId, label, valueLabel, valueMin, valueMax} while the value form is open

function renderSpecialActionCatalog(catalog) {
  const container = $("special-action-catalog");
  if (container.dataset.built === "true") return; // static for the life of the app -- build once
  container.innerHTML = "";

  const categories = [];
  const byCategory = {};
  catalog.forEach((action) => {
    if (!byCategory[action.category]) {
      byCategory[action.category] = [];
      categories.push(action.category);
    }
    byCategory[action.category].push(action);
  });

  let number = 1;
  categories.forEach((category) => {
    const heading = document.createElement("div");
    heading.className = "special-action-category";
    heading.textContent = category;
    heading.dataset.categoryHeading = category;
    container.appendChild(heading);

    byCategory[category].forEach((action) => {
      const item = document.createElement("div");
      item.className = "task-picker-item special-action-item";

      const row = document.createElement("div");
      row.className = "special-action-item-row";
      row.addEventListener("click", () => {
        if (action.actionId === "screenshot") {
          openScreenshotForm();
        } else if (action.actionId === "screen_recording_start") {
          openScreenRecordingForm();
        } else if (action.actionId === "screen_recording_stop") {
          openStopRecordingForm();
        } else if (action.actionId === "record_mouse_events") {
          confirmSpecialActionRecording("mouse");
        } else if (action.actionId === "record_keyboard_events") {
          confirmSpecialActionRecording("keyboard");
        } else if (action.needsValue) {
          openSpecialActionValueForm(action);
        } else {
          insertSpecialActionAtSelectedPosition(action.actionId, null);
        }
      });

      const num = document.createElement("div");
      num.className = "task-picker-item-number";
      num.textContent = `${number}.`;
      number += 1;
      const name = document.createElement("div");
      name.className = "task-picker-item-name";
      name.textContent = action.label;
      if (action.sessionEnding) {
        const badge = document.createElement("span");
        badge.className = "session-ending-badge";
        badge.textContent = "\u26A0 ends session";
        name.appendChild(document.createTextNode(" "));
        name.appendChild(badge);
      }
      row.appendChild(num);
      row.appendChild(name);

      const description = document.createElement("div");
      description.className = "special-action-description hidden";
      description.textContent = action.description || "";

      if (action.description) {
        const infoBtn = document.createElement("button");
        infoBtn.type = "button";
        infoBtn.className = "special-action-info-btn";
        infoBtn.title = "What does this do?";
        infoBtn.textContent = "\u25BC"; // down arrow -- same disclosure affordance Queue's cards use
        infoBtn.addEventListener("click", (e) => {
          e.stopPropagation(); // don't also trigger row's insert click
          const expanded = !description.classList.contains("hidden");
          description.classList.toggle("hidden", expanded);
          infoBtn.textContent = expanded ? "\u25BC" : "\u25B2";
        });
        row.appendChild(infoBtn);
      }

      item.appendChild(row);
      item.appendChild(description);
      // Search text for filterSpecialActionCatalog below -- name plus
      // description, so typing e.g. "prtsc" or a word only found in
      // the longer description still finds the right action.
      item.dataset.searchText = `${action.label} ${action.description || ""}`.toLowerCase();
      item.dataset.category = category;
      container.appendChild(item);
    });
  });
  filterSpecialActionCatalog();
  container.dataset.built = "true";
}

// Live filter for the special-action catalog's own search box (see
// index.html's #special-action-search) -- case-insensitive substring
// match against each item's name+description (set above as
// item.dataset.searchText), hiding whole categories once none of
// their items match rather than leaving an empty heading floating.
function filterSpecialActionCatalog() {
  const container = $("special-action-catalog");
  if (!container) return;
  const searchInput = $("special-action-search");
  const query = (searchInput ? searchInput.value : "").trim().toLowerCase();

  const visibleByCategory = {};
  container.querySelectorAll(".special-action-item").forEach((item) => {
    const matches = !query || (item.dataset.searchText || "").includes(query);
    item.classList.toggle("hidden", !matches);
    if (matches) visibleByCategory[item.dataset.category] = true;
  });
  container.querySelectorAll(".special-action-category").forEach((heading) => {
    heading.classList.toggle("hidden", !visibleByCategory[heading.dataset.categoryHeading]);
  });
}

function openSpecialActionValueForm(action) {
  pendingSpecialAction = action;
  $("special-action-value-label").textContent = action.valueLabel || "Value";
  const input = $("special-action-value-input");
  input.min = action.valueMin;
  input.max = action.valueMax;
  input.value = Math.round((action.valueMin + action.valueMax) / 2);
  $("special-action-value-form").classList.remove("hidden");
}

function closeSpecialActionValueForm() {
  pendingSpecialAction = null;
  $("special-action-value-form").classList.add("hidden");
}

function insertSpecialActionAtSelectedPosition(actionId, value, params) {
  const position = Number($("special-action-position").value || 0);
  pywebview.api.insert_special_action(position, actionId, value, params || null);
}

// Standalone "Insert a wait" -- see index.html's own on-page copy for
// the "why not just wait_delay" reasoning (ms precision, and
// wait_delay is gone from the catalog entirely now -- see
// special_actions.py's own CATALOG comment). Reuses the SAME shared
// "Insert position" selector every other insert-at-a-position action
// in this section already does (special-action-position) -- one
// target position, then a choice of what actually goes there, exactly
// the same shape as everything else here.
function insertWaitEventAtSelectedPosition() {
  const position = Number($("special-action-position").value || 0);
  const duration = $("wait-event-duration-input").value;
  pywebview.api.edit_insert_wait_event(position, duration);
}

// -- Conditional logic (IF / ELSE IF / ELSE) -- see events.py's own
// IfEvent/Condition docstrings for the full feature. One shared
// condition-builder form serves BOTH "start a new IF block" and "add
// an ELSE IF to an existing one" (an ELSE needs no condition at all)
// -- rather than two separate half-forms, a single toggle
// (conditional-action-select) decides which extra controls show and
// what the commit button actually does, keeping the whole thing one
// coherent form instead of two easily-confused ones.

function updateConditionalFormVisibility() {
  const action = $("conditional-action-select").value;
  const isAddBranch = action === "add_branch";
  $("conditional-branch-target-fields").classList.toggle("hidden", !isAddBranch);

  // A plain ELSE has no condition of its own -- only shown/needed for
  // "start a new IF" or "add an ELSE IF".
  const branchKind = $("conditional-branch-kind-select").value;
  const needsCondition = !isAddBranch || branchKind === "else_if";
  $("conditional-condition-fields").classList.toggle("hidden", !needsCondition);

  const kind = $("conditional-condition-kind-select").value;
  const isVariableCompare = kind === "variable_compare";
  $("conditional-variable-compare-fields").classList.toggle("hidden", !isVariableCompare);

  const rightType = $("conditional-right-type-select").value;
  $("conditional-right-value-label").textContent =
    rightType === "variable" ? "Variable name to compare against" : "Text to compare against";

  $("conditional-insert-btn").textContent = isAddBranch ? "ADD BRANCH" : "INSERT IF BLOCK";
}

// Populates the "Which IF block" dropdown from the CURRENTLY loaded
// task's own steps -- called from renderEditState below whenever the
// step list changes, so it always reflects the real, current set of
// IF blocks rather than going stale after an insert/delete/move.
function populateConditionalBranchIfSelect(steps) {
  const select = $("conditional-branch-if-select");
  const previousValue = select.value;
  select.innerHTML = "";
  (steps || []).forEach((step) => {
    if (!step.isIfEvent) return;
    const opt = document.createElement("option");
    opt.value = String(step.position - 1);  // step_index (0-based) -- position is 1-based
    opt.textContent = `Step ${step.position}: ${step.text}`;
    select.appendChild(opt);
  });
  if (select.querySelector(`option[value="${previousValue}"]`)) {
    select.value = previousValue;
  }
}

function buildConditionDictFromForm() {
  const kind = $("conditional-condition-kind-select").value;
  if (kind !== "variable_compare") {
    return { kind };
  }
  return {
    kind: "variable_compare",
    left_variable: $("conditional-left-variable-input").value.trim(),
    operator: $("conditional-operator-select").value,
    right_type: $("conditional-right-type-select").value,
    right_value: $("conditional-right-value-input").value,
  };
}

function insertConditionalAtSelectedPosition() {
  const action = $("conditional-action-select").value;
  if (action === "add_branch") {
    const ifStepIndex = Number($("conditional-branch-if-select").value || 0);
    const branchKind = $("conditional-branch-kind-select").value;
    const isElseIf = branchKind === "else_if";
    const condition = isElseIf ? buildConditionDictFromForm() : null;
    pywebview.api.insert_else_branch(ifStepIndex, isElseIf, condition);
  } else {
    const position = Number($("special-action-position").value || 0);
    const condition = buildConditionDictFromForm();
    pywebview.api.insert_if_block(position, condition);
  }
}

// -- Loops (REPEAT) -- a SEPARATE set of condition-input fields from
// the conditional form above (not shared), even though the shape is
// identical -- avoids any risk of cross-contamination between
// "insert an IF block" and "insert a loop" if someone fills in one
// form then clicks the OTHER section's own button by mistake, since
// both sections are visible on screen at the same time.

function updateLoopFormVisibility() {
  const kind = $("loop-kind-select").value;
  const isWhile = kind === "while";
  const isForEach = kind === "for_each";
  $("loop-count-fields").classList.toggle("hidden", isWhile || isForEach);
  $("loop-while-fields").classList.toggle("hidden", !isWhile);
  $("loop-for-each-fields").classList.toggle("hidden", !isForEach);

  const conditionKind = $("loop-condition-kind-select").value;
  const isVariableCompare = conditionKind === "variable_compare";
  $("loop-variable-compare-fields").classList.toggle("hidden", !isVariableCompare);

  const rightType = $("loop-right-type-select").value;
  $("loop-right-value-label").textContent =
    rightType === "variable" ? "Variable name to compare against" : "Text to compare against";
}

function buildLoopConditionDictFromForm() {
  const kind = $("loop-condition-kind-select").value;
  if (kind !== "variable_compare") {
    return { kind };
  }
  return {
    kind: "variable_compare",
    left_variable: $("loop-left-variable-input").value.trim(),
    operator: $("loop-operator-select").value,
    right_type: $("loop-right-type-select").value,
    right_value: $("loop-right-value-input").value,
  };
}

function insertLoopAtSelectedPosition() {
  const position = Number($("special-action-position").value || 0);
  const kind = $("loop-kind-select").value;
  const maxIterations = $("loop-max-iterations-input").value;
  const indexVariableName = $("loop-index-variable-input").value.trim();
  if (kind === "count") {
    const count = $("loop-count-input").value;
    pywebview.api.insert_loop(position, "count", count, null, maxIterations,
      indexVariableName, "", "");
  } else if (kind === "for_each") {
    const listVariableName = $("loop-list-variable-input").value.trim();
    const itemVariableName = $("loop-item-variable-input").value.trim();
    pywebview.api.insert_loop(position, "for_each", 1, null, maxIterations,
      indexVariableName, listVariableName, itemVariableName);
  } else {
    const condition = buildLoopConditionDictFromForm();
    pywebview.api.insert_loop(position, "while", 1, condition, maxIterations,
      indexVariableName, "", "");
  }
}


// -- Edit Task overview (read-only flowchart-style rendering of a --
// -- task's own conditional branching) -- see webui_app.py's own --
// -- get_edit_task_overview/_build_task_overview_tree docstrings. --
// Fetched on demand (not part of the regular state push cycle) --
// building the tree is real recursive work, wasted on every single
// edit if it ran whether or not anyone's actually looking at it.

let editOverviewVisible = false;

// Opens the documentation window (see webui_app.py's own Api.open_doc_
// window/open_doc_window_from_running_app), optionally jumping
// straight to a specific section -- used by every "Learn more" link
// that replaced a bulky inline explanation throughout this app's own
// UI. Fire-and-forget -- the doc window is a separate pywebview
// window with no state this page needs back from it.
function openDocWindow(sectionId) {
  pywebview.api.open_doc_window(sectionId || "");
}

// One delegated listener for EVERY "Learn more" link anywhere in this
// app's own UI, rather than wiring each individually -- any element
// matching `.doc-link[data-doc-section]`, present now or added later,
// just works with no further app.js changes needed. See doc.js's own
// identical reasoning for its in-content cross-links.
document.addEventListener("click", (e) => {
  const link = e.target.closest(".doc-link[data-doc-section]");
  if (!link) return;
  e.preventDefault();
  openDocWindow(link.dataset.docSection);
});

// Same delegated-listener idea, for a plain in-app "jump to this
// other nav section" link (see the Schedule section's own reboot-
// survival note, which links to Settings) -- reuses switchToSection,
// the same function every nav-item button itself calls.
document.addEventListener("click", (e) => {
  const link = e.target.closest(".nav-link-inline[data-goto-section]");
  if (!link) return;
  e.preventDefault();
  switchToSection(link.dataset.gotoSection);
});

function toggleEditOverview() {
  editOverviewVisible = !editOverviewVisible;
  $("edit-overview-container").classList.toggle("hidden", !editOverviewVisible);
  $("edit-steps-list").classList.toggle("hidden", editOverviewVisible);
  $("edit-overview-toggle-btn").textContent =
    editOverviewVisible ? "BACK TO STEP LIST" : "VIEW AS FLOWCHART";
  if (editOverviewVisible) {
    refreshEditOverview();
  }
}

function refreshEditOverview() {
  pywebview.api.get_edit_task_overview().then((result) => {
    const container = $("edit-overview-tree");
    container.innerHTML = "";
    if (!result || !result.ok || !result.tree) {
      const msg = document.createElement("p");
      msg.className = "muted-note";
      msg.textContent = "No task loaded.";
      container.appendChild(msg);
      return;
    }
    renderOverviewSequence(result.tree, container);
  });
}

function renderOverviewSequence(node, container) {
  const children = node.children || [];
  if (children.length === 0) {
    const empty = document.createElement("p");
    empty.className = "muted-note";
    empty.textContent = "This task has no steps yet.";
    container.appendChild(empty);
    return;
  }
  children.forEach((child, i) => {
    if (child.type === "if_block") {
      container.appendChild(buildOverviewIfBlock(child));
    } else if (child.type === "loop") {
      container.appendChild(buildOverviewLoop(child));
    } else {
      container.appendChild(buildOverviewStepBox(child));
    }
    if (i < children.length - 1) {
      container.appendChild(buildOverviewConnector());
    }
  });
}

function buildOverviewStepBox(step) {
  const box = document.createElement("div");
  box.className = "overview-step-box";
  box.textContent = step.text;
  return box;
}

function buildOverviewConnector() {
  const connector = document.createElement("div");
  connector.className = "overview-connector";
  connector.textContent = "\u2193";
  return connector;
}

// A loop renders as its own single, bracketed box -- unlike an
// if-block (multiple SIDE-BY-SIDE branches, since only one of them
// ever runs), a loop has just ONE body that may run multiple times,
// so a single box with a "loops back to the top" footer reads more
// accurately than borrowing the if-block's own branch layout.
function buildOverviewLoop(loop) {
  const wrapper = document.createElement("div");
  wrapper.className = "overview-loop";

  const label = document.createElement("div");
  label.className = "overview-loop-label";
  label.textContent = "\u21BB " + loop.label;
  wrapper.appendChild(label);

  const body = document.createElement("div");
  body.className = "overview-loop-body";
  if (!loop.children || loop.children.length === 0) {
    const empty = document.createElement("div");
    empty.className = "overview-branch-empty";
    empty.textContent = "(no steps)";
    body.appendChild(empty);
  } else {
    renderOverviewSequence({ children: loop.children }, body);
  }
  wrapper.appendChild(body);

  const footer = document.createElement("div");
  footer.className = "overview-loop-footer";
  footer.textContent = "\u21BA back to top of loop";
  wrapper.appendChild(footer);

  return wrapper;
}

function buildOverviewIfBlock(block) {
  const wrapper = document.createElement("div");
  wrapper.className = "overview-if-block";
  (block.branches || []).forEach((branch) => {
    const branchEl = document.createElement("div");
    branchEl.className = "overview-branch";

    const label = document.createElement("div");
    label.className = "overview-branch-label";
    label.textContent = branch.label;
    branchEl.appendChild(label);

    const body = document.createElement("div");
    body.className = "overview-branch-body";
    if (!branch.children || branch.children.length === 0) {
      const empty = document.createElement("div");
      empty.className = "overview-branch-empty";
      empty.textContent = "(no steps)";
      body.appendChild(empty);
    } else {
      renderOverviewSequence({ children: branch.children }, body);
    }
    branchEl.appendChild(body);

    wrapper.appendChild(branchEl);
  });
  return wrapper;
}

// -- Mouse Events / Keyboard Events: F5-driven real-action recording --------
//
// Unlike every other special action, picking one of these doesn't
// insert anything by itself -- it arms a hotkey (see
// hotkeys.DEFAULT_SPECIAL_ACTION_TOGGLE/_CANCEL, customizable in
// Customize Hotkeys same as every other one) to record a real mouse
// or keyboard action and splice whatever gets captured into the task
// at the position chosen below. See webui_app.py's
// begin_special_action_recording for the full state machine this
// drives.

function confirmSpecialActionRecording(kind) {
  const position = Number($("special-action-position").value || 0);
  const hotkeys = window.__latestHotkeys || {};
  const toggleKey = hotkeys.special_action_toggle || "F5";
  const cancelKey = hotkeys.special_action_cancel || "F6";
  const KIND_NOUNS = { mouse: "mouse", keyboard: "keyboard" };
  const KIND_TITLES = { mouse: "Mouse", keyboard: "Keyboard" };
  const noun = KIND_NOUNS[kind] || kind;
  showConfirmDialog(
    `You're about to record a real ${noun} action. Close this dialog, then press ` +
    `${toggleKey} to start recording -- do the ${noun} action (mouse recording ` +
    `includes clicks, drags, and scrolling) -- then press ${toggleKey} ` +
    `again to stop. Whatever was captured gets inserted as step(s) right where you have ` +
    `the position set now. Press ${cancelKey} at any time to cancel instead, or a Cancel ` +
    `button will be shown here while this is waiting. If ${toggleKey} isn't pressed within ` +
    `a minute, this cancels itself automatically.`,
    { title: `Record ${KIND_TITLES[kind] || kind} Events`, confirmLabel: "Got it, arm it", danger: false },
  ).then((proceed) => {
    if (!proceed) return;
    pywebview.api.begin_special_action_recording(kind, position);
  });
}

function cancelSpecialActionRecording() {
  pywebview.api.cancel_special_action_recording();
}

function renderSpecialActionRecordingStatus(state) {
  const block = $("special-action-recording-status");
  const s = state.specialActionRecordingState;
  const hotkeys = window.__latestHotkeys || {};
  const cancelKey = hotkeys.special_action_cancel || "F6";
  $("special-action-recording-cancel-hotkey").textContent = cancelKey;
  if (s === "idle") {
    block.classList.add("hidden");
  } else {
    block.classList.remove("hidden");
    const KIND_NOUNS = { mouse: "mouse", keyboard: "keyboard" };
    const kindLabel = KIND_NOUNS[state.specialActionRecordingKind] || state.specialActionRecordingKind;
    const toggleKey = hotkeys.special_action_toggle || "F5";
    if (s === "waiting_for_start") {
      $("special-action-recording-status-text").textContent =
        `Waiting for ${toggleKey} to start recording ${kindLabel} events...`;
    } else if (s === "recording") {
      $("special-action-recording-status-text").textContent =
        `Recording ${kindLabel} events -- press ${toggleKey} again to stop.`;
    }
  }
  setFieldError("special-action-recording-error", state.specialActionRecordingError || "");
  showToast("special-action-recording-toast", state.specialActionRecordingToast);
}

// -- Screen IR insertion from Edit Task: same arm-then-wait shape as ---------
// Insert Mouse/Keyboard Events above, driven by begin_screen_ir_edit_recording/
// cancel_screen_ir_edit_recording in webui_app.py. Reuses the SAME position
// picker (#special-action-position) the special-action catalog already has,
// since it's the same "where in the task does this go" question either way.

function confirmScreenIREditRecording() {
  const position = Number($("special-action-position").value || 0);
  const hotkeys = window.__latestHotkeys || {};
  const toggleKey = hotkeys.screen_ir_toggle || "Ctrl+Alt+Shift+I";
  showConfirmDialog(
    `You're about to capture a new Image Recognition (Screen IR) step. Close this ` +
    `dialog, then switch to your target application, then press ${toggleKey} to start: ` +
    `the screen freezes and walks you through selecting the element and the click(s)/` +
    `move(s) to perform on it. Press ${toggleKey} again at any point to cancel instead. ` +
    `Whatever gets captured is inserted right where you have the position set now. If ` +
    `${toggleKey} isn't pressed within a minute, this cancels itself automatically.`,
    { title: "Insert Screen IR", confirmLabel: "Got it, arm it", danger: false },
  ).then((proceed) => {
    if (!proceed) return;
    pywebview.api.begin_screen_ir_edit_recording(position);
  });
}

function cancelScreenIREditRecording() {
  pywebview.api.cancel_screen_ir_edit_recording();
}

function renderScreenIREditStatus(state) {
  const block = $("screen-ir-edit-status");
  const s = state.screenIREditState;
  const active = !!state.screenIREditActive;
  const hotkeys = window.__latestHotkeys || {};
  const toggleKey = hotkeys.screen_ir_toggle || "Ctrl+Alt+Shift+I";
  if (s === "idle" && !active) {
    block.classList.add("hidden");
  } else {
    block.classList.remove("hidden");
    if (active) {
      $("screen-ir-edit-status-text").textContent =
        `Screen IR is open on your screen -- follow the on-screen instructions, ` +
        `or press ${toggleKey} again to cancel it.`;
    } else if (s === "waiting_for_start") {
      $("screen-ir-edit-status-text").textContent =
        `Waiting for ${toggleKey} to start the Screen IR capture...`;
    }
  }
  setFieldError("screen-ir-edit-error", state.screenIREditError || "");
  showToast("screen-ir-edit-toast", state.screenIREditToast);
}

// -- Screenshot: full screen vs. drag-to-select region -----------------------

let pendingScreenshotRegion = null; // {x, y, width, height} once selected, else null (= full screen)

function openScreenshotForm() {
  pendingScreenshotRegion = null;
  $("screenshot-mode-full").checked = true;
  $("screenshot-region-block").classList.add("hidden");
  setScreenshotRegionStatus("", "info");
  $("special-action-screenshot-form").classList.remove("hidden");
}

function closeScreenshotForm() {
  pendingScreenshotRegion = null;
  $("special-action-screenshot-form").classList.add("hidden");
}

function syncScreenshotRegionBlockVisibility() {
  $("screenshot-region-block").classList.toggle("hidden", !$("screenshot-mode-region").checked);
}

// Sets #screenshot-region-status's text AND which message-box variant
// it displays as -- "info" while a selection is in progress (a plain
// status update, not a result), "error" for anything that needs the
// person to try again, "success" once a region is actually captured.
// Reuses the same .toast-success/.toast-info/.field-error box styles
// as everywhere else in the app rather than plain muted text, so this
// reads as a real result the way the rest of the app's feedback does.
function setScreenshotRegionStatus(text, kind) {
  const el = $("screenshot-region-status");
  el.textContent = text;
  el.classList.remove("toast-success", "toast-info", "field-error", "muted-note");
  el.classList.add(text ? (kind === "success" ? "toast-success"
    : kind === "error" ? "field-error" : "toast-info") : "muted-note");
}

function selectScreenshotRegion() {
  setScreenshotRegionStatus(
    "Freezing your screen and opening the region selector...", "info");
  pywebview.api.select_screenshot_region().then((result) => {
    if (!result || result.cancelled) {
      pendingScreenshotRegion = null;
      setScreenshotRegionStatus("No region selected -- try again.", "error");
      return;
    }
    // previewPngBase64 (see overlay.py's select_screen_region) rides
    // along on this same result -- kept here so confirmScreenshotInsert
    // can hand it straight to insert_special_action, which persists it
    // to a real file and drops the raw bytes before the step is ever
    // saved (see webui_app.py's own insert_special_action comment).
    pendingScreenshotRegion = result;
    setScreenshotRegionStatus(
      `Selected: ${result.width}\u00D7${result.height} at (${result.x}, ${result.y})`, "success");
  });
}

function confirmScreenshotInsert() {
  const region = $("screenshot-mode-region").checked ? pendingScreenshotRegion : null;
  if ($("screenshot-mode-region").checked && !region) {
    setScreenshotRegionStatus("Drag to select a region first.", "error");
    return;
  }
  if (region) {
    const params = { mode: "region", x: region.x, y: region.y, width: region.width, height: region.height };
    if (region.previewPngBase64) params.previewPngBase64 = region.previewPngBase64;
    insertSpecialActionAtSelectedPosition("screenshot", null, params);
    closeScreenshotForm();
    return;
  }
  // Full screen mode: no region-select overlay happened, so there's
  // no frozen image to crop a preview from yet -- take one small,
  // separate capture now (see webui_app.py's
  // capture_full_screenshot_preview). Never blocks the insert if it
  // fails; the step is inserted either way, just without a preview.
  pywebview.api.capture_full_screenshot_preview().then((result) => {
    const params = { mode: "full" };
    if (result && result.previewPngBase64) params.previewPngBase64 = result.previewPngBase64;
    insertSpecialActionAtSelectedPosition("screenshot", null, params);
    closeScreenshotForm();
  });
}

// -- Start Screen Recording: framerate/quality/audio settings ---------------

let lastEditQualityLabels = QUALITY_LABELS_FALLBACK;
let lastEditMicrophones = [];

function openScreenRecordingForm() {
  $("recording-name-input").value = "";
  $("recording-duration-hh").value = "";
  $("recording-duration-mm").value = "";
  $("recording-duration-ss").value = "";
  setFieldError("recording-duration-error", "");
  hideToast("recording-position-error");
  $("special-action-recording-form").classList.remove("hidden");
}

function closeScreenRecordingForm() {
  $("special-action-recording-form").classList.add("hidden");
}

// -- Stop Screen Recording: live nesting check before inserting --------------

function openStopRecordingForm() {
  hideToast("stop-recording-error");
  $("special-action-stop-recording-form").classList.remove("hidden");
}

function closeStopRecordingForm() {
  $("special-action-stop-recording-form").classList.add("hidden");
}

function confirmStopRecordingInsert() {
  const position = Number($("special-action-position").value || 0);
  // Mirrors confirmScreenRecordingInsert's own Start-side check above,
  // for the opposite problem: a Stop with no still-open Start before it
  // can never do anything useful when this task plays (see
  // insert_special_action's own save-time backstop for the same check,
  // kept as-is server-side -- this is the earlier, friendlier, specific-
  // step-naming version of it, not a replacement).
  const { depth } = screenRecordingOpenBefore(currentEditSteps, position);
  if (depth <= 0) {
    showToast("stop-recording-error",
      "Can't insert here -- there's no Start Screen Recording running before this point to stop.",
      8000, "error");
    return;
  }
  insertSpecialActionAtSelectedPosition("screen_recording_stop", null);
  closeStopRecordingForm();
}

// Parses the HH/MM/SS duration fields into whole seconds, mirroring
// exactly how the Schedule section's own time-of-day fields validate
// (see updateDayNameField / the backend's parse_clock_time_fields for
// the same "each field has its own valid range" approach): leave all
// three blank to mean "no duration at all" (the same still-supported
// "just insert Start, I'll place Stop myself" behavior as before),
// fill in any of them to mean a real duration, and validate each
// field's own range individually rather than accepting anything that
// merely looks like three numbers -- giving a specific, field-level
// error message instead of one generic "enter HH:MM:SS" message that
// doesn't say what was actually wrong. Returns {seconds, error} --
// exactly one of the two is ever non-null.
function parseDurationFields() {
  const hhStr = $("recording-duration-hh").value.trim();
  const mmStr = $("recording-duration-mm").value.trim();
  const ssStr = $("recording-duration-ss").value.trim();
  if (!hhStr && !mmStr && !ssStr) return { seconds: null, error: null };

  const hh = hhStr === "" ? 0 : Number(hhStr);
  const mm = mmStr === "" ? 0 : Number(mmStr);
  const ss = ssStr === "" ? 0 : Number(ssStr);
  if (!Number.isInteger(hh) || hh < 0) {
    return { seconds: null, error: "Hours must be a whole number, 0 or more." };
  }
  if (!Number.isInteger(mm) || mm < 0 || mm > 59) {
    return { seconds: null, error: "Minutes must be a whole number between 0 and 59." };
  }
  if (!Number.isInteger(ss) || ss < 0 || ss > 59) {
    return { seconds: null, error: "Seconds must be a whole number between 0 and 59." };
  }
  const total = hh * 3600 + mm * 60 + ss;
  if (total <= 0) {
    return {
      seconds: null,
      error: "Duration must be greater than zero -- leave Hours/Minutes/Seconds "
             + "all blank instead if you don't want an automatic stop.",
    };
  }
  return { seconds: total, error: null };
}

function syncRecordingMicBlockVisibility() {
  const micNeeded = $("recording-audio-microphone").checked || $("recording-audio-both").checked;
  $("recording-mic-device-block").classList.toggle("hidden", !micNeeded);
}

function renderRecordingFormMicList(microphones) {
  lastEditMicrophones = microphones || [];
  const container = $("recording-mic-device-list");
  const signature = lastEditMicrophones.map((m) => m.index).join(",");
  if (container.dataset.signature === signature) return;
  container.innerHTML = "";
  lastEditMicrophones.forEach((mic) => {
    const row = document.createElement("label");
    row.className = "radio-row";
    const input = document.createElement("input");
    input.type = "radio";
    input.name = "recording-mic-device";
    input.value = String(mic.index);
    input.checked = !!mic.is_default;
    row.appendChild(input);
    row.appendChild(document.createTextNode(
      mic.name + (mic.is_default ? " (system default)" : "")));
    container.appendChild(row);
  });
  container.dataset.signature = signature;
}

function confirmScreenRecordingInsert() {
  const position = Number($("special-action-position").value || 0);
  // Live nesting check -- covers BOTH ways this form can insert a Start
  // (no duration below, or bundled with its own auto-inserted Stop via
  // insert_screen_recording_with_duration): either one would begin a
  // second, overlapping recording on top of one that's already open at
  // this position, so both are blocked here, before either Api call,
  // exactly like a Stop with nothing to stop is blocked in
  // confirmStopRecordingInsert below. Kept in front of the duration-
  // format check (not after it) -- which position was chosen is wrong
  // regardless of whether the duration fields also happen to be wrong,
  // and this is the more fundamental reason ("pick a different position",
  // not "fix what you typed here").
  const { depth, openStartPosition } = screenRecordingOpenBefore(currentEditSteps, position);
  if (depth > 0) {
    showToast("recording-position-error",
      `Can't insert here -- Step ${openStartPosition} (Start Screen Recording) is still ` +
      `running with no Stop Screen Recording after it. Add a Stop Screen Recording after ` +
      `step ${openStartPosition}, or remove it, before starting a new recording.`,
      8000, "error");
    return;
  }
  const audioModeEl = document.querySelector('input[name="recording-audio-mode"]:checked');
  const micDeviceEl = document.querySelector('input[name="recording-mic-device"]:checked');
  const params = {
    recordingName: $("recording-name-input").value.trim(),
    framerate: Number($("recording-framerate").value),
    qualityIndex: Number($("recording-quality").value),
    audioMode: audioModeEl ? audioModeEl.value : "internal",
    micDeviceIndex: micDeviceEl ? Number(micDeviceEl.value) : null,
  };
  const { seconds: durationSeconds, error } = parseDurationFields();
  if (error) {
    setFieldError("recording-duration-error", error);
    return;
  }
  setFieldError("recording-duration-error", "");
  if (durationSeconds === null) {
    // No duration given -- exactly the old behavior: just the start
    // action, left for the person to pair with their own manually-
    // inserted Stop Screen Recording wherever they want it.
    insertSpecialActionAtSelectedPosition("screen_recording_start", null, params);
  } else {
    // Bundles start + a matching stop, `durationSeconds` apart, in
    // one atomic call -- see webui_app.py's
    // insert_screen_recording_with_duration for why this is one
    // dedicated method rather than two separate insert calls from
    // here.
    pywebview.api.insert_screen_recording_with_duration(position, params, durationSeconds);
  }
  closeScreenRecordingForm();
}

function saveEditTask() {
  pywebview.api.save_edit_task();
}

// -- LOGS section ---------------------------------------------------------------

let logFilterSection = "all";
let logFilterStatus = "all";
let lastLogEntries = [];

function buildLogEntryRow(entry) {
  const row = document.createElement("div");
  row.className = `log-entry status-${entry.status}`;

  const top = document.createElement("div");
  top.className = "log-entry-top";

  const left = document.createElement("div");
  const nameSpan = document.createElement("span");
  nameSpan.className = "log-entry-name";
  nameSpan.textContent = entry.name;
  const sep = document.createTextNode(" \u2014 ");
  const actionSpan = document.createElement("span");
  actionSpan.className = "log-entry-action";
  actionSpan.textContent = entry.action;
  left.appendChild(nameSpan);
  left.appendChild(sep);
  left.appendChild(actionSpan);

  const status = document.createElement("div");
  status.className = "log-entry-status";
  status.textContent = entry.status.replace("_", " ");

  top.appendChild(left);
  top.appendChild(status);
  row.appendChild(top);

  if (entry.description) {
    const desc = document.createElement("div");
    desc.className = "log-entry-desc";
    desc.textContent = entry.description;
    row.appendChild(desc);
  }

  const times = document.createElement("div");
  times.className = "log-entry-times";
  times.textContent = `Started: ${entry.startedAt}`
    + (entry.endedAt ? `   \u2022   Ended: ${entry.endedAt}` : "");
  row.appendChild(times);

  return row;
}

function applyLogFilters(entries) {
  return entries.filter((e) => {
    if (logFilterSection !== "all" && e.section !== logFilterSection) return false;
    if (logFilterStatus !== "all" && e.status !== logFilterStatus) return false;
    return true;
  });
}

function renderLogState(state) {
  lastLogEntries = state.entries || [];
  // guardedClick (see its own comment) disables log-clear-btn the instant
  // it's clicked, purely to block a double-submit while clear_log is in
  // flight -- it relies on the very next authoritative render of this
  // button's own state to set the real disabled value back, exactly like
  // every other guardedClick button's render function does (see
  // edit-save-btn's identical comment above). Clear Log has no "in
  // progress"/cooldown concept of its own -- it's clickable any time the
  // Logs section is shown, whether the previous clear actually cleared
  // something or came back honest that there was nothing to clear (see
  // clear_log's own webui_app.py docstring) -- so unlike a button whose
  // disabled state is data-driven this is unconditional. Without this
  // line nothing ever reset it: this function already ran on every push
  // (including the one right after clear_log's own response) but never
  // touched .disabled at all, so the button stayed greyed out forever
  // after the first click, on every outcome, until a full page reload.
  // (The one path this alone doesn't cover -- the confirm dialog itself
  // being cancelled, which never reaches the backend at all and so never
  // triggers this push -- is handled directly in clearLog() below.)
  $("log-clear-btn").disabled = false;
  showToast("log-export-error", state.exportError || "", 8000, "error");
  showToast("log-export-toast", state.exportToast);
  showToast("log-clear-toast", state.clearToast, 2500, state.clearToastKind || "success");

  $("log-empty-state").classList.toggle("hidden", lastLogEntries.length > 0);

  const filtered = applyLogFilters(lastLogEntries);
  $("log-filtered-empty-state").classList.toggle(
    "hidden", !(lastLogEntries.length > 0 && filtered.length === 0));

  const list = $("log-list");
  list.innerHTML = "";
  filtered.forEach((entry) => list.appendChild(buildLogEntryRow(entry)));
}
window.renderLogState = renderLogState;

function clearLog() {
  showConfirmDialog("Clear the entire activity log? This can't be undone.", {
    title: "Clear activity log?", confirmLabel: "Clear log", danger: true,
  }).then((proceed) => {
    if (!proceed) {
      // guardedClick already disabled log-clear-btn synchronously on
      // click, before this dialog even opened -- cancelling here never
      // reaches the backend at all, so renderLogState's own reset
      // (which only runs on an actual clear_log response) never fires
      // for this path. Reset it directly, right where the decision not
      // to proceed is made, instead of leaving the person unable to
      // re-click Clear Log for up to guardedClick's own 6-second
      // safety-timeout fallback just because they said "never mind".
      $("log-clear-btn").disabled = false;
      return;
    }
    pywebview.api.clear_log();
  });
}

function exportLog() {
  pywebview.api.export_log().then((result) => {
    // Only set when this session is remote (see webui_app.py's
    // export_log) -- the desktop window still gets its native save
    // dialog and never sees this field at all. A remote client has no
    // access to a save dialog on the host machine, so the browser's
    // own download flow is the equivalent here instead.
    if (!result || !result.remoteDownload) return;
    const blob = new Blob([result.content], { type: "text/plain" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = result.filename || "memory_asst_log.txt";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  });
}

// -- SCHEDULE section --------------------------------------------------------
//
// Both pickers here reuse the exact same sort/search infrastructure as
// Manage's own multi-select pickers (see reRenderPickerById above) --
// the one real difference is *where the checked state lives*: Manage
// tracks its selection purely client-side (a local Set, reset on
// reload), while Schedule's selection is tracked server-side
// (toggle_schedule_task_selection/toggle_schedule_queue_selection),
// the same way everything else in this app that needs to work
// correctly for a remote/web session does -- a local-only Set would
// silently disagree with reality the moment more than one device (or
// a page reload) was involved.

const scheduleRawLists = { tasks: [], queues: [] };
let scheduleSelectedPaths = { tasks: new Set(), queues: new Set() };
let scheduleLocked = false;

function scheduleFilteredSortedList(kind) {
  const pickerId = `schedule-${kind}-picker`;
  const query = getPickerSearchQuery(pickerId);
  const filtered = filterPickerList(scheduleRawLists[kind], query);
  return sortPickerList(filtered, getPickerSortState(pickerId));
}

function updateScheduleSelectAllCheckbox(kind) {
  const visible = scheduleFilteredSortedList(kind);
  const selectAll = $(`schedule-${kind}-select-all`);
  selectAll.checked = visible.length > 0 && visible.every((t) => scheduleSelectedPaths[kind].has(t.path));
  selectAll.disabled = visible.length === 0 || scheduleLocked;
}

function renderSchedulePicker(kind) {
  const pickerId = `schedule-${kind}-picker`;
  updateSortButtonUI(pickerId);

  const rawList = scheduleRawLists[kind];
  const query = getPickerSearchQuery(pickerId);
  const list = scheduleFilteredSortedList(kind);

  const picker = $(pickerId);
  const empty = $(`schedule-${kind}-picker-empty`);
  const noMatches = $(`schedule-${kind}-no-matches`);

  empty.classList.toggle("hidden", rawList.length > 0);
  noMatches.classList.toggle("hidden", !(rawList.length > 0 && query && list.length === 0));
  picker.classList.toggle("hidden", list.length === 0);
  picker.classList.toggle("locked", scheduleLocked);

  picker.innerHTML = "";
  list.forEach((t, i) => {
    const item = document.createElement("div");
    item.className = "task-picker-item";
    item.dataset.path = t.path;
    if (scheduleSelectedPaths[kind].has(t.path)) item.classList.add("checked");

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "task-picker-item-checkbox";
    checkbox.checked = scheduleSelectedPaths[kind].has(t.path);
    checkbox.disabled = scheduleLocked;
    checkbox.addEventListener("click", (e) => e.stopPropagation());
    checkbox.addEventListener("change", () => {
      const method = kind === "tasks"
        ? "toggle_schedule_task_selection" : "toggle_schedule_queue_selection";
      pywebview.api[method](t.path);
    });

    const number = document.createElement("div");
    number.className = "task-picker-item-number";
    number.textContent = `${i + 1}.`;
    const name = document.createElement("div");
    name.className = "task-picker-item-name";
    name.textContent = t.name;
    const date = document.createElement("div");
    date.className = "task-picker-item-date";
    date.textContent = formatPickerDate(t.createdAt);

    item.appendChild(checkbox);
    item.appendChild(number);
    item.appendChild(name);
    item.appendChild(createPriorityTag(t.priority));
    if (kind === "tasks") {
      const interruptBadge = createInterruptibleBadge(t.allowInterrupt);
      if (interruptBadge) item.appendChild(interruptBadge);
    }
    item.appendChild(date);
    item.addEventListener("click", () => { if (!scheduleLocked) checkbox.click(); });
    picker.appendChild(item);
  });
  updateScheduleSelectAllCheckbox(kind);
}

function scheduleSelectAllToggle(kind, checked) {
  // One round trip for the whole visible (filtered) list, not one per
  // item -- see set_schedule_task_selection's own docstring for why
  // that used to make the checkboxes feel unresponsive.
  const paths = scheduleFilteredSortedList(kind).map((t) => t.path);
  const method = kind === "tasks" ? "set_schedule_task_selection" : "set_schedule_queue_selection";
  pywebview.api[method](paths, checked);
}

function scheduleSummaryText(label, names) {
  if (names.length === 0) return `No ${label} selected.`;
  return `Selected ${label.charAt(0).toUpperCase() + label.slice(1)} (${names.length}): ${names.join(", ")}`;
}

const SCHEDULE_KIND_LABELS = { task: "Task", queue: "Queue" };

function renderScheduleTable(items) {
  const body = $("schedule-table-body");
  const table = $("schedule-table");
  const emptyEl = $("schedule-table-empty");
  const selectAll = $("schedule-table-select-all");

  table.classList.toggle("hidden", items.length === 0);
  emptyEl.classList.toggle("hidden", items.length > 0);
  scheduleTableLatestItems = items;

  // Tokens still present in the new data -- anything checked that no
  // longer exists (its own run just finished, or it was cancelled
  // elsewhere) is dropped from the selection automatically rather
  // than silently lingering as a checked-but-invisible entry.
  const validTokens = new Set(items.map((it) => it.token));
  Array.from(scheduleTableSelected).forEach((t) => {
    if (!validTokens.has(t)) scheduleTableSelected.delete(t);
  });

  body.innerHTML = "";
  items.forEach((item) => {
    const tr = document.createElement("tr");
    tr.className = `schedule-table-row-${item.kind}` +
      (item.status === "running" ? " schedule-table-status-running" : "") +
      (item.status === "paused" ? " schedule-table-status-paused" : "");

    const checkboxTd = document.createElement("td");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = scheduleTableSelected.has(item.token);
    // A running item can't be cancelled (see cancel_scheduled_items's
    // own docstring for why) -- disabling its checkbox here makes
    // that a visible, discoverable fact rather than a click that
    // silently does nothing once Cancel Schedule is pressed.
    checkbox.disabled = item.status === "running";
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) scheduleTableSelected.add(item.token);
      else scheduleTableSelected.delete(item.token);
      updateScheduleCancelButton();
      updateScheduleBulkPauseResumeButtons();
      updateScheduleTableSelectAll(items);
    });
    checkboxTd.appendChild(checkbox);

    const idTd = document.createElement("td");
    idTd.textContent = String(item.id);

    const nameTd = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = "schedule-table-kind-badge";
    badge.textContent = SCHEDULE_KIND_LABELS[item.kind] || item.kind;
    nameTd.appendChild(badge);
    nameTd.appendChild(document.createTextNode(item.name));
    if (item.status === "running") {
      const runningNote = document.createElement("span");
      runningNote.className = "hint-inline";
      runningNote.textContent = "  (running)";
      nameTd.appendChild(runningNote);
    }
    if (item.status === "paused") {
      // Same muted, color-coded "tag" language as the priority
      // badges elsewhere (see style.css's own .priority-tag-low) --
      // a paused item's own start_at is frozen (see
      // pause_scheduled_items' docstring), so this needs to read as
      // clearly "not counting down" as the dash the Starts-in column
      // already shows for it, not just a smaller font.
      const pausedBadge = document.createElement("span");
      pausedBadge.className = "schedule-paused-badge";
      pausedBadge.textContent = "PAUSED";
      nameTd.appendChild(pausedBadge);
    }

    const startsTd = document.createElement("td");
    startsTd.textContent = item.startsIn;
    const endsTd = document.createElement("td");
    endsTd.textContent = item.endsIn;
    const repeatsTd = document.createElement("td");
    repeatsTd.textContent = item.recurrenceLabel || "Does not repeat";

    const historyTd = document.createElement("td");
    const history = item.runHistory || [];
    if (history.length > 0) {
      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "schedule-history-toggle-btn";
      toggleBtn.textContent = `${history.length} run${history.length !== 1 ? "s" : ""} \u25BC`;
      toggleBtn.addEventListener("click", () => {
        const expanded = !historyRow.classList.contains("hidden");
        historyRow.classList.toggle("hidden", expanded);
        toggleBtn.textContent = `${history.length} run${history.length !== 1 ? "s" : ""} ${expanded ? "\u25BC" : "\u25B2"}`;
      });
      historyTd.appendChild(toggleBtn);
    } else {
      historyTd.textContent = "\u2014";
    }

    const actionsTd = document.createElement("td");
    // Same toggle-button idea Play/Queue/Record's own pause/resume
    // buttons already use (one button, label and color swap with
    // state) -- just per-row here since, unlike those, several
    // scheduled items can each be independently paused at once. A
    // running item can't be paused (pause_scheduled_items' own
    // docstring: pausing means "hasn't started", not "interrupt a
    // run already in progress" -- Stop already covers that), and
    // resume only ever makes sense on something actually paused.
    if (item.status === "running") {
      const runningLabel = document.createElement("span");
      runningLabel.className = "hint-inline";
      runningLabel.textContent = "\u2014";
      actionsTd.appendChild(runningLabel);
    } else {
      const actionBtn = document.createElement("button");
      actionBtn.type = "button";
      actionBtn.className = "btn schedule-row-pause-btn " +
        (item.status === "paused" ? "btn-success" : "btn-neutral");
      actionBtn.textContent = item.status === "paused" ? "RESUME" : "PAUSE";
      actionBtn.addEventListener("click", () => {
        actionBtn.disabled = true;
        if (item.status === "paused") {
          pywebview.api.resume_scheduled_items([item.token]);
        } else {
          pywebview.api.pause_scheduled_items([item.token]);
        }
      });
      actionsTd.appendChild(actionBtn);
    }

    tr.appendChild(checkboxTd);
    tr.appendChild(idTd);
    tr.appendChild(nameTd);
    tr.appendChild(startsTd);
    tr.appendChild(endsTd);
    tr.appendChild(repeatsTd);
    tr.appendChild(historyTd);
    tr.appendChild(actionsTd);
    body.appendChild(tr);

    // A separate, initially-hidden row spanning every column -- the
    // same "click to expand a detail summary" pattern the Queue
    // screen's own cards already use, just as a table row here
    // instead of a card, since this table's own columns are already
    // fairly information-dense and a full run-by-run breakdown for
    // every single item at once would be more clutter than most
    // people want to see by default.
    let historyRow = null;
    if (history.length > 0) {
      historyRow = document.createElement("tr");
      historyRow.className = "schedule-history-row hidden";
      const historyCell = document.createElement("td");
      historyCell.colSpan = 8;
      const list = document.createElement("ul");
      list.className = "schedule-history-list";
      history.forEach((run) => {
        const li = document.createElement("li");
        li.className = `schedule-history-entry schedule-history-status-${run.status}`;
        li.textContent = `${run.startedAt} \u2014 ${run.status}`;
        list.appendChild(li);
      });
      historyCell.appendChild(list);
      historyRow.appendChild(historyCell);
      body.appendChild(historyRow);
    }
  });

  updateScheduleTableSelectAll(items);
  updateScheduleCancelButton();
  updateScheduleBulkPauseResumeButtons();
}

const scheduleTableSelected = new Set();
// Latest rendered items, kept around purely so the bulk pause/resume
// buttons (which need to know each SELECTED item's own status, not
// just how many are selected) can be re-evaluated from the checkbox
// change handler too, without threading `items` through every call
// site -- same idea as scheduleTableSelected itself already being a
// module-level set rather than passed around everywhere.
let scheduleTableLatestItems = [];

function updateScheduleTableSelectAll(items) {
  const selectAll = $("schedule-table-select-all");
  const cancellable = items.filter((it) => it.status !== "running");
  selectAll.checked = cancellable.length > 0 &&
    cancellable.every((it) => scheduleTableSelected.has(it.token));
  selectAll.disabled = cancellable.length === 0;
}

function updateScheduleCancelButton() {
  $("schedule-cancel-btn").disabled = scheduleTableSelected.size === 0;
}

function updateScheduleBulkPauseResumeButtons() {
  const selectedItems = scheduleTableLatestItems.filter((it) => scheduleTableSelected.has(it.token));
  // Mirrors pause_scheduled_items/resume_scheduled_items' own rules
  // exactly (see their docstrings): pausable = selected AND not
  // already running/paused; resumable = selected AND actually paused.
  // Enabled the instant AT LEAST ONE selected item qualifies -- same
  // "bulk acts on whichever of the selection actually applies"
  // behavior cancel_scheduled_items already has for a mixed
  // running/non-running selection.
  const anyPausable = selectedItems.some((it) => it.status !== "running" && it.status !== "paused");
  const anyResumable = selectedItems.some((it) => it.status === "paused");
  $("schedule-pause-selected-btn").disabled = !anyPausable;
  $("schedule-resume-selected-btn").disabled = !anyResumable;
}

function renderScheduleState(state) {
  scheduleRawLists.tasks = state.taskList || [];
  scheduleRawLists.queues = state.queueList || [];
  scheduleSelectedPaths = {
    tasks: new Set(state.selectedTaskPaths || []),
    queues: new Set(state.selectedQueuePaths || []),
  };
  renderSchedulePicker("tasks");
  renderSchedulePicker("queues");

  $("schedule-selected-tasks-summary").textContent =
    scheduleSummaryText("tasks", state.selectedTaskNames || []);
  $("schedule-selected-queues-summary").textContent =
    scheduleSummaryText("queues", state.selectedQueueNames || []);

  setFieldError("schedule-error", state.scheduleError || "");
  setFieldError("schedule-repeat-count-error", state.repeatCountError || "");
  // Day-group problems (bad/missing Day-Month-Year) and Time-group
  // problems (bad/missing HH:MM:SS) are now genuinely separate
  // messages from the backend (see webui_app.py's
  // _validate_play_settings) -- each field group only ever shows a
  // message that's actually about that group. The one deliberate
  // exception is the "enter a day and time to start at" message,
  // which the backend itself sets on *both* startTimeError and
  // startDayError since that message is genuinely about both fields
  // at once, not a duplication bug.
  setFieldError("schedule-start-day-error", state.startDayError || "");
  setFieldError("schedule-start-time-error", state.startTimeError || "");
  setFieldError("schedule-stop-day-error", state.stopDayError || "");
  setFieldError("schedule-stop-time-error", state.stopTimeError || "");
  setFieldError("schedule-recurrence-error", state.recurrenceError || "");
  setFieldError("schedule-cancel-error", state.cancelError || "");
  showToast("schedule-toast", state.scheduleToast);
  $("schedule-stop-running-btn").disabled = !state.stopRunningBtnEnabled;

  // Unconditionally re-enabled on every render -- unlike Play/Stop
  // (which have a real "is this currently allowed" concept via
  // playBtnEnabled etc.), Schedule has no equivalent notion of "the
  // Schedule button is disabled right now" -- this exists purely to
  // undo guardedClick's own instant on-click disable once the
  // resulting state push confirms the click was actually processed
  // (see guardedClick's own docstring for why that matters).
  $("schedule-btn").disabled = false;

  renderScheduleTable(state.items || []);
}
window.renderScheduleState = renderScheduleState;

// -- Schedule's own recurrence picker ------------------------------------
//
// Weekly / Monthly / Yearly, each with an optional end condition
// (never / after N runs / on a date) -- see recurrence.py for the real
// next-occurrence math this UI is just collecting inputs for. Kept
// entirely client-side (show/hide, the ambiguous-day confirm dialog)
// so the backend only ever has to validate a fully-formed submission,
// not drive this form's own moment-to-moment interactivity.

function updateScheduleRecurrenceVisibility() {
  const type = $("schedule-recurrence-type").value;
  $("schedule-recurrence-interval-block").classList.toggle("hidden", type !== "interval");
  $("schedule-recurrence-daily-block").classList.toggle("hidden", type !== "daily");
  $("schedule-recurrence-weekly-block").classList.toggle("hidden", type !== "weekly");
  $("schedule-recurrence-monthly-block").classList.toggle("hidden", type !== "monthly");
  $("schedule-recurrence-nth-weekday-block").classList.toggle("hidden", type !== "nth_weekday_of_month");
  $("schedule-recurrence-yearly-block").classList.toggle("hidden", type !== "yearly");
  // The "Ends" sub-section only makes sense once a real recurrence is
  // actually selected -- a one-shot ("Does not repeat") item has no
  // "ends after N runs" concept of its own to configure.
  $("schedule-recurrence-end-block").classList.toggle("hidden", type === "none");
}

function updateScheduleRecurrenceEndVisibility() {
  const endType = document.querySelector('input[name="schedule-recurrence-end-type"]:checked').value;
  $("schedule-recurrence-end-count").disabled = endType !== "count";
  $("schedule-recurrence-end-date-row").classList.toggle("hidden", endType !== "date");
}

function ordinalSuffix(n) {
  const rem100 = n % 100;
  if (rem100 >= 11 && rem100 <= 13) return "th";
  switch (n % 10) {
    case 1: return "st";
    case 2: return "nd";
    case 3: return "rd";
    default: return "th";
  }
}

// Mirrors recurrence.py's own is_day_of_month_ambiguous_for_month --
// February aside (the only month whose real length varies year to
// year), every month's own length is fixed, so this reference table
// (an arbitrary non-leap year's lengths) is valid for every month
// except February regardless of which actual year a given occurrence
// eventually lands in.
const DAYS_IN_MONTH_NON_LEAP = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];

function isYearlyDayAmbiguous(month, day) {
  if (month === 2) return day >= 29;
  return day > DAYS_IN_MONTH_NON_LEAP[month - 1];
}

function selectedWeekdays() {
  return Array.from(document.querySelectorAll(".schedule-recurrence-weekday:checked"))
    .map((cb) => Number(cb.value));
}

function parseMonthlyDaysInput() {
  return $("schedule-recurrence-monthly-days").value
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s !== "")
    .map(Number)
    .filter((n) => Number.isInteger(n));
}

function isNthWeekdayAmbiguous(nth) {
  return Number(nth) === 5;
}

function submitSchedule() {
  const type = $("schedule-recurrence-type").value;
  const monthlyDays = parseMonthlyDaysInput();
  const yearlyMonthSelect = $("schedule-recurrence-yearly-month");
  const yearlyMonth = Number(yearlyMonthSelect.value || 0);
  const yearlyDay = Number($("schedule-recurrence-yearly-day").value || 0);
  const nthOrdinalSelect = $("schedule-recurrence-nth-ordinal");
  const nthWeekdaySelect = $("schedule-recurrence-nth-weekday");
  const nthOrdinal = nthOrdinalSelect.value;
  const nthWeekday = nthWeekdaySelect.value;

  let confirmMessage = "";
  if (type === "monthly" && monthlyDays.some((d) => d >= 29)) {
    // Reported real-life need: monthly recurrence now accepts several
    // days at once (e.g. "1, 15" for a twice-monthly task), so the
    // warning has to name every ambiguous one selected, not just
    // assume there's only ever one day to check.
    const ambiguous = monthlyDays.filter((d) => d >= 29).sort((a, b) => a - b);
    const plural = ambiguous.length > 1;
    const labeled = ambiguous.map((d) => `${d}${ordinalSuffix(d)}`);
    const dayList = plural
      ? labeled.slice(0, -1).join(", ") + ` and ${labeled[labeled.length - 1]}`
      : labeled[0];
    confirmMessage = `Not every month has ${plural ? "" : "a "}${dayList} day${plural ? "s" : ""} -- `
      + `in shorter months, ${plural ? "those" : "that"} run${plural ? "" : "s"} on that `
      + "month's own last day instead. Continue?";
  } else if (type === "yearly" && yearlyDay >= 1 && isYearlyDayAmbiguous(yearlyMonth, yearlyDay)) {
    const monthName = yearlyMonthSelect.selectedOptions[0]
      ? yearlyMonthSelect.selectedOptions[0].textContent : "that month";
    confirmMessage = (yearlyMonth === 2 && yearlyDay >= 29)
      ? "February 29th only exists in leap years -- in every other year, this will "
        + "run on February 28th instead. Continue?"
      : `${monthName} doesn't have ${yearlyDay} days -- this will run on `
        + `${monthName}'s own last day instead. Continue?`;
  } else if (type === "nth_weekday_of_month" && isNthWeekdayAmbiguous(nthOrdinal)) {
    const weekdayName = nthWeekdaySelect.selectedOptions[0]
      ? nthWeekdaySelect.selectedOptions[0].textContent : "that day";
    confirmMessage = `Not every month has a 5th ${weekdayName} -- in months that `
      + `don't, this will run on the 4th ${weekdayName} instead. Continue?`;
  }

  function actuallySubmit() {
    pywebview.api.schedule_selected_items(
      $("schedule-repeat-count").value,
      $("schedule-start-hh").value, $("schedule-start-mm").value, $("schedule-start-ss").value,
      $("schedule-start-ampm").value,
      $("schedule-stop-hh").value, $("schedule-stop-mm").value, $("schedule-stop-ss").value,
      $("schedule-stop-ampm").value,
      $("schedule-start-day").value, $("schedule-start-month").value, $("schedule-start-year").value,
      $("schedule-stop-day").value, $("schedule-stop-month").value, $("schedule-stop-year").value,
      type,
      selectedWeekdays(),
      type === "monthly" ? $("schedule-recurrence-monthly-days").value : $("schedule-recurrence-yearly-day").value,
      document.querySelector('input[name="schedule-recurrence-end-type"]:checked').value,
      $("schedule-recurrence-end-count").value,
      $("schedule-recurrence-end-day").value,
      $("schedule-recurrence-end-month").value,
      $("schedule-recurrence-end-year").value,
      String(yearlyMonth || ""),
      $("schedule-recurrence-interval-days").value,
      $("schedule-recurrence-interval-weeks").value,
      nthWeekday,
      nthOrdinal,
      $("schedule-recurrence-excluded-dates").value,
      $("schedule-recurrence-interval-value").value,
      $("schedule-recurrence-interval-unit").value,
    );
  }

  if (confirmMessage) {
    showConfirmDialog(confirmMessage, { title: "Confirm recurring schedule", confirmLabel: "Schedule anyway" })
      .then((proceed) => {
        if (proceed) {
          actuallySubmit();
        } else {
          // guardedClick already disabled the button on click -- since
          // nothing was actually submitted (and so no state push is
          // coming to re-enable it the normal way), it has to be
          // re-enabled here directly.
          $("schedule-btn").disabled = false;
        }
      });
  } else {
    actuallySubmit();
  }
}

function submitCancelScheduled() {
  const tokens = Array.from(scheduleTableSelected);
  if (tokens.length === 0) return;
  pywebview.api.cancel_scheduled_items(tokens);
}

function submitPauseSelectedScheduled() {
  const tokens = Array.from(scheduleTableSelected);
  if (tokens.length === 0) return;
  pywebview.api.pause_scheduled_items(tokens);
}

function submitResumeSelectedScheduled() {
  const tokens = Array.from(scheduleTableSelected);
  if (tokens.length === 0) return;
  pywebview.api.resume_scheduled_items(tokens);
}

function stopRunningScheduledItem() {
  showConfirmDialog(
    "Stop the scheduled item that's currently running? This stops it the same way Stop on Play/Queue would -- partway through, right where it is.",
    { title: "Stop running item?", confirmLabel: "Stop", danger: true },
  ).then((proceed) => {
    if (proceed) pywebview.api.stop_running_scheduled_item();
  });
}

// -- MANAGE section (bulk-delete recorded tasks / saved queues) ------------
//
// Both pickers here reuse the exact same sort/search infrastructure
// as the single-select pickers above (getPickerSortState/
// getPickerSearchQuery/filterPickerList/sortPickerList,
// data-picker="manage-tasks-picker"/"manage-queues-picker"), just with
// a different item template (a checkbox instead of click-to-select)
// and their own selection state, since more than one task/queue can
// be checked at once here.

const manageRawLists = { tasks: [], queues: [] };
const manageSelected = { tasks: new Set(), queues: new Set() };
let manageLocked = false;

function manageFilteredSortedList(kind) {
  const pickerId = `manage-${kind}-picker`;
  const query = getPickerSearchQuery(pickerId);
  const filtered = filterPickerList(manageRawLists[kind], query);
  return sortPickerList(filtered, getPickerSortState(pickerId));
}

function toggleManageSelection(kind, path, checked) {
  if (checked) manageSelected[kind].add(path);
  else manageSelected[kind].delete(path);
  renderManagePicker(kind);
}

function updateManageControls(kind) {
  const count = manageSelected[kind].size;
  const countEl = $(`manage-${kind}-selected-count`);
  countEl.textContent = count > 0 ? `${count} selected` : "";

  const deleteBtn = $(`manage-${kind}-delete-btn`);
  deleteBtn.disabled = count === 0 || manageLocked;

  // Tasks only -- see index.html's own comment on this button (a
  // Saved Queue has nothing self-contained to export the same way).
  if (kind === "tasks") {
    $("manage-tasks-export-selected-btn").disabled = count === 0 || manageLocked;
  }

  const visible = manageFilteredSortedList(kind);
  const selectAll = $(`manage-${kind}-select-all`);
  selectAll.checked = visible.length > 0 && visible.every((t) => manageSelected[kind].has(t.path));
  selectAll.disabled = visible.length === 0 || manageLocked;
}

function renderManagePicker(kind) {
  const pickerId = `manage-${kind}-picker`;
  updateSortButtonUI(pickerId);

  const rawList = manageRawLists[kind];
  const query = getPickerSearchQuery(pickerId);
  const list = manageFilteredSortedList(kind);

  const picker = $(pickerId);
  const empty = $(`manage-${kind}-picker-empty`);
  const noMatches = $(`manage-${kind}-no-matches`);

  empty.classList.toggle("hidden", rawList.length > 0);
  noMatches.classList.toggle("hidden", !(rawList.length > 0 && query && list.length === 0));
  picker.classList.toggle("hidden", list.length === 0);
  picker.classList.toggle("locked", manageLocked);

  // Drop any selected paths that no longer exist (e.g. deleted
  // elsewhere, or via this same panel a moment ago) so a stale
  // selection can never linger and get sent back to delete_*.
  const validPaths = new Set(rawList.map((t) => t.path));
  Array.from(manageSelected[kind]).forEach((p) => {
    if (!validPaths.has(p)) manageSelected[kind].delete(p);
  });

  picker.innerHTML = "";
  list.forEach((t, i) => {
    const item = document.createElement("div");
    item.className = "task-picker-item";
    item.dataset.path = t.path;
    if (manageSelected[kind].has(t.path)) item.classList.add("checked");

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "task-picker-item-checkbox";
    checkbox.checked = manageSelected[kind].has(t.path);
    checkbox.disabled = manageLocked;
    checkbox.addEventListener("click", (e) => e.stopPropagation());
    checkbox.addEventListener("change", () => toggleManageSelection(kind, t.path, checkbox.checked));

    const number = document.createElement("div");
    number.className = "task-picker-item-number";
    number.textContent = `${i + 1}.`;
    const name = document.createElement("div");
    name.className = "task-picker-item-name";
    name.textContent = t.name;
    const date = document.createElement("div");
    date.className = "task-picker-item-date";
    date.textContent = formatPickerDate(t.createdAt);

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "task-picker-item-rename-btn";
    renameBtn.setAttribute("aria-label", `Rename ${t.name}`);
    renameBtn.title = "Rename";
    renameBtn.innerHTML =
      '<svg viewBox="0 0 24 24"><path d="M12 20h9"></path>' +
      '<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"></path></svg>';
    renameBtn.disabled = manageLocked;
    renameBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (manageLocked) return;
      handleManageRenameClick(kind, t);
    });

    item.appendChild(checkbox);
    item.appendChild(number);
    item.appendChild(name);
    item.appendChild(createPriorityTag(t.priority));
    if (kind === "tasks") {
      const interruptBadge = createInterruptibleBadge(t.allowInterrupt);
      if (interruptBadge) item.appendChild(interruptBadge);
    }
    item.appendChild(date);
    item.appendChild(renameBtn);
    if (kind === "tasks") {
      // Export -- tasks only (see webui_app.py's own export_task
      // docstring for why: a Saved Queue is just a list of task
      // references, nothing self-contained enough to bundle the same
      // way).
      const exportBtn = document.createElement("button");
      exportBtn.type = "button";
      exportBtn.className = "task-picker-item-rename-btn";
      exportBtn.setAttribute("aria-label", `Export ${t.name}`);
      exportBtn.title = "Export as a .zip file";
      exportBtn.innerHTML =
        '<svg viewBox="0 0 24 24"><path d="M12 15V3"></path>' +
        '<path d="M8 7l4-4 4 4"></path>' +
        '<path d="M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"></path></svg>';
      exportBtn.disabled = manageLocked;
      exportBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (manageLocked) return;
        exportTask(t.path);
      });
      item.appendChild(exportBtn);

      // Duplicate -- tasks only, same one-click "copy this whole task
      // under a new auto-generated name" idea as webui_app.py's own
      // duplicate_task docstring describes.
      const duplicateBtn = document.createElement("button");
      duplicateBtn.type = "button";
      duplicateBtn.className = "task-picker-item-rename-btn";
      duplicateBtn.setAttribute("aria-label", `Duplicate ${t.name}`);
      duplicateBtn.title = "Duplicate task";
      duplicateBtn.innerHTML =
        '<svg viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"></rect>' +
        '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>';
      duplicateBtn.disabled = manageLocked;
      duplicateBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (manageLocked) return;
        duplicateBtn.disabled = true;
        pywebview.api.duplicate_task(t.path).finally(() => { duplicateBtn.disabled = manageLocked; });
      });
      item.appendChild(duplicateBtn);
    }
    item.addEventListener("click", () => {
      if (manageLocked) return;
      checkbox.checked = !checkbox.checked;
      toggleManageSelection(kind, t.path, checkbox.checked);
    });
    picker.appendChild(item);
  });

  updateManageControls(kind);
}

function handleManageSelectAllChange(kind) {
  const checked = $(`manage-${kind}-select-all`).checked;
  const visible = manageFilteredSortedList(kind);
  visible.forEach((t) => {
    if (checked) manageSelected[kind].add(t.path);
    else manageSelected[kind].delete(t.path);
  });
  renderManagePicker(kind);
}

function handleManageDeleteClick(kind) {
  const count = manageSelected[kind].size;
  if (count === 0 || manageLocked) return;
  const noun = kind === "tasks" ? "recorded task" : "saved queue";
  const confirmMsg = `Delete ${count} ${noun}${count !== 1 ? "s" : ""}? This can't be undone.`;
  showConfirmDialog(confirmMsg, {
    title: `Delete ${count} ${noun}${count !== 1 ? "s" : ""}?`,
    confirmLabel: "Delete", danger: true,
  }).then((proceed) => {
    if (!proceed) return;
    // Locked the instant the delete is actually confirmed, not just
    // while the dialog itself is open -- the dialog closes right
    // away (see _resolveConfirmDialog), so without this a second
    // click landing in the gap before the delete's own response
    // comes back (and its state push re-disables this normally, see
    // delete_recorded_tasks/delete_saved_queues) could fire a second,
    // overlapping delete for whatever's still checked.
    const btn = $(kind === "tasks" ? "manage-tasks-delete-btn" : "manage-queues-delete-btn");
    btn.disabled = true;
    const paths = Array.from(manageSelected[kind]);
    if (kind === "tasks") {
      pywebview.api.delete_recorded_tasks(paths).then(() => manageSelected.tasks.clear());
    } else {
      pywebview.api.delete_saved_queues(paths).then(() => manageSelected.queues.clear());
    }
  });
}

function handleManageRenameClick(kind, item) {
  const noun = kind === "tasks" ? "recorded task" : "saved queue";
  showPromptDialog(`New name for this ${noun}:`, {
    title: `Rename ${noun}`,
    initialValue: item.name,
    confirmLabel: "Rename",
    validate: (value) => (value ? "" : "Enter a name."),
  }).then((newName) => {
    if (newName === null) return;  // cancelled
    const apiCall = kind === "tasks"
      ? pywebview.api.rename_recorded_task(item.path, newName)
      : pywebview.api.rename_saved_queue(item.path, newName);
    apiCall.then((result) => {
      // A rejected rename (e.g. name already taken) surfaces via the
      // normal manage-{tasks,queues}-error field in the next state
      // push -- see rename_recorded_task/rename_saved_queue -- so
      // nothing extra needs to happen here on failure; the dialog
      // has already closed either way, matching how Delete's own
      // confirm dialog behaves on a failed delete.
      if (result && result.ok) manageSelected[kind].delete(item.path);
    });
  });
}

function renderManageState(state) {
  manageLocked = !!state.locked;
  $("manage-locked-note").classList.toggle("hidden", !manageLocked);

  manageRawLists.tasks = state.taskList || [];
  manageRawLists.queues = state.queueList || [];

  setFieldError("manage-tasks-error", state.tasksError || "");
  showToast("manage-tasks-toast", state.tasksToast);
  setFieldError("manage-queues-error", state.queuesError || "");
  showToast("manage-queues-toast", state.queuesToast);

  renderManagePicker("tasks");
  renderManagePicker("queues");
}
window.renderManageState = renderManageState;

// -- Export/Import a task (see webui_app.py's own export_task/
// import_task docstrings for the full desktop-native-dialog vs.
// remote-browser design) -----------------------------------------------

function handleManageExportSelectedClick() {
  const paths = Array.from(manageSelected.tasks);
  if (paths.length === 0 || manageLocked) return;
  const btn = $("manage-tasks-export-selected-btn");
  btn.disabled = true;
  pywebview.api.export_tasks(paths).then((result) => {
    updateManageControls("tasks");
    if (!result || !result.ok || !result.remoteDownload) return;
    // Same base64 -> Blob -> download-link flow as the single-task
    // exportTask above -- see that function's own comment for why a
    // real byte array is needed here, not a text Blob.
    const binaryString = atob(result.contentBase64);
    const bytes = new Uint8Array(binaryString.length);
    for (let i = 0; i < binaryString.length; i++) {
      bytes[i] = binaryString.charCodeAt(i);
    }
    const blob = new Blob([bytes], { type: "application/zip" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = result.filename || "memory_asst_tasks.zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  });
}

function exportTask(taskPath) {
  pywebview.api.export_task(taskPath).then((result) => {
    // Only set for a remote/browser session (see webui_app.py's
    // export_task) -- the desktop window already got its native save
    // dialog and never sees this field at all; same split as
    // exportLog's own identical remoteDownload handling.
    if (!result || !result.ok || !result.remoteDownload) return;
    // Base64 -> raw bytes -> Blob -- unlike exportLog's own plain-
    // text content, a task export is a real .zip (binary), so this
    // needs an actual byte array, not a text Blob.
    const binaryString = atob(result.contentBase64);
    const bytes = new Uint8Array(binaryString.length);
    for (let i = 0; i < binaryString.length; i++) {
      bytes[i] = binaryString.charCodeAt(i);
    }
    const blob = new Blob([bytes], { type: "application/zip" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = result.filename || "memory_asst_task.zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  });
}

// Desktop: no native dialog needs a file handed to it client-side --
// import_task() with no args opens its OWN native OPEN dialog and
// reads the file straight off this machine's disk. Remote/browser:
// there's nothing to open a native dialog ON here (the file lives on
// whatever device is actually connected, not the server) -- clicking
// "Import Task" instead triggers a plain, hidden file input, and the
// selected file's own content is read client-side and sent up as
// base64 (see the file input's own change listener below).
function importTask() {
  if (isRemoteSession()) {
    $("import-task-file-input").click();
    return;
  }
  runImportTask(null, false);
}

function runImportTask(contentBase64, overwriteConfirmed) {
  pywebview.api.import_task(contentBase64, !!overwriteConfirmed).then((result) => {
    if (!result) return;
    if (!result.ok && result.nameCollision) {
      // Two different shapes from the SAME field, depending on
      // whether this was a single-task or a multi-task import (see
      // webui_app.py's own import_task/_import_multiple_tasks
      // docstrings) -- taskNames (plural, a list) for the bulk case,
      // taskName (singular) for the original one. Built into one
      // shared message either way, rather than two separate dialog
      // code paths that would drift apart over time.
      const names = result.taskNames || (result.taskName ? [result.taskName] : []);
      const namesStr = names.map((n) => `'${n}'`).join(", ");
      const noun = names.length === 1 ? "A task" : `${names.length} tasks`;
      const verbPhrase = names.length === 1 ? "it" : "them";
      // On desktop, contentBase64 arrives here as null (import_task
      // read the file itself via its own native OPEN dialog -- see
      // importTask above). webui_app.py hands that same file's bytes
      // back as result.contentBase64 specifically so THIS retry can
      // reuse them -- without it, retrying with the original (null)
      // contentBase64 would make import_task open its native dialog
      // ALL OVER AGAIN, forcing the user to re-pick the exact same
      // .zip a second time before the overwrite actually happens.
      const retryContentBase64 = result.contentBase64 || contentBase64;
      showConfirmDialog(
        `${noun} named ${namesStr} already exist${names.length === 1 ? "s" : ""}. `
        + `Continuing will overwrite ${verbPhrase} -- previous content will be `
        + "permanently replaced. Continue?",
        { title: "Overwrite existing task" + (names.length === 1 ? "?" : "s?"),
          confirmLabel: "Overwrite", danger: true },
      ).then((proceed) => {
        if (proceed) runImportTask(retryContentBase64, true);
      });
      return;
    }
    if (result.ok && result.importedCount !== undefined) {
      // Bulk import's own success path has no single resolutionWarning
      // to show (see _import_multiple_tasks' own docstring for why) --
      // nothing further to do here beyond the toast webui_app.py's own
      // state push already set.
      return;
    }
    if (result.ok && result.resolutionWarning) {
      // Informational, not a yes/no question -- reuses
      // showConfirmDialog purely as a dismissible alert (both buttons
      // say the same thing) rather than building a whole separate
      // single-button dialog just for this one case.
      showConfirmDialog(result.resolutionWarning, {
        title: "Different screen size",
        confirmLabel: "Got it",
        cancelLabel: "Got it",
        danger: false,
      });
    }
  });
}

// -- SCREEN RECORDING section -----------------------------------------------
//
// Same list/search/sort infrastructure as every other picker, but a
// hybrid of the two existing interaction styles: clicking a row loads
// it into the preview video player below (like Play/Describe/Edit
// Task's single-select renderPicker), while its own checkbox
// independently marks it for bulk delete (like Manage's multi-select
// renderManagePicker) -- plus a per-row rename button, also borrowed
// from Manage. Doesn't reuse renderPicker/renderManagePicker directly
// since neither's item template combines all three; the search/sort
// state and filtering helpers above are reused as-is.

function formatFileSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

let screenRecordingRawList = [];
const screenRecordingSelected = new Set();  // paths checked for delete
let screenRecordingLoadedPath = "";         // path currently in the preview player

function screenRecordingFilteredSortedList() {
  const pickerId = "screen-recording-picker";
  const query = getPickerSearchQuery(pickerId);
  const filtered = filterPickerList(screenRecordingRawList, query);
  return sortPickerList(filtered, getPickerSortState(pickerId));
}

function updateScreenRecordingControls() {
  const count = screenRecordingSelected.size;
  $("screen-recording-delete-btn").disabled = count === 0;
  $("screen-recording-export-btn").disabled = count === 0;

  const visible = screenRecordingFilteredSortedList();
  const selectAll = $("screen-recording-select-all");
  selectAll.checked = visible.length > 0 && visible.every((t) => screenRecordingSelected.has(t.path));
  selectAll.disabled = visible.length === 0;
}

function handleScreenRecordingSelectAllChange() {
  const checked = $("screen-recording-select-all").checked;
  const visible = screenRecordingFilteredSortedList();
  visible.forEach((t) => {
    if (checked) screenRecordingSelected.add(t.path);
    else screenRecordingSelected.delete(t.path);
  });
  renderScreenRecordingPicker();
}

function renderScreenRecordingPicker() {
  const pickerId = "screen-recording-picker";
  updateSortButtonUI(pickerId);

  const rawList = screenRecordingRawList;
  const query = getPickerSearchQuery(pickerId);
  const list = screenRecordingFilteredSortedList();

  const picker = $(pickerId);
  const empty = $("screen-recording-picker-empty");
  const noMatches = $("screen-recording-no-matches");

  empty.classList.toggle("hidden", rawList.length > 0);
  noMatches.classList.toggle("hidden", !(rawList.length > 0 && query && list.length === 0));
  picker.classList.toggle("hidden", list.length === 0);

  // Drop any selected/loaded path that no longer exists (deleted
  // elsewhere, or via this same panel a moment ago) -- same
  // "never send a stale path back to the backend" reasoning
  // renderManagePicker's own equivalent cleanup uses.
  const validPaths = new Set(rawList.map((t) => t.path));
  Array.from(screenRecordingSelected).forEach((p) => {
    if (!validPaths.has(p)) screenRecordingSelected.delete(p);
  });

  picker.innerHTML = "";
  list.forEach((t, i) => {
    const item = document.createElement("div");
    item.className = "task-picker-item";
    item.dataset.path = t.path;
    if (screenRecordingSelected.has(t.path)) item.classList.add("checked");
    if (t.path === screenRecordingLoadedPath) item.classList.add("selected");

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "task-picker-item-checkbox";
    checkbox.checked = screenRecordingSelected.has(t.path);
    checkbox.setAttribute("aria-label", `Select ${t.name} for deletion`);
    checkbox.addEventListener("click", (e) => e.stopPropagation());
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) screenRecordingSelected.add(t.path);
      else screenRecordingSelected.delete(t.path);
      item.classList.toggle("checked", checkbox.checked);
      updateScreenRecordingControls();
    });

    const number = document.createElement("div");
    number.className = "task-picker-item-number";
    number.textContent = `${i + 1}.`;
    const name = document.createElement("div");
    name.className = "task-picker-item-name";
    name.textContent = t.name;
    const date = document.createElement("div");
    date.className = "task-picker-item-date";
    date.textContent = formatPickerDate(t.createdAt);

    const exportBtn = document.createElement("button");
    exportBtn.type = "button";
    exportBtn.className = "task-picker-item-rename-btn";
    exportBtn.setAttribute("aria-label", `Export ${t.name}`);
    exportBtn.title = "Export";
    exportBtn.innerHTML =
      '<svg viewBox="0 0 24 24"><path d="M12 3v12"></path>'
      + '<path d="M7 8l5-5 5 5"></path><path d="M4 21h16"></path></svg>';
    exportBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      exportScreenRecordings([t.path]);
    });

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "task-picker-item-rename-btn";
    renameBtn.setAttribute("aria-label", `Rename ${t.name}`);
    renameBtn.title = "Rename";
    renameBtn.innerHTML =
      '<svg viewBox="0 0 24 24"><path d="M12 20h9"></path>' +
      '<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"></path></svg>';
    renameBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      handleScreenRecordingRenameClick(t);
    });

    item.appendChild(checkbox);
    item.appendChild(number);
    item.appendChild(name);
    item.appendChild(date);
    // Item 5's own "display all the details based on what options were
    // selected when it was recorded" -- a compact one-line summary
    // under the name/date row rather than more columns, since not
    // every field is always known (an older recording made before the
    // metadata sidecar existed has none of these).
    if (t.audioMode || t.framerate || t.fixedDurationSeconds != null || t.sizeBytes != null) {
      const details = document.createElement("div");
      details.className = "task-picker-item-details";
      const parts = [];
      if (t.framerate) parts.push(`${t.framerate} fps`);
      if (t.audioMode) {
        parts.push({ none: "no audio", internal: "internal audio", microphone: "microphone",
          both: "internal + mic audio" }[t.audioMode] || t.audioMode);
      }
      parts.push(t.fixedDurationSeconds != null
        ? `${t.fixedDurationSeconds}s fixed duration` : "stopped by actions");
      if (t.sizeBytes != null) parts.push(formatFileSize(t.sizeBytes));
      details.textContent = parts.join(" · ");
      item.appendChild(details);
    }
    item.appendChild(exportBtn);
    item.appendChild(renameBtn);
    // Clicking the row body itself (not the checkbox or rename
    // button, both of which stopPropagation above) loads it into the
    // preview player -- the same click-to-load behavior every other
    // section's picker has, layered underneath this one's own
    // delete-selection checkbox rather than replaced by it.
    item.addEventListener("click", () => {
      pywebview.api.select_screen_recording_by_path(t.path);
    });
    picker.appendChild(item);
  });

  updateScreenRecordingControls();
}

function handleScreenRecordingRenameClick(item) {
  showPromptDialog("New name for this recording:", {
    title: "Rename recording",
    initialValue: item.name,
    confirmLabel: "Rename",
    validate: (value) => (value ? "" : "Enter a name."),
  }).then((newName) => {
    if (newName === null) return;  // cancelled
    // A rejected rename (e.g. name already taken) surfaces via the
    // normal screen-recording-action-error field in the next state
    // push -- see rename_screen_recording -- nothing extra needed
    // here on failure.
    pywebview.api.rename_screen_recording(item.path, newName);
  });
}

function handleScreenRecordingDeleteClick() {
  const count = screenRecordingSelected.size;
  if (count === 0) return;
  const confirmMsg = `Delete ${count} recording${count !== 1 ? "s" : ""}? This can't be undone.`;
  showConfirmDialog(confirmMsg, {
    title: `Delete ${count} recording${count !== 1 ? "s" : ""}?`,
    confirmLabel: "Delete", danger: true,
  }).then((proceed) => {
    if (!proceed) return;
    // Same "lock it the instant it's actually confirmed" reasoning as
    // handleManageDeleteClick -- see that function's own comment.
    $("screen-recording-delete-btn").disabled = true;
    const paths = Array.from(screenRecordingSelected);
    pywebview.api.delete_screen_recordings(paths).then(() => screenRecordingSelected.clear());
  });
}

// Export (single or bulk) -- same base64/Blob remote-download handling
// as exportTask/handleManageExportSelectedClick above, just against
// export_screen_recording(s) instead. paths.length === 1 uses the
// single-recording endpoint purely for its own filename convention
// (this-recording's-name.zip vs. the fixed "screen_recordings.zip");
// both endpoints otherwise behave identically for more than one path.
function exportScreenRecordings(paths) {
  if (!paths || paths.length === 0) return;
  const call = paths.length === 1
    ? pywebview.api.export_screen_recording(paths[0])
    : pywebview.api.export_screen_recordings(paths);
  call.then((result) => {
    if (!result || !result.ok || !result.remoteDownload) return;
    const binaryString = atob(result.contentBase64);
    const bytes = new Uint8Array(binaryString.length);
    for (let i = 0; i < binaryString.length; i++) {
      bytes[i] = binaryString.charCodeAt(i);
    }
    const blob = new Blob([bytes], { type: "application/zip" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = result.filename || "screen_recordings.zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  });
}

function handleScreenRecordingExportSelectedClick() {
  const paths = Array.from(screenRecordingSelected);
  if (paths.length === 0) return;
  exportScreenRecordings(paths);
}

function handleScreenRecordingChooseDirClick() {
  pywebview.api.choose_screen_recording_save_dir();
}

function handleScreenRecordingResetDirClick() {
  pywebview.api.reset_screen_recording_save_dir();
}

function renderScreenRecordingState(state) {
  screenRecordingRawList = state.recordingList || [];
  screenRecordingLoadedPath = state.loaded ? state.loadedPath : "";

  setFieldError("screen-recording-select-error", state.selectError || "");
  setFieldError("screen-recording-action-error", state.actionError || "");
  showToast("screen-recording-select-toast", state.selectToast);
  showToast("screen-recording-action-toast", state.actionToast);
  showToast("screen-recording-unload-toast", state.unloadToast, 2500, "info");

  $("screen-recording-save-dir-text").textContent =
    state.saveDir + (state.isDefaultSaveDir ? " (default)" : "");
  $("screen-recording-reset-dir-btn").disabled = !!state.isDefaultSaveDir;

  renderScreenRecordingPicker();

  if (state.loaded) {
    $("screen-recording-player-label").textContent = `Preview: ${state.loadedName}`;
  }
  renderDebugVideo("screen-recording", state.videoUrl);
}
window.renderScreenRecordingState = renderScreenRecordingState;

// -- Custom confirm dialog (replaces the browser's native confirm()) -------
//
// Promise-based so call sites can `await`/`.then()` it exactly like the
// native confirm() they're replacing, just without blocking the page.
// Styled via the same --section-accent variables every other
// section-scoped element reads (see style.css's .confirm-dialog rules),
// so it automatically matches whichever section is currently active --
// no per-call color argument needed.

let _confirmDialogResolve = null;

function showConfirmDialog(message, options = {}) {
  const {
    title = "Please confirm",
    confirmLabel = "Confirm",
    cancelLabel = "Cancel",
    danger = true,
  } = options;

  $("confirm-dialog-title").textContent = title;
  $("confirm-dialog-message").textContent = message;
  const confirmBtn = $("confirm-dialog-confirm");
  const cancelBtn = $("confirm-dialog-cancel");
  confirmBtn.textContent = confirmLabel;
  cancelBtn.textContent = cancelLabel;
  confirmBtn.className = danger ? "btn btn-danger" : "btn btn-primary";

  $("confirm-overlay").classList.add("showing");
  // If a previous dialog is somehow still pending (shouldn't happen --
  // only one confirm flow runs at a time -- but safer than silently
  // dropping it), resolve it false rather than leaking the promise.
  if (_confirmDialogResolve) {
    const stale = _confirmDialogResolve;
    _confirmDialogResolve = null;
    stale(false);
  }
  return new Promise((resolve) => { _confirmDialogResolve = resolve; });
}

function _resolveConfirmDialog(result) {
  $("confirm-overlay").classList.remove("showing");
  if (_confirmDialogResolve) {
    const resolve = _confirmDialogResolve;
    _confirmDialogResolve = null;
    resolve(result);
  }
}

function setupConfirmDialog() {
  $("confirm-dialog-confirm").addEventListener("click", () => _resolveConfirmDialog(true));
  $("confirm-dialog-cancel").addEventListener("click", () => _resolveConfirmDialog(false));
  // Click on the dimmed backdrop (not the dialog card itself) cancels,
  // same as native confirm()'s own "click away" isn't a thing but
  // Escape is -- this is the mouse equivalent.
  $("confirm-overlay").addEventListener("click", (e) => {
    if (e.target === $("confirm-overlay")) _resolveConfirmDialog(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("confirm-overlay").classList.contains("showing")) {
      _resolveConfirmDialog(false);
    }
  });
}

// -- Custom prompt dialog (replaces the browser's native prompt()) ---------
//
// Same promise-based, section-accent-matching approach as
// showConfirmDialog above, just with a text field. Used for Rename in
// Manage. validate (optional) lets the caller reject a value client-
// side (e.g. "can't be blank") and re-show the same dialog with an
// error instead of resolving -- the dialog only actually closes once
// the entered value passes, or the person cancels.

let _promptDialogResolve = null;
let _promptDialogValidate = null;

function showPromptDialog(message, options = {}) {
  const {
    title = "Rename",
    initialValue = "",
    confirmLabel = "Rename",
    cancelLabel = "Cancel",
    validate = null,   // (value) => errorMessage string, or "" / null / undefined if valid
  } = options;

  $("prompt-dialog-title").textContent = title;
  $("prompt-dialog-message").textContent = message;
  setFieldError("prompt-dialog-error", "");
  const input = $("prompt-dialog-input");
  input.value = initialValue;
  $("prompt-dialog-confirm").textContent = confirmLabel;
  $("prompt-dialog-cancel").textContent = cancelLabel;
  _promptDialogValidate = validate;

  $("prompt-overlay").classList.add("showing");
  input.focus();
  input.select();

  if (_promptDialogResolve) {
    const stale = _promptDialogResolve;
    _promptDialogResolve = null;
    stale(null);
  }
  return new Promise((resolve) => { _promptDialogResolve = resolve; });
}

function _submitPromptDialog() {
  const value = $("prompt-dialog-input").value.trim();
  if (_promptDialogValidate) {
    const error = _promptDialogValidate(value);
    if (error) {
      setFieldError("prompt-dialog-error", error);
      return;
    }
  }
  $("prompt-overlay").classList.remove("showing");
  if (_promptDialogResolve) {
    const resolve = _promptDialogResolve;
    _promptDialogResolve = null;
    resolve(value);
  }
}

function _cancelPromptDialog() {
  $("prompt-overlay").classList.remove("showing");
  if (_promptDialogResolve) {
    const resolve = _promptDialogResolve;
    _promptDialogResolve = null;
    resolve(null);
  }
}

function setupPromptDialog() {
  $("prompt-dialog-confirm").addEventListener("click", _submitPromptDialog);
  $("prompt-dialog-cancel").addEventListener("click", _cancelPromptDialog);
  $("prompt-dialog-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") _submitPromptDialog();
  });
  $("prompt-overlay").addEventListener("click", (e) => {
    if (e.target === $("prompt-overlay")) _cancelPromptDialog();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("prompt-overlay").classList.contains("showing")) {
      _cancelPromptDialog();
    }
  });
}

// -- boot ----------------------------------------------------------------

// -- Authentication --------------------------------------------------------
//
// Shown instead of the sidebar+content entirely until a successful
// login -- see index.html's #auth-screen. renderAuthState is the
// single source of truth for which of the three states (setup / login
// / authenticated) is currently showing, driven both by the initial
// get_auth_state() call below and by every push Python sends after a
// login/setup/logout call (see webui_app.Api._push_auth_state).

let _mainAppLoaded = false;

// -- Live password/username requirement checklists --------------------------
//
// Shared by Auth Setup (first-run registration, below) and the Account
// section's own Change Password box (see handleChangePassword's
// neighborhood) -- never wired up for Login or Change Username, which
// don't create a new credential (see webui_app.Api.check_password_requirements
// and auth.password_requirement_checks for the actual rules; this file
// deliberately holds no copy of them, only rendering whatever Python
// returns, so the two can never silently drift apart).

// A separate named debounce timer per (password field, checklist) pair
// -- not one shared global timer -- so Auth Setup's password field and
// the Change Password box's new-password field (never visible at the
// same time in practice, but kept independent anyway) can't possibly
// race each other's pending call.
const _pwReqDebounceTimers = {};

function renderRequirementChecklist(containerId, results) {
  // results: {reqKey: boolean, ...} -- or null/undefined to reset every
  // item in this checklist back to its pending/unmet default state
  // (used when a field is cleared, e.g. right after a successful
  // password change, or when the Auth screen/section is freshly shown).
  const container = $(containerId);
  if (!container) return;
  container.querySelectorAll("li[data-req]").forEach((li) => {
    const key = li.dataset.req;
    const met = results ? !!results[key] : false;
    li.classList.toggle("req-met", met);
    li.classList.toggle("req-unmet", !met);
  });
}

// -- Live requirement checklists' own visibility ---------------------------
//
// Per explicit request: a checklist should only be visible while its
// field is actively being interacted with (focused) or already holds
// a value -- not sitting there, permanently visible, in front of
// someone who hasn't even clicked into the field yet. Hidden by
// default (see the "hidden" class already on every one of these <ul>
// elements in index.html); shown the moment the field gains focus (so
// it's there right as someone starts typing) or already has a value
// (autofill, or a value set programmatically rather than typed), and
// kept visible through a blur as long as the field still holds
// something -- so tabbing away mid-entry doesn't hide feedback about
// what's still wrong. Hidden again on blur only once the field is
// genuinely empty. Recomputed fresh from current focus+value state on
// every relevant event, rather than toggled imperatively per event,
// so it can never drift into a stale/wrong state.
function wireRequirementChecklistVisibility(inputId, checklistContainerId) {
  const input = $(inputId);
  const container = $(checklistContainerId);
  if (!input || !container) return;
  const sync = () => {
    const hasFocus = document.activeElement === input;
    const hasValue = input.value.length > 0;
    container.classList.toggle("hidden", !hasFocus && !hasValue);
  };
  input.addEventListener("focus", sync);
  input.addEventListener("input", sync);
  input.addEventListener("blur", sync);
  sync();  // correct from the very start -- e.g. a value already present via autofill
}

function checkPasswordRequirementsLive(passwordInputId, usernameInputId, checklistContainerId) {
  const password = $(passwordInputId).value;
  const username = usernameInputId ? $(usernameInputId).value : "";
  if (_pwReqDebounceTimers[checklistContainerId]) {
    clearTimeout(_pwReqDebounceTimers[checklistContainerId]);
  }
  _pwReqDebounceTimers[checklistContainerId] = setTimeout(() => {
    pywebview.api.check_password_requirements(password, username)
      .then((results) => renderRequirementChecklist(checklistContainerId, results))
      .catch(() => {});  // best-effort live UX hint -- never blocks or breaks the actual submit flow
  }, 200);  // short enough to feel live, long enough not to hammer the API on every keystroke
}

function checkPasswordsMatchLive(passwordInputId, confirmInputId, checklistContainerId) {
  const password = $(passwordInputId).value;
  const confirm = $(confirmInputId).value;
  const met = confirm.length > 0 && password === confirm;
  renderRequirementChecklist(checklistContainerId, { match: met });
}

let _usernameReqDebounceTimer = null;
function checkUsernameRequirementsLive(usernameInputId, checklistContainerId) {
  const username = $(usernameInputId).value;
  if (_usernameReqDebounceTimer) clearTimeout(_usernameReqDebounceTimer);
  _usernameReqDebounceTimer = setTimeout(() => {
    pywebview.api.check_username_requirements(username)
      .then((results) => renderRequirementChecklist(checklistContainerId, results))
      .catch(() => {});  // best-effort live UX hint -- never blocks or breaks the actual submit flow
  }, 200);  // same short debounce as checkPasswordRequirementsLive, above
}

function renderAuthState(state) {
  const authenticated = !!state.authenticated;
  $("auth-screen").classList.toggle("hidden", authenticated);
  $("app-layout-root").classList.toggle("hidden", !authenticated);

  if (authenticated) {
    if (!_mainAppLoaded) {
      _mainAppLoaded = true;
      loadMainAppState();
    }
    return;
  }

  const showSetup = !!state.needsSetup;
  $("auth-setup-form").classList.toggle("hidden", !showSetup);
  $("auth-login-form").classList.toggle("hidden", showSetup);

  const errorText = state.error || "";
  setFieldError("auth-setup-error", showSetup ? errorText : "");
  setFieldError("auth-login-error", !showSetup ? errorText : "");

  if (!showSetup) {
    const submitBtn = $("auth-login-submit");
    if (state.lockedSeconds > 0) {
      submitBtn.disabled = true;
      submitBtn.textContent = `TRY AGAIN IN ${state.lockedSeconds}S`;
    } else {
      submitBtn.disabled = false;
      submitBtn.textContent = "LOG IN";
    }
  }
}
window.renderAuthState = renderAuthState;

function submitAuthSetup() {
  const username = $("auth-setup-username").value;
  const password = $("auth-setup-password").value;
  const confirm = $("auth-setup-confirm").value;
  pywebview.api.setup_credentials(username, password, confirm).then((result) => {
    // The desktop window gets its update via Python's own push (see
    // webui_app.py's setup_credentials/_finish_login) -- that push
    // already correctly rendered the real state (including any error)
    // by the time this promise resolves, so re-rendering again here
    // from this response would just as easily clobber it with a
    // blank/stale value the desktop path never bothers to fill in
    // (see login()'s and setup_credentials()'s own local-vs-remote
    // branches). Only a remote browser, which never receives that
    // push at all (see pywebview_shim.js's own docstring on why),
    // needs this response handled explicitly.
    if (!isRemoteSession()) return;
    if (result && result.ok) {
      pywebview.api.get_auth_state().then(renderAuthState);
    } else if (result) {
      renderAuthState({ authenticated: false, needsSetup: true, error: result.error || "" });
    }
  });
}

function submitAuthLogin() {
  const username = $("auth-login-username").value;
  const password = $("auth-login-password").value;
  const btn = $("auth-login-submit");
  if (btn.disabled) return;  // locked out -- see renderAuthState
  pywebview.api.login(username, password).then((result) => {
    // Same reasoning as submitAuthSetup above.
    if (!isRemoteSession()) return;
    if (result && result.ok) {
      pywebview.api.get_auth_state().then(renderAuthState);
    } else if (result) {
      renderAuthState({
        authenticated: false,
        needsSetup: false,
        error: result.error || "",
        lockedSeconds: result.lockedSeconds || 0,
      });
    }
  });
}

// -- Password field show/hide toggle ----------------------------------------
// One delegated handler covers every .password-toggle-btn on the page
// (auth setup/login, change-password) -- see style.css's
// .password-field-wrap for why this exists instead of relying on any
// browser's native reveal icon.
document.addEventListener("click", (e) => {
  const btn = e.target.closest(".password-toggle-btn");
  if (!btn) return;
  const input = $(btn.dataset.target);
  const showing = input.type === "text";
  input.type = showing ? "password" : "text";
  btn.classList.toggle("showing", !showing);
  btn.setAttribute("aria-label", showing ? "Show password" : "Hide password");
});

function setupAuthScreens() {
  $("auth-setup-submit").addEventListener("click", submitAuthSetup);
  $("auth-login-submit").addEventListener("click", submitAuthLogin);
  // Enter submits from any field in either form, not just the last one.
  ["auth-setup-username", "auth-setup-password", "auth-setup-confirm"].forEach((id) => {
    $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") submitAuthSetup(); });
  });
  ["auth-login-username", "auth-login-password"].forEach((id) => {
    $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") submitAuthLogin(); });
  });

  // -- Live requirement checklists (Auth Setup only -- never Login,
  // which creates no new credential). See the "Live requirement
  // checklists" section above renderAuthState for the shared helpers.
  $("auth-setup-username").addEventListener("input", () => {
    checkUsernameRequirementsLive("auth-setup-username", "auth-setup-username-requirements");
    // The password's own "different from your username" check depends
    // on whatever's currently in the username field too -- re-run it
    // here so changing the username after already typing a password
    // flips that checkmark without requiring the password to be
    // retyped.
    checkPasswordRequirementsLive(
      "auth-setup-password", "auth-setup-username", "auth-setup-password-requirements");
  });
  $("auth-setup-password").addEventListener("input", () => {
    checkPasswordRequirementsLive(
      "auth-setup-password", "auth-setup-username", "auth-setup-password-requirements");
    checkPasswordsMatchLive(
      "auth-setup-password", "auth-setup-confirm", "auth-setup-confirm-requirements");
  });
  $("auth-setup-confirm").addEventListener("input", () => {
    checkPasswordsMatchLive(
      "auth-setup-password", "auth-setup-confirm", "auth-setup-confirm-requirements");
  });

  wireRequirementChecklistVisibility("auth-setup-username", "auth-setup-username-requirements");
  wireRequirementChecklistVisibility("auth-setup-password", "auth-setup-password-requirements");
  wireRequirementChecklistVisibility("auth-setup-confirm", "auth-setup-confirm-requirements");
}

// -- Reset every typed field to a fresh-session default -------------------
//
// Reported design decision (discussed and confirmed): typed field
// values (a task name, a repeat count, a half-filled schedule time,
// search box text, ...) reset on logout and on a fresh app launch --
// but LOADED work (Play/Edit Task's own loaded task, an in-progress
// Queue build) is deliberately left untouched. The distinction
// matters: a stale repeat-count sitting in a field costs nothing to
// clear and risks a real mistake if left behind (scheduling something
// at a forgotten leftover time); a loaded, possibly-unsaved task is
// real work, and silently discarding it on logout would be data loss
// with no warning, not privacy hygiene. This function only ever
// touches the former category.
//
// Deliberately NOT called on every ordinary section switch -- doing
// so would punish completely normal usage (checking a name in Manage
// while filling out a Schedule form) by wiping out whatever was just
// typed, every single time. Logout and a fresh launch are both
// unambiguous "a new session is starting" boundaries; switching tabs
// within one sitting is not.
function resetAllTypedFieldsForFreshSession() {
  // -- Record --
  $("name-of-task").value = "";
  $("delay-before").value = "10";
  $("delay-after").value = "0";
  $("record-priority").value = "low";
  $("record-allow-interrupt").checked = false;

  // -- Play --
  $("repeat-count").value = "1";

  // -- Queue -- the in-progress queue build itself (self._task_queue)
  // is loaded work, left alone; only the not-yet-submitted Save form
  // resets.
  $("save-queue-name").value = "";
  $("save-queue-priority").value = "low";
  $("reorder-pos-1").value = "";
  $("reorder-pos-2").value = "";

  // -- Schedule -- repeat count, every start/stop day/time field, and
  // the whole recurrence picker back to "Does not repeat". The
  // task/queue picker's own CHECKED selections are server-side state
  // (schedule_selected_task_paths/schedule_selected_queue_paths) and
  // reset themselves via the normal state push this function's own
  // caller already triggers (loadMainAppState) -- nothing extra
  // needed here for those.
  $("schedule-repeat-count").value = "1";
  ["schedule-start-day", "schedule-start-month", "schedule-start-year",
   "schedule-stop-day", "schedule-stop-month", "schedule-stop-year"].forEach((id) => {
    $(id).value = "";
  });
  $("schedule-start-day-name").value = "";
  $("schedule-stop-day-name").value = "";
  ["schedule-start-hh", "schedule-start-mm", "schedule-start-ss",
   "schedule-stop-hh", "schedule-stop-mm", "schedule-stop-ss"].forEach((id) => {
    $(id).value = "";
  });
  $("schedule-start-ampm").value = "AM";
  $("schedule-stop-ampm").value = "AM";
  $("schedule-recurrence-type").value = "none";
  $("schedule-recurrence-interval-value").value = "1";
  $("schedule-recurrence-interval-unit").value = "minutes";
  $("schedule-recurrence-interval-days").value = "1";
  $("schedule-recurrence-interval-weeks").value = "1";
  document.querySelectorAll(".schedule-recurrence-weekday").forEach((cb) => { cb.checked = false; });
  $("schedule-recurrence-monthly-days").value = "";
  $("schedule-recurrence-yearly-month").value = "1";
  $("schedule-recurrence-yearly-day").value = "";
  $("schedule-recurrence-nth-ordinal").value = "1";
  $("schedule-recurrence-nth-weekday").value = "0";
  $("schedule-recurrence-end-never").checked = true;
  $("schedule-recurrence-end-count").value = "";
  $("schedule-recurrence-end-day").value = "";
  $("schedule-recurrence-end-month").value = "";
  $("schedule-recurrence-end-year").value = "";
  $("schedule-recurrence-excluded-dates").value = "";
  updateScheduleRecurrenceVisibility();
  updateScheduleRecurrenceEndVisibility();

  // -- Logs --
  $("log-filter-section").value = "all";
  $("log-filter-status").value = "all";

  // -- Account --
  $("change-password-current").value = "";
  $("change-password-new").value = "";
  $("change-password-confirm").value = "";

  // -- Every picker search box across every section (Play/Describe/
  // Queue/Schedule/Edit Task's shared single-select pickers, and
  // Manage/Screen Recording's own -- all share the same
  // .picker-search-input class and the same underlying
  // pickerSearchState object, so one sweep covers everything).
  Object.keys(pickerSearchState).forEach((key) => delete pickerSearchState[key]);
  document.querySelectorAll(".picker-search-input").forEach((el) => { el.value = ""; });
  document.querySelectorAll(".picker-search-clear").forEach((el) => { el.classList.add("hidden"); });
}

function handleLogout() {
  showConfirmDialog(
    "Log out? You'll need to enter your password again to get back in.",
    { title: "Log out?", confirmLabel: "Log out", danger: false },
  ).then((proceed) => {
    if (!proceed) return;
    setFieldError("logout-error", "");
    pywebview.api.logout().then((result) => {
      if (!result || !result.ok) {
        // Refused (e.g. a recording/task is still in progress -- see
        // Api.logout).
        setFieldError("logout-error", (result && result.error) || "Could not log out.");
        return;
      }
      // A fresh app-level lockdown, not just hiding the current page --
      // clears every field's leftover value from the session that just
      // ended, and resets the "main app already loaded" flag so
      // logging back in re-populates everything from scratch rather
      // than trusting whatever was last rendered before logout.
      _mainAppLoaded = false;
      resetAllTypedFieldsForFreshSession();
      $("auth-login-username").value = "";
      $("auth-login-password").value = "";
      // The desktop window gets its own update via Python's own push
      // (see webui_app.py's logout) -- only a remote browser (which
      // never receives that push at all) needs this handled
      // explicitly, using the session cookie logout() just caused the
      // server to invalidate.
      if (isRemoteSession()) pywebview.api.get_auth_state().then(renderAuthState);
    });
  });
}

// change-password-btn, change-username-btn, auto-login-save-btn,
// reset-account-btn and uninstall-app-btn (below) are all guardedClick
// buttons (see setupNav's guardedClick calls) in a section that's
// deliberately NOT part of renderAllSectionStates's own sweep (see
// get_initial_state's own "Account and Expose API have no entry here"
// comment) -- Account's own data only ever comes back from its own
// on-demand loadAccountState fetch, never from a pushed state snapshot.
// guardedClick still disables each of these the instant they're
// clicked, on the assumption that *some* render pass reachable from
// that click will reset it back -- true for every other guardedClick
// button in this file, but never true here, since nothing about this
// section is ever part of that sweep. Confirmed as a real bug, the same
// class as Edit Task's Save button and Logs' Clear Log button: without
// each handler resetting its own button explicitly, on every path
// (success, a rejected password, a cancelled confirm dialog, ...), it
// stayed disabled forever after the very first click -- not just on a
// particular outcome, but unconditionally, since no other code path in
// this entire section ever touches these buttons' .disabled at all.
function handleChangePassword() {
  const btn = $("change-password-btn");
  const current = $("change-password-current").value;
  const next = $("change-password-new").value;
  const confirm = $("change-password-confirm").value;
  setFieldError("change-password-error", "");
  pywebview.api.change_password(current, next, confirm).then((result) => {
    btn.disabled = false;
    if (result && result.ok) {
      $("change-password-current").value = "";
      $("change-password-new").value = "";
      $("change-password-confirm").value = "";
      renderRequirementChecklist("change-password-new-requirements", null);
      renderRequirementChecklist("change-password-confirm-requirements", null);
      // Fields were just cleared programmatically (no input/blur event
      // fires for that), so wireRequirementChecklistVisibility's own
      // focus/value-driven sync never runs on its own here -- hide both
      // checklists explicitly rather than leaving them visible (and
      // now-blank) over an empty field.
      $("change-password-new-requirements").classList.add("hidden");
      $("change-password-confirm-requirements").classList.add("hidden");
      showToast("change-password-toast", "Password changed successfully.");
    } else {
      setFieldError("change-password-error", (result && result.error) || "Could not change password.");
    }
  });
}

function handleChangeUsername() {
  const btn = $("change-username-btn");
  const newUsername = $("change-username-new").value;
  const password = $("change-username-password").value;
  setFieldError("change-username-error", "");
  pywebview.api.change_username(newUsername, password).then((result) => {
    btn.disabled = false;
    if (result && result.ok) {
      $("change-username-new").value = "";
      $("change-username-password").value = "";
      $("account-current-username").value = result.username;
      renderRequirementChecklist("change-username-new-requirements", null);
      // Same reasoning as handleChangePassword's own reset above -- the
      // field was cleared programmatically, so nothing else hides this.
      $("change-username-new-requirements").classList.add("hidden");
      showToast("change-username-toast", "Username changed successfully.");
    } else {
      setFieldError("change-username-error", (result && result.error) || "Could not change username.");
    }
  });
}

async function handleResetAccount() {
  const btn = $("reset-account-btn");
  const password = $("reset-account-password").value;
  setFieldError("reset-account-error", "");
  if (!password) {
    setFieldError("reset-account-error", "Enter your current password to confirm.");
    btn.disabled = false;
    return;
  }
  const confirmed = await showConfirmDialog(
    "This permanently deletes every recorded task, saved queue, scheduled item, " +
    "setting, and your login credentials on this computer. This cannot be undone.",
    { title: "Reset everything?", confirmLabel: "RESET EVERYTHING", cancelLabel: "Cancel", danger: true }
  );
  if (!confirmed) {
    btn.disabled = false;
    return;
  }

  await runResetProgress(password);
}

// Drives the reset-progress overlay through its full sequence: shown
// the instant this starts (before even awaiting the backend call, so
// there's no gap where the rest of the UI is still interactable),
// through to a success/failure state, and -- only on success -- a
// full page reload via finish_reset_and_reload once the success
// message has been visible for a moment. See index.html's own comment
// on this overlay for why it's a plain full-viewport lock rather than
// anything scoped to the Account section specifically: it has to cover
// everything regardless of which section happened to be showing when
// reset began.
async function runResetProgress(password) {
  const overlay = $("reset-progress-overlay");
  const dialog = $("reset-progress-dialog");
  const stage = $("reset-progress-stage");
  const detail = $("reset-progress-detail");

  dialog.classList.remove("success");
  stage.textContent = "Resetting your account...";
  detail.textContent = "Deleting all recorded tasks, settings, and credentials. " +
    "This will only take a moment.";
  overlay.classList.add("showing");

  let result;
  try {
    result = await pywebview.api.reset_account(password);
  } catch (e) {
    result = { ok: false, error: String(e) };
  }

  if (!result || !result.ok) {
    overlay.classList.remove("showing");
    setFieldError("reset-account-error", (result && result.error) || "Could not reset.");
    $("reset-account-btn").disabled = false;
    return;
  }

  $("reset-account-password").value = "";
  dialog.classList.add("success");
  stage.textContent = "Reset complete";
  detail.textContent = "Redirecting you to set up your account again...";

  await new Promise((resolve) => setTimeout(resolve, 1800));
  try {
    const result = await pywebview.api.finish_reset_and_reload();
    if (!result || !result.ok) {
      throw new Error((result && result.error) || "finish_reset_and_reload failed");
    }
    // The actual reload happens HERE, purely client-side -- see
    // finish_reset_and_reload's own Python docstring for exactly why
    // this moved out of Python entirely (a real freeze bug, twice):
    // window.location.reload() is a plain, standard browser API with
    // no cross-thread Python/webview-control interaction at all, so
    // there's no version of that race condition left to hit. The
    // Python call above is now just a confirmation gate -- it doesn't
    // touch the window itself, this line does.
    window.location.reload();
  } catch (e) {
    // If the confirmation call itself somehow fails, leave the overlay
    // up with a clear message rather than silently dropping back into
    // a half-reset app with the lock removed -- see this function's
    // own docstring on why "just hide the overlay" isn't the safe
    // fallback here the way it is for an ordinary failed action.
    stage.textContent = "Reset complete";
    detail.textContent = "Please close and reopen the app to finish setting up your account.";
  }
}

async function handleUninstallApp() {
  const btn = $("uninstall-app-btn");
  const password = $("uninstall-app-password").value;
  setFieldError("uninstall-app-error", "");
  if (!password) {
    setFieldError("uninstall-app-error", "Enter your current password to confirm.");
    btn.disabled = false;
    return;
  }
  const confirmed = await showConfirmDialog(
    "This removes memory_asst entirely from this computer -- all app data, the " +
    "startup registration, and the installed program itself. The app will close " +
    "automatically and finish removing itself in the background. This cannot be undone.",
    { title: "Uninstall memory_asst?", confirmLabel: "UNINSTALL", cancelLabel: "Cancel", danger: true }
  );
  if (!confirmed) {
    btn.disabled = false;
    return;
  }

  pywebview.api.uninstall_app(password).then((result) => {
    if (result && result.ok) {
      setFieldError("uninstall-app-error", "");
      // Deliberately left disabled from here on (with its own "closing"
      // label) -- unlike every other branch above, this one means the
      // uninstall genuinely started and the app is about to close on
      // its own, so there's nothing left for a re-enabled button to do.
      btn.disabled = true;
      btn.textContent = "UNINSTALLING -- CLOSING...";
    } else {
      btn.disabled = false;
      setFieldError("uninstall-app-error", (result && result.error) || "Could not start uninstall.");
    }
  });
}

// -- Settings section (background/autostart + notifications) --------------

function loadSettingsSectionState() {
  pywebview.api.get_background_settings_state().then((state) => {
    $("settings-background-enabled").checked = !!state.enabled;
  });
  pywebview.api.get_notification_settings().then((settings) => {
    $("settings-notif-desktop-enabled").checked = !!settings.desktopEnabled;
    $("settings-notif-webhook-url").value = settings.webhookUrl || "";
    $("settings-notif-lead-time").value = settings.leadTimeSeconds;
    const events = settings.eventsEnabled || {};
    ["about_to_start", "started", "about_to_end", "completed", "failed"].forEach((key) => {
      $(`settings-notif-event-${key}`).checked = !!events[key];
    });
  });
  // Moved here from Account -- see webui_app.py's get_notifications_
  // master_enabled/set_notifications_master_enabled, unchanged; only
  // where this section's own JS calls them moved, so they now live
  // next to the granular settings they gate instead of a separate box
  // in a different section entirely.
  pywebview.api.get_notifications_master_enabled().then((enabled) => {
    $("settings-notif-master-enabled").checked = !!enabled;
  });
}

function handleSaveBackgroundSettings() {
  const btn = $("settings-background-save-btn");
  btn.disabled = true;
  setFieldError("settings-background-error", "");
  pywebview.api.save_background_settings($("settings-background-enabled").checked).then((result) => {
    btn.disabled = false;
    if (!result || result.ok === false) {
      setFieldError("settings-background-error", (result && result.error) || "Could not save.");
      return;
    }
    if (result.autostartWarning) {
      setFieldError("settings-background-error", result.autostartWarning);
    }
    showToast("settings-background-toast", "Saved.");
  });
}

function handleSaveNotificationSettings() {
  const btn = $("settings-notif-save-btn");
  btn.disabled = true;
  setFieldError("settings-notif-error", "");
  const eventsEnabled = {};
  ["about_to_start", "started", "about_to_end", "completed", "failed"].forEach((key) => {
    eventsEnabled[key] = $(`settings-notif-event-${key}`).checked;
  });
  const leadTime = parseInt($("settings-notif-lead-time").value, 10);
  // Two separate backend calls (the master switch has always been its
  // own dedicated Api method -- see get/set_notifications_master_
  // enabled -- unchanged by this move), fired together under this
  // one Save button now that both live in the same box.
  Promise.all([
    pywebview.api.save_notification_settings(
      $("settings-notif-desktop-enabled").checked,
      $("settings-notif-webhook-url").value.trim(),
      eventsEnabled,
      isNaN(leadTime) ? 30 : leadTime,
    ),
    pywebview.api.set_notifications_master_enabled($("settings-notif-master-enabled").checked),
  ]).then(([result, masterResult]) => {
    btn.disabled = false;
    if (!result || result.ok === false) {
      setFieldError("settings-notif-error", (result && result.error) || "Could not save.");
      return;
    }
    if (!masterResult || masterResult.ok === false) {
      setFieldError("settings-notif-error", (masterResult && masterResult.error) || "Could not save.");
      return;
    }
    showToast("settings-notif-toast", "Saved.");
  });
}

function loadAccountState() {
  pywebview.api.get_current_username().then((state) => {
    $("account-current-username").value = state.username || "";
  });
  pywebview.api.get_auto_login_state().then((state) => {
    $("auto-login-toggle").checked = !!state.enabled;
  });
}

async function handleSaveAutoLogin() {
  const btn = $("auto-login-save-btn");
  const enabled = $("auto-login-toggle").checked;
  const password = $("auto-login-password").value;
  setFieldError("auto-login-error", "");
  if (!password) {
    setFieldError("auto-login-error", "Enter your current password to confirm.");
    btn.disabled = false;
    return;
  }
  if (enabled) {
    const confirmed = await showConfirmDialog(
      "Anyone who can open this app on this computer will get full access " +
      "without a password. You're responsible for the physical security of " +
      "this PC if you turn this on.",
      { title: "Skip login on this computer?", confirmLabel: "ENABLE", cancelLabel: "Cancel", danger: true }
    );
    if (!confirmed) {
      btn.disabled = false;
      return;
    }
  }
  pywebview.api.set_auto_login(enabled, password).then((result) => {
    btn.disabled = false;
    if (result && result.ok) {
      $("auto-login-password").value = "";
      showToast("auto-login-toast", enabled ? "Auto-login enabled." : "Auto-login disabled.");
    } else {
      setFieldError("auto-login-error", (result && result.error) || "Could not save.");
    }
  });
}

// -- Expose API --------------------------------------------------------------
//
// SECTION_LABELS gives each sidebar section a human-readable title for
// the visibility list -- kept here (not read off the DOM) since the
// list is built before any of those sections' own sidebar buttons are
// necessarily relevant context, and a plain lookup table is simpler
// than reaching into nav-item text content.
const EXPOSE_API_SECTION_LABELS = {
  record: "Record", play: "Play", describe: "Describe", queue: "Queue",
  edit: "Edit Task", manage: "Manage", "screen-recording": "Screen Recording",
  schedule: "Schedule", logs: "Logs", account: "Account",
  "expose-api": "Expose API", "customize-hotkeys": "Customize Hotkeys",
  "task-hotkeys": "Task Hotkeys", settings: "Settings",
};

// Forced private, un-toggleable, regardless of what save_expose_api_settings
// is sent -- kept in sync with expose_api.py's _ALWAYS_HIDDEN_SECTIONS by
// hand (one entry, low churn) rather than round-tripping this through the
// backend just to render a lock icon. Record used to be locked here too;
// it's a normal, toggleable (default-private) section now instead -- see
// expose_api.py's own module docstring. Customize Hotkeys joined
// _ALWAYS_HIDDEN_SECTIONS server-side (a hotkey only ever binds a key on
// THIS computer's own physical keyboard, no legitimate "remote" version
// exists) -- listed here too so its checkbox renders locked/disabled with
// the same "always private" note Expose API's own row gets, instead of
// looking like an ordinary, actually-togglable checkbox that quietly does
// nothing. Task Hotkeys belongs here for the exact same reason as
// Customize Hotkeys -- both are in expose_api.py's own
// _ALWAYS_HIDDEN_SECTIONS (a task/queue hotkey is just as much a
// this-computer's-own-physical-keyboard-only thing as a built-in
// action's hotkey is) -- this row was simply missed when Task Hotkeys
// was added, which left its checkbox rendering as an ordinary,
// clickable, checked-by-default toggle (and its label falling back to
// the raw "task-hotkeys" section key, absent from
// EXPOSE_API_SECTION_LABELS above too) instead of the locked/"always
// private" treatment its backend-side handling already, correctly,
// enforces regardless of what this checkbox says.
const EXPOSE_API_LOCKED_SECTIONS = new Set(["expose-api", "customize-hotkeys", "task-hotkeys"]);

// -- CUSTOMIZE HOTKEYS section ------------------------------------------
//
// Rows are always fully rebuilt from a fresh fetch (see switchToSection's
// "customize-hotkeys" branch, and saveHotkeys/resetHotkeys/cancelHotkeyEdits
// below, which all re-fetch afterward) rather than reused across an
// arbitrary state push the way most other sections are -- this section
// is deliberately NOT part of renderAllSectionStates's own sweep for
// exactly that reason: an in-progress, not-yet-saved edit in one of
// these text fields would otherwise get silently overwritten by some
// entirely unrelated action elsewhere in the app pushing a fresh
// state snapshot mid-typing. Only ever refreshing on an explicit fetch
// (opening this section, or right after Save/Cancel/Reset actually
// changed something) means every rebuild is a moment it's genuinely
// correct to replace whatever's currently showing.

function renderHotkeyCustomizeState(state) {
  if (!state || !state.actions) return;

  const validKeys = (state.validNamedKeys || []).map((k) => `<code>${k}</code>`).join(", ");
  $("hotkey-valid-keys-info").innerHTML =
    `Valid modifiers: <code>${(state.validModifiers || []).join("</code>, <code>")}</code>. ` +
    `Valid final keys: any single letter (A-Z), or one of: ${validKeys}.`;

  const container = $("hotkey-customize-rows");
  container.innerHTML = "";
  state.actions.forEach((action) => {
    const row = document.createElement("div");
    row.className = "field-block hotkey-row";
    row.dataset.action = action.key;

    const label = document.createElement("label");
    label.setAttribute("for", `hotkey-input-${action.key}`);
    label.textContent = action.label + " ";
    const hint = document.createElement("span");
    hint.className = "hint-inline";
    hint.textContent = action.isDefault ? `(default)` : `(custom -- default: ${action.default})`;
    label.appendChild(hint);

    const input = document.createElement("input");
    input.type = "text";
    input.id = `hotkey-input-${action.key}`;
    input.autocomplete = "off";
    input.value = action.current;
    input.placeholder = action.default;

    const err = document.createElement("div");
    err.className = "field-error";
    err.id = `hotkey-error-${action.key}`;

    row.appendChild(label);
    row.appendChild(input);
    row.appendChild(err);
    container.appendChild(row);
  });

  setFieldError("hotkey-customize-error", state.error || "");
  showToast("hotkey-customize-toast", state.toast);
}

function collectHotkeyEntries() {
  const entries = {};
  document.querySelectorAll("#hotkey-customize-rows .hotkey-row").forEach((row) => {
    entries[row.dataset.action] = $(`hotkey-input-${row.dataset.action}`).value;
  });
  return entries;
}

function saveHotkeys() {
  // Clear stale per-row errors from any previous failed attempt before
  // showing fresh ones -- otherwise a row whose problem was already
  // fixed would keep showing its old, now-wrong error text until the
  // *next* row's error happened to overwrite it.
  document.querySelectorAll("#hotkey-customize-rows .field-error").forEach((el) => {
    el.textContent = "";
  });
  setFieldError("hotkey-customize-error", "");

  const btn = $("hotkey-save-btn");
  btn.disabled = true;
  pywebview.api.save_custom_hotkeys(collectHotkeyEntries()).then((result) => {
    btn.disabled = false;
    if (result && result.ok) {
      // Only re-fetch (which rebuilds every row from scratch) on
      // success -- the rows need their new "current"/"(default)"
      // labels updated. A *failed* save changed nothing backend-side,
      // so re-fetching here would just immediately erase the field
      // errors set below for no reason, before anyone could even read
      // them.
      pywebview.api.get_hotkey_customize_state().then(renderHotkeyCustomizeState);
      return;
    }
    setFieldError("hotkey-customize-error", (result && result.error) || "Could not save hotkeys.");
    if (result && result.fieldErrors) {
      Object.entries(result.fieldErrors).forEach(([key, msg]) => {
        const el = document.getElementById(`hotkey-error-${key}`);
        if (el) setFieldError(el, msg);
      });
    }
  });
}

function cancelHotkeyEdits() {
  // Discards whatever's currently typed by simply re-fetching and
  // rebuilding every row from the last actually-saved state -- there's
  // no separate "undo" state to track client-side, since nothing
  // typed here ever reaches the backend until Save is clicked.
  pywebview.api.get_hotkey_customize_state().then(renderHotkeyCustomizeState);
}

function resetHotkeys() {
  showConfirmDialog(
    "Reset every hotkey below to its default? Any custom combinations you've set will be lost.",
    { title: "Reset all hotkeys?", confirmLabel: "Reset", danger: true },
  ).then((proceed) => {
    if (!proceed) return;
    pywebview.api.reset_custom_hotkeys().then(() => {
      pywebview.api.get_hotkey_customize_state().then(renderHotkeyCustomizeState);
    });
  });
}

// -- TASK HOTKEYS (per-task/queue global hotkey triggers) -------------------
//
// A separate screen from Customize Hotkeys above, sharing only the
// same typed-combo syntax/help text and the same underlying listener
// (see webui_app.py's own Task Hotkeys section for the full backend
// picture). taskHotkeysSelected mirrors manageSelected's own shape
// (one Set per kind) -- reused here for exactly the one action this
// feature's own spec calls for multi-select on: bulk Reset, not
// picking which single item loads into the form below (an ordinary
// click, not a checkbox, does that -- see loadTaskHotkeyItem).

let taskHotkeysRaw = { tasks: [], queues: [] };
let taskHotkeysAssignments = {};
const taskHotkeysSelected = { tasks: new Set(), queues: new Set() };
let taskHotkeysGuardActive = false;
let taskHotkeysLoaded = null;  // {kind, identifier, name} -- whatever's in the form below, or null

function renderTaskHotkeysState(state) {
  if (!state || !state.validModifiers) return;  // pre-auth guard, same shape as renderHotkeyCustomizeState

  const validKeys = (state.validNamedKeys || []).map((k) => `<code>${k}</code>`).join(", ");
  $("task-hotkey-valid-keys-info").innerHTML =
    `Valid modifiers: <code>${(state.validModifiers || []).join("</code>, <code>")}</code>. ` +
    `Valid final keys: any single letter (A-Z), or one of: ${validKeys}.`;

  taskHotkeysRaw = { tasks: state.taskList || [], queues: state.queueList || [] };
  taskHotkeysAssignments = state.assignments || {};
  taskHotkeysGuardActive = !!state.guardActive;

  // The unified "already in use" table -- plain text cells only, no
  // inputs of any kind, so there's genuinely nothing here a person
  // (or a tampered/hand-crafted client) could edit and send back;
  // see this feature's own spec for why that's a hard requirement,
  // not just a style choice.
  const body = $("task-hotkeys-inuse-body");
  body.innerHTML = "";
  (state.inUseTable || []).forEach((row) => {
    const tr = document.createElement("tr");
    const forTd = document.createElement("td");
    forTd.textContent = `${row.label} (${row.source})`;
    const comboTd = document.createElement("td");
    comboTd.textContent = row.combo;
    tr.appendChild(forTd);
    tr.appendChild(comboTd);
    body.appendChild(tr);
  });

  renderTaskHotkeysPicker("tasks");
  renderTaskHotkeysPicker("queues");
  updateTaskHotkeysBulkControls();

  setFieldError("task-hotkeys-bulk-error", state.error || "");
  showToast("task-hotkeys-bulk-toast", state.toast);

  // If something's currently loaded in the assignment form below,
  // refresh its own displayed label only (in case it was renamed
  // elsewhere) -- but deliberately leave the hotkey INPUT's current
  // text untouched. This render can be triggered by a live push from
  // a completely unrelated action (e.g. a Customize Hotkeys save --
  // see webui_app.py's own _push_task_hotkeys_state call sites) while
  // someone is mid-edit right here; silently overwriting whatever
  // they've already typed just because something else changed
  // elsewhere would be a genuinely jarring surprise, the same
  // "never clobber an in-progress edit from an unrelated push"
  // concern this app already avoids everywhere else state is pushed
  // from background threads.
  if (taskHotkeysLoaded) {
    const cache = taskHotkeysLoaded.kind === "task" ? taskHotkeysRaw.tasks : taskHotkeysRaw.queues;
    const match = cache.find((t) => t.path === taskHotkeysLoaded.identifier);
    if (match) {
      taskHotkeysLoaded.name = match.name;
      $("task-hotkey-form-label").textContent =
        `Hotkey for "${match.name}" (${taskHotkeysLoaded.kind})`;
    }
  }
}

function taskHotkeysCurrentCombo(kind, identifier) {
  const entry = taskHotkeysAssignments[identifier];
  return (entry && entry.kind === kind) ? entry.combo : "";
}

function renderTaskHotkeysPicker(kind) {
  const list = taskHotkeysRaw[kind];
  const singularKind = kind === "tasks" ? "task" : "queue";
  const picker = $(`task-hotkeys-${kind}-picker`);
  const empty = $(`task-hotkeys-${kind}-picker-empty`);
  empty.classList.toggle("hidden", list.length > 0);
  picker.classList.toggle("hidden", list.length === 0);

  // Drop any selected paths that no longer exist -- same "never let a
  // stale selection linger and get sent back" reasoning as Manage's
  // own renderManagePicker.
  const validPaths = new Set(list.map((t) => t.path));
  Array.from(taskHotkeysSelected[kind]).forEach((p) => {
    if (!validPaths.has(p)) taskHotkeysSelected[kind].delete(p);
  });

  picker.innerHTML = "";
  list.forEach((t, i) => {
    const item = document.createElement("div");
    item.className = "task-picker-item";
    item.dataset.path = t.path;
    if (taskHotkeysSelected[kind].has(t.path)) item.classList.add("checked");
    // "Selected" (see the .selected/.checked comment in style.css) is
    // the row currently loaded into the single-item assignment form
    // below -- independent of, and can coexist with, .checked's own
    // bulk-reset tick above. singularKind matches taskHotkeysLoaded's
    // own {kind} shape ("task"/"queue"), not this function's own
    // "tasks"/"queues" plural.
    if (
      taskHotkeysLoaded &&
      taskHotkeysLoaded.kind === singularKind &&
      taskHotkeysLoaded.identifier === t.path
    ) {
      item.classList.add("selected");
    }

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.className = "task-picker-item-checkbox";
    checkbox.checked = taskHotkeysSelected[kind].has(t.path);
    checkbox.disabled = taskHotkeysGuardActive;
    checkbox.addEventListener("click", (e) => e.stopPropagation());
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) taskHotkeysSelected[kind].add(t.path);
      else taskHotkeysSelected[kind].delete(t.path);
      // Same immediate row-tint toggle Screen Recording's own
      // identical checkbox handler already does (see
      // renderScreenRecordingPicker) -- without this, ticking one
      // checkbox left the row visually plain (only the native
      // checkbox itself showed a tick) until some unrelated action
      // happened to re-render this picker from scratch (clicking a
      // different row to load it, Select all, ...).
      item.classList.toggle("checked", checkbox.checked);
      updateTaskHotkeysBulkControls();
    });

    const number = document.createElement("div");
    number.className = "task-picker-item-number";
    number.textContent = `${i + 1}.`;
    const name = document.createElement("div");
    name.className = "task-picker-item-name";
    name.textContent = t.name;
    const combo = document.createElement("div");
    combo.className = "task-picker-item-date";
    combo.textContent = taskHotkeysCurrentCombo(singularKind, t.path) || "No hotkey assigned";

    item.appendChild(checkbox);
    item.appendChild(number);
    item.appendChild(name);
    item.appendChild(combo);
    item.addEventListener("click", () => loadTaskHotkeyItem(singularKind, t.path, t.name));
    picker.appendChild(item);
  });

  const selectAll = $(`task-hotkeys-${kind}-select-all`);
  selectAll.checked = list.length > 0 && list.every((t) => taskHotkeysSelected[kind].has(t.path));
  selectAll.disabled = list.length === 0 || taskHotkeysGuardActive;
}

function handleTaskHotkeysSelectAllChange(kind) {
  const checked = $(`task-hotkeys-${kind}-select-all`).checked;
  taskHotkeysRaw[kind].forEach((t) => {
    if (checked) taskHotkeysSelected[kind].add(t.path);
    else taskHotkeysSelected[kind].delete(t.path);
  });
  renderTaskHotkeysPicker(kind);
  updateTaskHotkeysBulkControls();
}

function updateTaskHotkeysBulkControls() {
  const totalCount = taskHotkeysSelected.tasks.size + taskHotkeysSelected.queues.size;
  $("task-hotkeys-bulk-reset-btn").disabled = totalCount === 0 || taskHotkeysGuardActive;
}

function loadTaskHotkeyItem(kind, identifier, name) {
  taskHotkeysLoaded = { kind, identifier, name };
  $("task-hotkey-form").classList.remove("hidden");
  $("task-hotkey-form-empty").classList.add("hidden");
  $("task-hotkey-form-label").textContent = `Hotkey for "${name}" (${kind})`;
  $("task-hotkey-combo-input").value = taskHotkeysCurrentCombo(kind, identifier);
  setFieldError("task-hotkey-field-error", "");
  hideToast("task-hotkey-toast");
  // Move the .selected highlight (see style.css) onto this row and off
  // whichever row had it before -- both pickers, since kind can switch
  // between a task and a queue from one click to the next.
  renderTaskHotkeysPicker("tasks");
  renderTaskHotkeysPicker("queues");
}

function cancelTaskHotkeyEdit() {
  // Purely a client-side revert, same as Customize Hotkeys' own
  // cancelHotkeyEdits -- nothing typed into this field ever reaches
  // the backend until Save is actually clicked, so reverting it back
  // to whatever's really saved needs no network call at all.
  if (!taskHotkeysLoaded) return;
  $("task-hotkey-combo-input").value =
    taskHotkeysCurrentCombo(taskHotkeysLoaded.kind, taskHotkeysLoaded.identifier);
  setFieldError("task-hotkey-field-error", "");
  hideToast("task-hotkey-toast");
}

function saveTaskHotkey() {
  if (!taskHotkeysLoaded || taskHotkeysGuardActive) return;
  setFieldError("task-hotkey-field-error", "");
  hideToast("task-hotkey-toast");
  const btn = $("task-hotkey-save-btn");
  btn.disabled = true;
  const combo = $("task-hotkey-combo-input").value;
  pywebview.api.save_task_hotkey(taskHotkeysLoaded.kind, taskHotkeysLoaded.identifier, combo)
    .then((result) => {
      btn.disabled = false;
      if (result && result.ok) {
        // Re-fetch (rebuilds the picker's own per-row hotkey text and
        // the in-use table) only on success -- a failed save changed
        // nothing backend-side, so re-fetching here would just erase
        // the field error set below before anyone could read it, the
        // same reasoning saveHotkeys' own success-only refetch above
        // already follows.
        pywebview.api.get_task_hotkeys_state().then((state) => {
          renderTaskHotkeysState(state);
          // renderTaskHotkeysState just wrote the backend's own
          // general toast/error (state.toast/state.error) into the
          // BULK area below the picker -- meant for the bulk-reset
          // flow and for an unrelated live push (e.g. a Customize
          // Hotkeys change) landing while this screen is open, not for
          // this single-item save's own outcome. Cleared right back
          // out here so this one action's success message shows
          // exactly once, in the one place this feature's own spec
          // actually calls for it: inside the form, between the field
          // and the Save/Cancel/Reset row.
          setFieldError("task-hotkeys-bulk-error", "");
          hideToast("task-hotkeys-bulk-toast");
          showToast("task-hotkey-toast", combo ? "Hotkey saved." : "Hotkey cleared.");
        });
        return;
      }
      setFieldError("task-hotkey-field-error", (result && result.error) || "Could not save this hotkey.");
    });
}

function resetTaskHotkey() {
  if (!taskHotkeysLoaded || taskHotkeysGuardActive) return;
  showConfirmDialog(
    `Remove the hotkey assigned to "${taskHotkeysLoaded.name}"?`,
    { title: "Remove hotkey?", confirmLabel: "Remove", danger: true },
  ).then((proceed) => {
    if (!proceed) return;
    const identifier = taskHotkeysLoaded.identifier;
    const kind = taskHotkeysLoaded.kind;
    pywebview.api.reset_task_hotkeys([{ kind, identifier }]).then((result) => {
      if (result && result.ok) {
        pywebview.api.get_task_hotkeys_state().then((state) => {
          renderTaskHotkeysState(state);
          // Same "clear the bulk area's own leaked copy" reasoning as
          // saveTaskHotkey's own identical fix above.
          setFieldError("task-hotkeys-bulk-error", "");
          hideToast("task-hotkeys-bulk-toast");
          $("task-hotkey-combo-input").value = "";
          showToast("task-hotkey-toast", "Hotkey removed.");
        });
      } else {
        setFieldError("task-hotkey-field-error", (result && result.error) || "Could not remove this hotkey.");
      }
    });
  });
}

function bulkResetTaskHotkeys() {
  const items = [
    ...Array.from(taskHotkeysSelected.tasks).map((identifier) => ({ kind: "task", identifier })),
    ...Array.from(taskHotkeysSelected.queues).map((identifier) => ({ kind: "queue", identifier })),
  ];
  if (items.length === 0 || taskHotkeysGuardActive) return;
  const count = items.length;
  showConfirmDialog(
    `Remove the hotkey assignment for ${count} task${count !== 1 ? "s" : ""}/queue${count !== 1 ? "s" : ""}? ` +
    "This can't be undone.",
    { title: "Remove hotkeys?", confirmLabel: "Remove", danger: true },
  ).then((proceed) => {
    if (!proceed) return;
    const btn = $("task-hotkeys-bulk-reset-btn");
    btn.disabled = true;
    pywebview.api.reset_task_hotkeys(items).then((result) => {
      taskHotkeysSelected.tasks.clear();
      taskHotkeysSelected.queues.clear();
      if (result && result.ok) {
        pywebview.api.get_task_hotkeys_state().then(renderTaskHotkeysState);
      } else {
        setFieldError("task-hotkeys-bulk-error", (result && result.error) || "Could not remove hotkeys.");
        btn.disabled = taskHotkeysGuardActive;
        renderTaskHotkeysPicker("tasks");
        renderTaskHotkeysPicker("queues");
      }
    });
  });
}

function renderExposeApiState(state) {
  if (!state || Object.keys(state).length === 0) return;  // pre-auth guard, same shape as other renderX functions

  $("expose-api-enabled").checked = !!state.enabled;
  $("expose-api-port-block").classList.toggle("hidden", !state.enabled);
  $("expose-api-port").value = state.port === 8765 ? "" : state.port;
  $("expose-api-port").placeholder = "8765";

  // expose-api-save-btn/expose-api-reset-btn are both guardedClick
  // buttons (see setupNav) in a section this app deliberately never
  // includes in renderAllSectionStates's own sweep (see
  // get_initial_state's own "Account and Expose API have no entry
  // here" comment) -- this function, called after every
  // save_expose_api_settings/reset_expose_api_settings response (both
  // desktop-pushed and remote-refreshed, see save_expose_api_settings's
  // own _push_expose_api_state calls), is the only render pass that
  // ever runs for this section at all, so it's the only place that can
  // reset these -- confirmed as a real bug, the same class as Edit
  // Task's Save button and Logs' Clear Log button: without this line
  // neither button was ever reset by anything, and stayed disabled
  // forever after the very first click regardless of outcome.
  $("expose-api-save-btn").disabled = false;
  $("expose-api-reset-btn").disabled = false;

  setFieldError("expose-api-error", state.error || "");
  showToast("expose-api-toast", state.toast);

  const list = $("expose-visibility-list");
  list.innerHTML = "";
  (state.sections || []).forEach((section) => {
    const locked = EXPOSE_API_LOCKED_SECTIONS.has(section);
    const row = document.createElement("div");
    row.className = "expose-visibility-row" + (locked ? " locked" : "");

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.id = `expose-visibility-${section}`;
    checkbox.checked = !!(state.visibility || {})[section];
    checkbox.disabled = locked;

    const title = document.createElement("label");
    title.className = "expose-visibility-row-title";
    title.setAttribute("for", checkbox.id);
    title.textContent = EXPOSE_API_SECTION_LABELS[section] || section;

    row.appendChild(checkbox);
    row.appendChild(title);
    if (locked) {
      const note = document.createElement("span");
      note.className = "expose-visibility-row-note";
      note.textContent = "always private";
      row.appendChild(note);
    }
    list.appendChild(row);
  });

  const linkBlock = $("expose-api-link-block");
  if (state.running && state.link) {
    linkBlock.classList.remove("hidden");
    $("expose-api-link").value = state.link;
  } else {
    linkBlock.classList.add("hidden");
    $("expose-api-link").value = "";
  }

  renderPublicAccessState(state);
}
window.renderExposeApiState = renderExposeApiState;

// -- Public Access (Cloudflare Tunnel -- see tunnel.py) ----------------------

let _tunnelDownloadPollTimer = null;
let _publicAccessPollTimer = null;

function renderPublicAccessState(state) {
  const pa = state.publicAccess;
  if (!pa) return;

  $("public-access-network-api-off-note").classList.toggle("hidden", !!state.running);
  showToast("public-access-download-toast", pa.downloadToast);

  // -- cloudflared install / download --
  const installBlock = $("public-access-install-block");
  if (pa.cloudflaredInstalled) {
    installBlock.classList.add("hidden");
    stopTunnelDownloadPolling();
  } else {
    installBlock.classList.remove("hidden");
    $("public-access-install-unsupported").classList.toggle("hidden", !!pa.supported);
    $("public-access-install-unsupported").textContent =
      "Automatic download isn't available on this platform -- install "
      + "cloudflared yourself (see https://github.com/cloudflare/cloudflared/releases) "
      + "and make sure it's on PATH.";
    $("public-access-download-wrap").classList.toggle("hidden", !pa.supported);

    if (pa.supported) {
      const btn = $("public-access-download-btn");
      const progressWrap = $("public-access-download-progress-wrap");
      setFieldError("public-access-download-error", pa.downloadError || "");

      if (pa.downloadActive) {
        btn.disabled = true;
        btn.textContent = "DOWNLOADING...";
        progressWrap.classList.remove("hidden");
        const pct = pa.downloadPercent || 0;
        $("public-access-download-progress-bar").style.width = `${pct}%`;
        $("public-access-download-progress-label").textContent =
          pa.downloadStage === "extracting" ? "Extracting..." : `Downloading... ${pct}%`;
        startTunnelDownloadPolling();
      } else {
        btn.disabled = false;
        btn.textContent = "DOWNLOAD CLOUDFLARED";
        progressWrap.classList.add("hidden");
        stopTunnelDownloadPolling();
      }
    }
  }

  // -- enable / running --
  // Simplified back to a single running-block (matching the original,
  // proven structure) rather than a separate registering-block --
  // reported real-world failure after the split suggests something
  // about the extra DOM state didn't hold up in the real desktop
  // window (which this sandbox has no way to fully reproduce -- see
  // this file's own history for the honest limitation here). Fewer
  // moving parts, less to get out of sync.
  const canOfferEnable = !!state.running && pa.cloudflaredInstalled && !pa.running;
  $("public-access-enable-block").classList.toggle("hidden", !canOfferEnable);
  $("public-access-running-block").classList.toggle("hidden", !pa.running);
  // Reflects the persisted "keep this on across restarts" choice --
  // same pattern renderExposeApiState's own expose-api-enabled
  // checkbox already uses (see that one a few lines up), safe here
  // for the same reason: by the time polling is actually running
  // (after Enable succeeds and pa.running flips true), this block is
  // already hidden, so there's no live user interaction on this
  // specific checkbox left to clobber.
  $("public-access-keep-alive").checked = !!pa.keepAlive;

  if (pa.running) {
    const starting = !pa.url;
    $("public-access-starting-note").classList.toggle("hidden", !starting);
    $("public-access-url-wrap").classList.toggle("hidden", starting);
    if (!starting) $("public-access-url").value = pa.url;
    // Persistent confirmation of the "keep this on" choice -- stays
    // visible for the whole time the tunnel is running (start or
    // already resolved), so checking the box and clicking Enable
    // doesn't just flash a message with no lasting sign it worked.
    $("public-access-keep-alive-note").classList.toggle("hidden", !pa.keepAlive);
    if (starting) {
      startPublicAccessPolling();
      stopPublicAccessHealthCheck();
    } else {
      stopPublicAccessPolling();
      startPublicAccessHealthCheck();
    }
  } else {
    stopPublicAccessPolling();
    stopPublicAccessHealthCheck();
  }

  setFieldError("public-access-error", pa.error || "");
  showToast("public-access-toast", pa.toast);

  renderSendLinkState(pa.sendLink);
}

// Kept in sync from every renderSendLinkState push -- Cancel reverts
// the two checkboxes back to this (the last server-confirmed state),
// not to some hardcoded default, so backing out of an accidental
// change always lands on what's actually saved.
let lastSendLinkState = null;

function renderSendLinkState(sendLink) {
  if (!sendLink) return;
  lastSendLinkState = sendLink;

  $("send-link-whatsapp-name-text").textContent = sendLink.whatsappTaskName;
  $("send-link-email-name-text").textContent = sendLink.emailTaskName;

  const whatsappBox = $("send-link-whatsapp-enabled");
  whatsappBox.disabled = !sendLink.whatsappQualifies;
  whatsappBox.checked = !!sendLink.whatsappEnabled;
  $("send-link-whatsapp-reason").textContent = sendLink.whatsappQualifies ? "" : sendLink.whatsappReason;
  $("send-link-whatsapp-reason").classList.toggle("hidden", sendLink.whatsappQualifies);

  const emailBox = $("send-link-email-enabled");
  emailBox.disabled = !sendLink.emailQualifies;
  emailBox.checked = !!sendLink.emailEnabled;
  $("send-link-email-reason").textContent = sendLink.emailQualifies ? "" : sendLink.emailReason;
  $("send-link-email-reason").classList.toggle("hidden", sendLink.emailQualifies);

  setFieldError("send-link-error", sendLink.error || "");
  showToast("send-link-toast", sendLink.toast);

  const isActive = !!sendLink.activeKind;
  $("send-link-active-block").classList.toggle("hidden", !isActive);
  if (isActive) {
    $("send-link-status-text").textContent = sendLink.statusText || "";
    $("send-link-pause-resume-btn").textContent = sendLink.paused ? "RESUME" : "PAUSE";
  }
}

function copySendLinkTaskName(kind) {
  const text = kind === "whatsapp"
    ? $("send-link-whatsapp-name-text").textContent
    : $("send-link-email-name-text").textContent;
  copyTextToClipboard(text, `send-link-${kind}-copy-name-btn`);
}

function saveSendLinkSettings() {
  pywebview.api.save_send_link_settings(
    $("send-link-whatsapp-enabled").checked,
    $("send-link-email-enabled").checked,
  );
}

function cancelSendLinkSettings() {
  // Purely a local revert -- nothing was ever persisted by just
  // ticking a checkbox, so there's no backend call to make here,
  // only the visible state to put back the way it was.
  if (lastSendLinkState) renderSendLinkState(lastSendLinkState);
}

function pauseResumeSendLinkTask() {
  pywebview.api.pause_resume_send_link_task();
}

function stopSendLinkTask() {
  pywebview.api.stop_send_link_task();
}

function downloadCloudflared() {
  const btn = $("public-access-download-btn");
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "DOWNLOADING...";
  setFieldError("public-access-download-error", "");
  pywebview.api.download_cloudflared().then((result) => {
    if (result && result.ok === false) {
      // Rejected immediately (unsupported platform, or a download was
      // already running) -- the next state push carries the real
      // reason in publicAccess.downloadError, same pattern
      // downloadFfmpeg's own comment explains.
      btn.disabled = false;
      btn.textContent = "DOWNLOAD CLOUDFLARED";
    }
    if (isRemoteSession()) startTunnelDownloadPolling();
  });
}

// Same "a remote/web session never gets Python's own push updates"
// reasoning as startFfmpegDownloadPolling -- see that function's own
// comment for the fuller explanation. Harmless (just redundant) for
// the desktop window, which already gets these updates pushed live.
function startTunnelDownloadPolling() {
  if (_tunnelDownloadPollTimer !== null) return;
  _tunnelDownloadPollTimer = setInterval(() => {
    pywebview.api.get_cloudflared_download_status().then((status) => {
      if (!status) return;
      const pct = status.percent || 0;
      $("public-access-download-progress-bar").style.width = `${pct}%`;
      $("public-access-download-progress-label").textContent =
        status.stage === "extracting" ? "Extracting..." : `Downloading... ${pct}%`;
      setFieldError("public-access-download-error", status.error || "");
      if (!status.active) {
        stopTunnelDownloadPolling();
        pywebview.api.get_expose_api_state().then((s) => renderExposeApiState(s));
      }
    });
  }, 500);
}
function stopTunnelDownloadPolling() {
  if (_tunnelDownloadPollTimer !== null) {
    clearInterval(_tunnelDownloadPollTimer);
    _tunnelDownloadPollTimer = null;
  }
}

// Polls while a just-started tunnel hasn't been assigned a public URL
// yet (registering with Cloudflare's edge takes a few real seconds --
// see webui_app.py's enable_public_access/wait_for_url) -- needed for
// a remote session same as the download polling above, and harmless
// extra polling for the desktop window, which gets this pushed live
// anyway once wait_for_url resolves.
//
// Reported real-world bug this closes: after the fast-poll cap below,
// this used to just stop polling ENTIRELY and silently -- if
// cloudflared took even slightly longer than that window to register
// (a slower connection, a briefly congested edge), the UI was left
// looking permanently stuck on "registering" with nothing left
// checking for the URL at all, until the person happened to navigate
// away from and back to this section. Falling back to the slower
// health-check cadence instead of stopping outright means it keeps
// checking indefinitely either way -- just less aggressively once the
// first, fast burst of checks didn't catch it.
function startPublicAccessPolling() {
  if (_publicAccessPollTimer !== null) return;
  let ticks = 0;
  _publicAccessPollTimer = setInterval(() => {
    ticks += 1;
    pywebview.api.get_expose_api_state().then((s) => renderExposeApiState(s));
    if (ticks > 35) {
      // Matches the backend's own ~30s wait_for_url window -- past
      // this point a live push on resolution is no longer expected,
      // so fall back to periodic checking instead of assuming it's
      // basically instant from here. Never leaves the UI with NO
      // active polling while still genuinely registering.
      stopPublicAccessPolling();
      startPublicAccessHealthCheck();
    }
  }, 1000);
}
function stopPublicAccessPolling() {
  if (_publicAccessPollTimer !== null) {
    clearInterval(_publicAccessPollTimer);
    _publicAccessPollTimer = null;
  }
}

// Separate from the "just started, waiting for a URL" polling above --
// this runs at a much slower cadence for as long as a tunnel is fully
// up and showing a URL, purely to catch it dying on its own (a
// network blip, cloudflared crashing, hitting the free quick-tunnel's
// own limits) rather than trusting a single snapshot forever. Without
// this, the UI could keep showing a public address as active long
// after the underlying process actually stopped -- looking like it's
// still on when it silently isn't. See QuickTunnel's own docstring
// (tunnel.py) for why this app deliberately doesn't try to auto-
// reconnect in that situation: surfacing it honestly here, rather
// than hiding it behind a silent retry loop, is the point.
let _publicAccessHealthTimer = null;
function startPublicAccessHealthCheck() {
  if (_publicAccessHealthTimer !== null) return;
  _publicAccessHealthTimer = setInterval(() => {
    pywebview.api.get_expose_api_state().then((s) => renderExposeApiState(s));
  }, 20000);
}
function stopPublicAccessHealthCheck() {
  if (_publicAccessHealthTimer !== null) {
    clearInterval(_publicAccessHealthTimer);
    _publicAccessHealthTimer = null;
  }
}

function handlePublicAccessEnableClick() {
  const password = $("public-access-password").value;
  const keepAlive = $("public-access-keep-alive").checked;
  setFieldError("public-access-error", "");
  if (!password) {
    setFieldError("public-access-error", "Enter your password to continue.");
    return;
  }
  showConfirmDialog(
    "This makes every section you haven't marked private reachable by "
    + "anyone with the link, from anywhere on the internet, for as long "
    + "as it stays on -- not just devices on your local network. Continue?",
    { title: "Enable Public Access?", confirmLabel: "Enable", danger: true },
  ).then((proceed) => {
    if (!proceed) return;
    const btn = $("public-access-enable-btn");
    const pwInput = $("public-access-password");
    const keepAliveInput = $("public-access-keep-alive");
    const originalBtnLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = "ENABLING...";
    pwInput.disabled = true;
    keepAliveInput.disabled = true;
    // Reported real-world bug this closes: this used to switch to the
    // "Registering a public address..." view immediately on click,
    // before the backend had even checked the password -- so a wrong
    // password still briefly showed "registering" for something that
    // was never going to start, which is actively misleading (it
    // looks like it's working right up until it suddenly isn't). The
    // password/checkbox/button ARE still locked immediately below
    // (reported request: don't accept input from these while a
    // request is in flight) -- just without pretending registration
    // has begun until the backend actually confirms the tunnel
    // started. The registering view only appears once result.ok is
    // genuinely true, further down.

    function restoreEnableForm() {
      btn.disabled = false;
      btn.textContent = originalBtnLabel;
      pwInput.disabled = false;
      keepAliveInput.disabled = false;
    }

    pywebview.api.enable_public_access(password, keepAlive).then((result) => {
      restoreEnableForm();
      if (result && result.ok) {
        // Not left sitting in the DOM/autofill any longer than it has
        // to be -- the real render, driven by the state fetch right
        // below, takes over from here and shows the running block
        // (with its own "Starting..." note while the URL is still
        // being registered).
        $("public-access-password").value = "";
      } else {
        // Wrong password, cloudflared missing, etc. -- stay right
        // here on the real form with the real error.
        setFieldError("public-access-error", (result && result.error) || "Could not enable Public Access.");
      }
      // Reported real-world bug this closes: the desktop window used
      // to rely ENTIRELY on the backend's own live push (Python
      // calling window.evaluate_js directly) to ever render again
      // after this point -- meaning startPublicAccessPolling() (which
      // only ever gets triggered from inside a render) never even got
      // invoked if that push didn't land for any reason. The result
      // was a "registering" message that could get stuck showing
      // forever, with nothing left actively checking for the URL at
      // all -- not even the polling fallback, since it was never
      // started in the first place. Explicitly fetching and rendering
      // real state right here, for EVERY session (not just remote
      // ones, which already needed this since they have no live push
      // at all -- see expose_api.py's own module docstring), makes
      // this self-sufficient: it no longer matters whether the live
      // push works, since this alone is enough to kick off polling if
      // still registering.
      pywebview.api.get_expose_api_state().then((s) => renderExposeApiState(s));
    }).catch((err) => {
      // Reported real-world bug this closes: with no .catch() here,
      // an unexpected Python-side exception left this promise simply
      // never resolving its own .then() above -- the button stayed
      // disabled forever and nothing ever told the person what
      // happened, even though the tunnel itself may have genuinely
      // started running in the background regardless. Always
      // recovers to a usable state and surfaces SOMETHING readable,
      // and re-fetches state directly rather than trusting the
      // (possibly failed) live push to have gotten through -- if the
      // tunnel really did come up despite the error, this pulls in
      // that real state (which will correctly show the registering/
      // running view on its own) instead of leaving the UI stuck.
      restoreEnableForm();
      $("public-access-error").textContent =
        "Something went wrong enabling Public Access. " + (err && err.message ? err.message : "");
      pywebview.api.get_expose_api_state().then((s) => renderExposeApiState(s));
    });
  });
}

function handlePublicAccessDisableClick() {
  showConfirmDialog(
    "Turn off Public Access? The current public link will stop working immediately.",
    { title: "Disable Public Access?", confirmLabel: "Disable" },
  ).then((proceed) => {
    if (!proceed) return;
    // Same "lock it the instant it's actually confirmed" reasoning as
    // handleManageDeleteClick -- see that function's own comment.
    const btn = $("public-access-disable-btn");
    btn.disabled = true;
    pywebview.api.disable_public_access().then(() => { btn.disabled = false; });
  });
}

function copyPublicAccessUrl() {
  const text = $("public-access-url").value;
  copyTextToClipboard(text, "public-access-copy-btn");
}

function collectExposeVisibility() {
  const visibility = {};
  Object.keys(EXPOSE_API_SECTION_LABELS).forEach((section) => {
    const el = $(`expose-visibility-${section}`);
    // Record's and Expose API's checkboxes are disabled/locked
    // client-side, but their actual values are never read here at all
    // -- true defense in depth relies on the server forcing them
    // regardless (see expose_api.py's save_settings), not on this
    // client-side omission alone.
    if (el && !EXPOSE_API_LOCKED_SECTIONS.has(section)) visibility[section] = el.checked;
  });
  return visibility;
}

function handleExposeApiSave() {
  const enabled = $("expose-api-enabled").checked;
  const port = $("expose-api-port").value;
  const visibility = collectExposeVisibility();
  // Explicitly resets expose-api-save-btn itself here too, not just via
  // renderExposeApiState's own reset above -- that reset only actually
  // runs for a desktop session (the backend's own _push_expose_api_state
  // is a direct window.evaluate_js call, see webui_app.py's _eval, which
  // never reaches a remote browser at all) or once this section happens
  // to be re-fetched later; a remote session's only path back to any
  // render call after this resolves is refreshRemoteState() ->
  // renderAllSectionStates(), which (like Account) never covers this
  // section either. Without this .then(), a remote session's Save
  // button would stay disabled after every single click.
  pywebview.api.save_expose_api_settings(enabled, port, visibility).then(() => {
    $("expose-api-save-btn").disabled = false;
  });
}

function handleExposeApiReset() {
  showConfirmDialog(
    "Reset Expose API settings to defaults? This turns the Network API off.",
    { title: "Reset settings?", confirmLabel: "Reset", danger: true },
  ).then((proceed) => {
    if (!proceed) {
      // guardedClick already disabled expose-api-reset-btn synchronously
      // on click -- cancelling here never reaches the backend, so
      // renderExposeApiState's own reset (added above) never runs for
      // this path. Same direct-reset reasoning as clearLog's own
      // identical cancel-path fix.
      $("expose-api-reset-btn").disabled = false;
      return;
    }
    // Same remote-session reasoning as handleExposeApiSave's own
    // identical .then() above.
    pywebview.api.reset_expose_api_settings().then(() => {
      $("expose-api-reset-btn").disabled = false;
    });
  });
}

function copyExposeApiLink() {
  const text = $("expose-api-link").value;
  copyTextToClipboard(text, "expose-api-copy-btn");
}

// Matches the sidebar's actual nav-item order (see index.html) --
// used as the fallback search order when the section a session would
// otherwise land on turns out to be hidden on this connection.
const SIDEBAR_SECTION_ORDER = [
  "record", "play", "describe", "queue", "edit", "manage", "screen-recording",
  "logs", "customize-hotkeys", "task-hotkeys", "expose-api", "account",
];

function applyHiddenSections(hiddenSections) {
  const hidden = new Set(hiddenSections || []);
  document.querySelectorAll(".nav-item").forEach((el) => {
    el.classList.toggle("hidden", hidden.has(el.dataset.section));
  });
  return hidden;
}

// Maps each hotkey action's key (matching state.hotkeys' own keys --
// see webui_app.py's get_initial_state) to the id of the <span> that
// shows its combo as always-visible hint text under the matching
// button (see index.html). Populated on every state push (unlike the
// Customize Hotkeys section's own rows further down, which are
// deliberately NOT part of this sweep) since these are read-only
// labels with nothing a user could be mid-typing into that a refresh
// might clobber.
const HOTKEY_HINT_IDS = {
  // Each toggle action now populates BOTH the start-side and stop-side
  // hint span with the same key -- Record/Stop, Play/Stop, and Play
  // Tasks/Stop Tasks are still two separate on-screen buttons each,
  // even though they now share exactly one underlying hotkey (see
  // hotkeys.py's own ACTIONS list and _hotkey_record_toggle/
  // _hotkey_play_toggle/_hotkey_queue_toggle in webui_app.py).
  record_toggle: ["record-hotkey", "stop-record-hotkey"],
  cancel_record: ["cancel-record-hotkey"],
  record_pause_resume: ["pause-resume-record-hotkey"],
  screen_ir_toggle: ["screen-ir-hotkey-inline", "screen-ir-hotkey-inline-2", "screen-ir-edit-hotkey-inline"],
  play_toggle: ["play-hotkey", "stop-play-hotkey"],
  pause_resume_play: ["pause-resume-play-hotkey"],
  save_to_queue: ["save-to-queue-hotkey"],
  queue_toggle: ["play-tasks-hotkey", "stop-tasks-hotkey"],
  pause_resume_queue: ["pause-resume-queue-hotkey"],
  save_queue: ["save-queue-hotkey"],
  skip_queue: ["skip-queue-hotkey"],
  prev_queue: ["prev-queue-hotkey"],
};

function applyHotkeyLabels(hotkeys) {
  if (!hotkeys) return;
  window.__latestHotkeys = hotkeys;  // read by confirmSpecialActionRecording below
  Object.entries(HOTKEY_HINT_IDS).forEach(([action, spanIds]) => {
    spanIds.forEach((spanId) => {
      const el = document.getElementById(spanId);
      if (el) el.textContent = hotkeys[action] || "";
    });
  });
}

// Renders every section's state from one get_initial_state()-shaped
// payload -- shared by the initial load (loadMainAppState) and, for a
// remote/browser session only, by refreshRemoteState below. Doesn't
// touch which section is active; callers decide that separately (see
// each one's own comment on why).
function renderAllSectionStates(state) {
  applyHotkeyLabels(state.hotkeys);
  // Re-applied on every full state render, not only at first load:
  // this also runs after a reconnect, and a remote browser session
  // reporting on a different machine's display server must not keep
  // showing (or keep hiding) the warning from a previous one.
  setupEnvironmentWarning(state.environmentWarning);
  const hidden = applyHiddenSections(state.hiddenSections);
  // A hidden section's state comes back as {} (see webui_app.py's
  // get_initial_state), not a real state shape -- skip that section's
  // render call entirely rather than handing it something it wasn't
  // written to expect. There's no nav button pointing at it anyway,
  // now that applyHiddenSections above has hidden it.
  if (!hidden.has("record")) renderRecordState(state.recordState);
  if (!hidden.has("play")) renderPlayState(state.playState);
  if (!hidden.has("describe")) renderDescribeState(state.describeState);
  if (!hidden.has("queue")) renderQueueState(state.queueState);
  if (!hidden.has("schedule")) renderScheduleState(state.scheduleState);
  if (!hidden.has("edit")) renderEditState(state.editState);
  if (!hidden.has("manage")) renderManageState(state.manageState);
  if (!hidden.has("screen-recording")) renderScreenRecordingState(state.screenRecordingState);
  if (!hidden.has("logs")) renderLogState(state.logState);
  return hidden;
}

function loadMainAppState() {
  pywebview.api.get_initial_state().then((state) => {
    const hidden = renderAllSectionStates(state);

    // If the section this session would normally open on isn't
    // visible here (e.g. Record/Expose API on any remote connection,
    // or Manage specifically marked private), land on the first
    // section that actually is, rather than a screen with no nav
    // button pointing at it and blank data underneath.
    let initial = state.initialSection;
    if (hidden.has(initial)) {
      initial = SIDEBAR_SECTION_ORDER.find((s) => !hidden.has(s)) || initial;
    }
    switchToSection(initial);
  });
}

// Methods that either don't change any server-side state (pure
// reads) or already have their own explicit follow-up handling
// elsewhere (auth) -- refreshing after these would be either
// pointless or (for auth) premature/duplicated. Everything else
// mutates something a section's own render function displays
// (selecting or editing a task, inserting a special action, deleting/
// renaming, changing queue order, ...), so the safest default is to
// treat every other method as one that needs a refresh, rather than
// hand-maintaining the (much longer, easier to under-list) set of
// methods that actually do.
const REMOTE_NO_REFRESH_METHODS = new Set([
  "get_auth_state", "get_initial_state", "get_current_username",
  "get_expose_api_state", "get_current_queue_length", "list_special_actions",
  "login", "logout", "setup_credentials", "copy_to_clipboard_fallback",
  // Polled every 800ms while a download is active (see
  // startFfmpegDownloadPolling) -- triggering a full refreshRemoteState()
  // on every single poll tick would be wasteful (an entire app-state
  // re-fetch several times a second) when the poll's own response
  // already carries everything the progress bar needs; a real refresh
  // still happens once, explicitly, the moment the download finishes.
  "get_ffmpeg_download_status",
]);

// Only a remote/browser session needs this at all -- inside the
// desktop window, Python already pushes a fresh render straight into
// the page after every state-changing call on its own (see
// window.evaluate_js throughout webui_app.py); this is what stands in
// for that push over HTTP, where no such live channel exists (see
// pywebview_shim.js's own docstring). Without it, actions like
// selecting a task in Edit Task, inserting a special action, or
// deleting/renaming something would silently update the *server's*
// state while the browser's own DOM never finds out -- clicking would
// appear to do nothing at all.
let _remoteRefreshInFlight = null;
function refreshRemoteState() {
  if (!_mainAppLoaded) return;  // not logged in yet -- nothing to sync
  // Coalesce overlapping refreshes (e.g. two quick clicks) into the
  // single latest fetch rather than piling up redundant requests.
  if (_remoteRefreshInFlight) return _remoteRefreshInFlight;
  _remoteRefreshInFlight = pywebview.api.get_initial_state().then((state) => {
    _remoteRefreshInFlight = null;
    // Deliberately does NOT call switchToSection -- that would yank
    // the user back to whichever section initialSection names (and
    // re-trigger its own refresh_recorded_task_list/etc. call) after
    // every single click, instead of just updating data in place.
    // Only the very first load (loadMainAppState) should choose the
    // active section.
    renderAllSectionStates(state);
  }, () => { _remoteRefreshInFlight = null; });
  return _remoteRefreshInFlight;
}

// Wired up by pywebview_shim.js after every remote API call resolves
// -- see callApiMethod there. Not defined in the shim itself since
// deciding *what* to refresh (and what to skip) is app-specific, not
// something a generic transport shim should own.
window.__onRemoteApiCall = function (methodName) {
  if (!isRemoteSession()) return;
  if (REMOTE_NO_REFRESH_METHODS.has(methodName)) return;
  refreshRemoteState();
};

window.addEventListener("pywebviewready", () => {
  // Guards the entire body below against running more than once.
  // Needed because pywebview's own GTK backend (confirmed via its
  // js/finish.js, which every one of its "run this once the page is
  // ready" injections funnels through) can dispatch this event twice
  // for a single page load -- something specific to that native
  // desktop bridge, not the plain-browser shim in pywebview_shim.js,
  // which only ever dispatches it once. Every addEventListener call
  // below would otherwise get registered twice, so a single real
  // click fires whatever handler it's on twice too. That's silently
  // harmless for a handler that just re-does the same idempotent
  // thing (like re-submitting the same value) -- but for the Insert
  // Position dropdown's own trigger, which *toggles* open/closed, two
  // back-to-back invocations from one click means it opens and then
  // immediately closes itself again, which looks exactly like it
  // never opened at all.
  if (window.__memoryAsstReadyHandled) return;
  window.__memoryAsstReadyHandled = true;

  setupNav();
  setupConfirmDialog();
  setupPromptDialog();
  setupAuthScreens();
  setupRecordRemoteNotice();

  guardedClick("record-btn", beginRecord, () => {
    // Comfortably exceeds WHATEVER delay-before value is currently
    // configured (no fixed number could, since that field has no
    // upper bound -- see guardedClick's own comment on why this is a
    // function, not a constant) -- 15s buffer covers the countdown
    // itself PLUS the brief window after it ends before the server
    // confirms recording has genuinely started, not just the
    // countdown reaching zero. Falls back to a sane default if the
    // field is somehow empty/unparseable rather than computing NaN.
    const delayBefore = parseFloat($("delay-before").value);
    const seconds = Number.isFinite(delayBefore) ? delayBefore : 0;
    return Math.max(6000, (seconds + 15) * 1000);
  });
  // Longer safety-net timeout than the 6000ms default for these two
  // specifically -- confirmed as a real, not just theoretical, race:
  // Recorder.stop()'s own bounded listener joins alone can legitimately
  // take up to ~6s worst case (see that method's own comment on why),
  // before task.save()/screen-recording finalization even get a
  // chance to run on top of that. The default safety net was cutting
  // that close enough to sometimes fire FIRST, re-enabling the button
  // while _record_finishing was still genuinely True server-side --
  // exactly what "the button isn't staying disabled" looks like from
  // the outside, even though the backend was still correctly working
  // the whole time. 20s comfortably clears the realistic worst case
  // while still catching a truly-hung response eventually.
  guardedClick("stop-record-btn", stopRecord, 20000);
  guardedClick("cancel-record-btn", cancelRecord, 20000);
  // Pausing/resuming itself is fast (no listener join involved --
  // see Recorder.pause/resume), so this uses the normal default
  // safety-net timeout, not the extended one Stop/Cancel need.
  guardedClick("pause-resume-record-btn", pauseResumeRecord);
  guardedClick("create-task-btn", createBlankTask);
  $("ffmpeg-download-btn").addEventListener("click", downloadFfmpeg);
  $("tesseract-download-btn").addEventListener("click", downloadTesseract);
  $("name-of-task").addEventListener("keydown", (e) => {
    if (e.key === "Enter") beginRecord();
  });

  guardedClick("play-btn", beginPlay);
  guardedClick("stop-play-btn", stopPlay);
  guardedClick("pause-resume-play-btn", pauseResumePlay);
  $("save-to-queue-btn").addEventListener("click", saveToQueue);

  guardedClick("preview-btn", beginPreview);
  guardedClick("preview-next-btn", previewNextStep);
  guardedClick("preview-stop-btn", stopPreview);

  $("playback-settle-ms").addEventListener("input", () => {
    $("playback-settle-ms-value").textContent = $("playback-settle-ms").value;
  });
  $("playback-speed").addEventListener("input", () => {
    $("playback-speed-value").textContent = Number($("playback-speed").value).toFixed(1);
  });
  guardedClick("save-playback-settings-btn", savePlaybackSettings);
  guardedClick("reset-playback-settings-btn", resetPlaybackSettings);

  $("describe-copy-btn").addEventListener("click", copyDescribeActionsText);
  $("describe-filter-btn").addEventListener("click", toggleDescribeFilterPanel);
  $("describe-filter-select-all").addEventListener("click", (e) => {
    e.preventDefault();
    setDescribeFilterAll(true);
  });
  $("describe-filter-select-none").addEventListener("click", (e) => {
    e.preventDefault();
    setDescribeFilterAll(false);
  });

  $("reorder-save-btn").addEventListener("click", saveReorder);
  $("delete-tasks-btn").addEventListener("click", handleDeleteTasksClick);
  $("queue-select-all").addEventListener("change", handleSelectAllChange);
  guardedClick("play-tasks-btn", playQueue);
  guardedClick("stop-tasks-btn", stopQueue);
  guardedClick("pause-resume-queue-btn", pauseResumeQueue);
  guardedClick("skip-queue-btn", skipQueue);
  guardedClick("prev-queue-btn", prevQueue);
  $("save-queue-btn").addEventListener("click", saveQueue);

  guardedClick("schedule-btn", submitSchedule);
  $("schedule-cancel-btn").addEventListener("click", submitCancelScheduled);
  $("schedule-stop-running-btn").addEventListener("click", stopRunningScheduledItem);
  $("schedule-pause-selected-btn").addEventListener("click", submitPauseSelectedScheduled);
  $("schedule-resume-selected-btn").addEventListener("click", submitResumeSelectedScheduled);
  $("schedule-recurrence-type").addEventListener("change", updateScheduleRecurrenceVisibility);
  document.querySelectorAll('input[name="schedule-recurrence-end-type"]').forEach((radio) => {
    radio.addEventListener("change", updateScheduleRecurrenceEndVisibility);
  });
  $("schedule-tasks-select-all").addEventListener("change", (e) => scheduleSelectAllToggle("tasks", e.target.checked));
  $("schedule-queues-select-all").addEventListener("change", (e) => scheduleSelectAllToggle("queues", e.target.checked));
  $("schedule-table-select-all").addEventListener("change", (e) => {
    const checked = e.target.checked;
    document.querySelectorAll("#schedule-table-body input[type=checkbox]:not(:disabled)").forEach((cb) => {
      cb.checked = checked;
      cb.dispatchEvent(new Event("change"));
    });
  });
  ["schedule-start-day", "schedule-start-month", "schedule-start-year"].forEach((id) => {
    $(id).addEventListener("input", () => updateDayNameField("schedule-start"));
  });
  ["schedule-stop-day", "schedule-stop-month", "schedule-stop-year"].forEach((id) => {
    $(id).addEventListener("input", () => updateDayNameField("schedule-stop"));
  });

  guardedClick("edit-save-btn", saveEditTask);
  $("edit-priority").addEventListener("change", () => {
    pywebview.api.set_edit_task_priority($("edit-priority").value);
  });
  $("edit-allow-interrupt").addEventListener("change", () => {
    const checkbox = $("edit-allow-interrupt");
    if (!checkbox.checked) {
      pywebview.api.set_edit_task_allow_interrupt(false);
      return;
    }
    checkbox.checked = false;  // provisional, same pattern as record-allow-interrupt
    showConfirmDialog(
      "This lets a higher-priority scheduled item pause this task mid-run "
      + "(at its next clean step, never mid-click or mid-keystroke), run first, "
      + "then let this one resume automatically afterward. Real risk: while "
      + "paused, the interrupting task can change window focus, move or close "
      + "windows, or otherwise alter the screen -- this task's remaining steps "
      + "resume into whatever that leaves behind, not necessarily what they "
      + "were originally recorded against. Only enable this if this task's "
      + "later steps can tolerate that. Continue?",
      { title: "Allow this task to be interrupted?", confirmLabel: "Allow it", danger: true },
    ).then((proceed) => {
      checkbox.checked = proceed;
      pywebview.api.set_edit_task_allow_interrupt(proceed);
    });
  });

  $("special-action-search").addEventListener("input", filterSpecialActionCatalog);
  $("special-action-position-search").addEventListener("input", filterSpecialActionPositionList);
  // Typing/arrow-keys/Enter inside the search box shouldn't bubble up
  // to whatever global keydown handling this app does elsewhere (e.g.
  // hotkeys) while this dropdown is open -- same reasoning as the
  // catalog's own search box, which is a plain input with no such
  // handler needed since it's never rendered inside a keyboard-
  // intercepting context the way this floating dropdown can be.
  $("special-action-position-search").addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Escape") {
      closeSpecialActionPositionList();
    }
  });
  $("special-action-value-confirm").addEventListener("click", () => {
    if (!pendingSpecialAction) return;
    const actionId = pendingSpecialAction.actionId;
    const value = Number($("special-action-value-input").value);
    closeSpecialActionValueForm();
    insertSpecialActionAtSelectedPosition(actionId, value);
  });
  $("special-action-value-cancel").addEventListener("click", closeSpecialActionValueForm);

  $("special-action-position-trigger").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleSpecialActionPositionList();
  });
  document.addEventListener("click", (e) => {
    // The list itself is reparented to <body> while open (see
    // openSpecialActionPositionList), so it's no longer a descendant
    // of .custom-select-wrap by the time this runs -- checking both
    // separately (rather than relying on wrap.contains alone) is what
    // stops a click on an option from being misread as an "outside"
    // click and closing the list a moment before that option's own
    // click handler even runs.
    const wrap = $("special-action-position-wrap");
    const list = $("special-action-position-list");
    if (!wrap.contains(e.target) && !list.contains(e.target)) {
      closeSpecialActionPositionList();
    }
  });
  $("edit-undo-btn").addEventListener("click", editUndoAction);
  $("edit-redo-btn").addEventListener("click", editRedoAction);
  $("edit-version-history-btn").addEventListener("click", toggleVersionHistoryPanel);
  document.addEventListener("keydown", (e) => {
    // Only while Edit Task actually has a task loaded, and never
    // while typing in a text field/textarea (Ctrl+Z there should undo
    // that field's own text, not the whole task's edit history).
    if (!(e.ctrlKey || e.metaKey)) return;
    const tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || (e.target && e.target.isContentEditable)) return;
    if ($("edit-loaded-state").classList.contains("hidden")) return;
    const key = e.key.toLowerCase();
    if (key === "z" && !e.shiftKey) {
      e.preventDefault();
      editUndoAction();
    } else if (key === "y" || (key === "z" && e.shiftKey)) {
      e.preventDefault();
      editRedoAction();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeSpecialActionPositionList();
  });
  // The list is position:fixed now (see style.css), placed from the
  // trigger's on-screen rect at open time -- it doesn't move with the
  // page the way an absolutely-positioned dropdown confined to its
  // parent would, so any ancestor scrolling (.content, or the
  // section's own .section-box) needs to close it rather than leave
  // it floating over the wrong spot. Listens on document with capture
  // so it catches every scrollable ancestor, not just .content
  // itself -- but explicitly ignores scroll events whose target is
  // the list itself (or one of its own options): opening the list
  // calls scrollIntoView on the selected option, which fires its own
  // "scroll" event on the list's internal overflow; without this
  // check, that self-scroll would immediately close the list the
  // instant it opened.
  document.addEventListener("scroll", (e) => {
    if ($("special-action-position-list").contains(e.target)) return;
    if (_positionListJustOpened) return;
    closeSpecialActionPositionList();
  }, true);
  // The desktop window is resizable (see webui_app.py's
  // webview.create_window(..., resizable=True)) and a plain browser
  // tab can obviously be resized too -- either one, while the list is
  // open, can move the trigger or shrink the viewport out from under
  // the coordinates it was opened with. Re-positioning here (rather
  // than only closing, the way ancestor scroll does above) keeps it
  // correctly anchored to the trigger through the resize instead of
  // leaving it stranded at its old, now-wrong spot.
  window.addEventListener("resize", () => {
    if ($("special-action-position-list").classList.contains("hidden")) return;
    positionSpecialActionPositionList();
  });

  document.querySelectorAll('input[name="screenshot-mode"]').forEach((el) => {
    el.addEventListener("change", syncScreenshotRegionBlockVisibility);
  });
  $("screenshot-region-select-btn").addEventListener("click", selectScreenshotRegion);
  $("special-action-screenshot-confirm").addEventListener("click", confirmScreenshotInsert);
  $("special-action-screenshot-cancel").addEventListener("click", closeScreenshotForm);

  document.querySelectorAll('input[name="recording-audio-mode"]').forEach((el) => {
    el.addEventListener("change", syncRecordingMicBlockVisibility);
  });
  $("recording-framerate").addEventListener("input", () => {
    $("recording-framerate-value").textContent = $("recording-framerate").value;
  });
  $("recording-quality").addEventListener("input", () => {
    $("recording-quality-value").textContent =
      lastEditQualityLabels[$("recording-quality").value] || "";
  });
  $("special-action-recording-confirm").addEventListener("click", confirmScreenRecordingInsert);
  $("special-action-recording-cancel").addEventListener("click", closeScreenRecordingForm);
  $("special-action-stop-recording-confirm").addEventListener("click", confirmStopRecordingInsert);
  $("special-action-stop-recording-cancel").addEventListener("click", closeStopRecordingForm);
  $("special-action-recording-status-cancel-btn").addEventListener("click", cancelSpecialActionRecording);
  $("wait-event-insert-btn").addEventListener("click", insertWaitEventAtSelectedPosition);
  $("conditional-insert-btn").addEventListener("click", insertConditionalAtSelectedPosition);
  $("edit-overview-toggle-btn").addEventListener("click", toggleEditOverview);
  $("conditional-action-select").addEventListener("change", updateConditionalFormVisibility);
  $("conditional-branch-kind-select").addEventListener("change", updateConditionalFormVisibility);
  $("conditional-condition-kind-select").addEventListener("change", updateConditionalFormVisibility);
  $("conditional-right-type-select").addEventListener("change", updateConditionalFormVisibility);
  updateConditionalFormVisibility();
  $("loop-insert-btn").addEventListener("click", insertLoopAtSelectedPosition);
  $("loop-kind-select").addEventListener("change", updateLoopFormVisibility);
  $("loop-condition-kind-select").addEventListener("change", updateLoopFormVisibility);
  $("loop-right-type-select").addEventListener("change", updateLoopFormVisibility);
  updateLoopFormVisibility();
  $("screen-ir-edit-insert-btn").addEventListener("click", confirmScreenIREditRecording);
  $("screen-ir-edit-status-cancel-btn").addEventListener("click", cancelScreenIREditRecording);
  $("import-task-btn").addEventListener("click", importTask);
  $("import-task-file-input").addEventListener("change", (e) => {
    const file = e.target.files[0];
    e.target.value = "";  // reset so re-selecting the SAME file still fires 'change' next time
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      // reader.result is a data URL ("data:application/zip;base64,XXXX")
      // -- only the part after the comma is the actual base64 payload.
      const base64 = reader.result.split(",")[1];
      runImportTask(base64, false);
    };
    reader.readAsDataURL(file);
  });

  $("record-opt-mouse-events").addEventListener("change", () => {
    // Locked is never true here -- a disabled checkbox can't receive a
    // real user-driven change event in the first place, so the
    // section can't be mid-recording/counting-down/create-task-active
    // at this exact moment.
    syncMouseKeyboardSubOptions(false);
  });
  $("record-opt-keyboard-events").addEventListener("change", () => {
    syncMouseKeyboardSubOptions(false);
  });
  $("record-opt-screen-record").addEventListener("change", () => {
    // Instant local reveal/hide, no round trip -- the checkbox's own
    // state IS the answer to "show the sub-options", no need to wait
    // for Python to push it back.
    $("screen-record-sub-options").classList.toggle(
      "hidden", !$("record-opt-screen-record").checked);
    // Also refreshes the ffmpeg-missing warning/download block
    // immediately, using the last state Python actually pushed (see
    // _lastRecordState's own docstring for why this was a real,
    // confirmed gap otherwise) -- ffmpegAvailable itself doesn't
    // change just because this checkbox was toggled, only whether
    // that warning should be VISIBLE right now does.
    if (_lastRecordState) {
      renderFfmpegAvailability(_lastRecordState, $("record-opt-screen-record").checked);
    }
    pushScreenRecordOptions();
  });
  $("record-allow-interrupt").addEventListener("change", () => {
    const checkbox = $("record-allow-interrupt");
    if (!checkbox.checked) return;  // turning it OFF needs no confirmation
    // Reported real request: inform the person of the risk before
    // they opt in, not after -- so the box is provisionally checked
    // (the browser's own default reaction to the click), then
    // immediately reverted unless they actually confirm.
    checkbox.checked = false;
    showConfirmDialog(
      "This lets a higher-priority scheduled item pause this task mid-run "
      + "(at its next clean step, never mid-click or mid-keystroke), run first, "
      + "then let this one resume automatically afterward. Real risk: while "
      + "paused, the interrupting task can change window focus, move or close "
      + "windows, or otherwise alter the screen -- this task's remaining steps "
      + "resume into whatever that leaves behind, not necessarily what they "
      + "were originally recorded against. Only enable this if this task's "
      + "later steps can tolerate that. Continue?",
      { title: "Allow this task to be interrupted?", confirmLabel: "Allow it", danger: true },
    ).then((proceed) => {
      checkbox.checked = proceed;
    });
  });
  document.querySelectorAll('input[name="audio-mode"]').forEach((el) => {
    el.addEventListener("change", () => {
      syncMicDeviceBlockVisibility();
      pushScreenRecordOptions();
    });
  });
  $("record-framerate").addEventListener("input", () => {
    $("record-framerate-value").textContent = $("record-framerate").value;
  });
  $("record-framerate").addEventListener("change", pushScreenRecordOptions);
  $("record-quality").addEventListener("input", () => {
    const labels = lastQualityLabels || QUALITY_LABELS_FALLBACK;
    $("record-quality-value").textContent = labels[$("record-quality").value] || "";
  });
  $("record-quality").addEventListener("change", pushScreenRecordOptions);

  $("record-opt-screen-ir").addEventListener("change", () => {
    $("screen-ir-sub-options").classList.toggle(
      "hidden", !$("record-opt-screen-ir").checked);
    // Same immediate-refresh fix as record-opt-screen-record's own
    // identical listener above -- see _lastRecordState's own
    // docstring. Covers the tesseract warning too now, since it's
    // gated by this same shared checkbox (see renderRecordState's
    // own comment for why there's no separate OCR checkbox anymore).
    if (_lastRecordState) {
      renderTesseractAvailability(_lastRecordState, $("record-opt-screen-ir").checked);
    }
    pushScreenIROptions();
  });
  $("screen-ir-confidence").addEventListener("input", () => {
    $("screen-ir-confidence-value").textContent = $("screen-ir-confidence").value;
  });
  $("screen-ir-confidence").addEventListener("change", pushScreenIROptions);
  $("screen-ir-timeout").addEventListener("change", pushScreenIROptions);
  $("screen-ir-poll").addEventListener("change", pushScreenIROptions);

  $("ocr-confidence").addEventListener("input", () => {
    $("ocr-confidence-value").textContent = $("ocr-confidence").value;
  });
  $("ocr-confidence").addEventListener("change", pushOcrOptions);
  $("ocr-timeout").addEventListener("change", pushOcrOptions);
  $("ocr-poll").addEventListener("change", pushOcrOptions);

  $("log-filter-section").addEventListener("change", (e) => {
    logFilterSection = e.target.value;
    renderLogState({ entries: lastLogEntries, exportError: "", exportToast: "", clearToast: "" });
  });
  $("log-filter-status").addEventListener("change", (e) => {
    logFilterStatus = e.target.value;
    renderLogState({ entries: lastLogEntries, exportError: "", exportToast: "", clearToast: "" });
  });
  guardedClick("log-clear-btn", clearLog);
  $("log-export-btn").addEventListener("click", exportLog);

  $("manage-tasks-select-all").addEventListener("change", () => handleManageSelectAllChange("tasks"));
  $("manage-queues-select-all").addEventListener("change", () => handleManageSelectAllChange("queues"));
  $("manage-tasks-delete-btn").addEventListener("click", () => handleManageDeleteClick("tasks"));
  $("manage-queues-delete-btn").addEventListener("click", () => handleManageDeleteClick("queues"));
  $("manage-tasks-export-selected-btn").addEventListener("click", handleManageExportSelectedClick);

  $("screen-recording-delete-btn").addEventListener("click", handleScreenRecordingDeleteClick);
  $("screen-recording-select-all").addEventListener("change", handleScreenRecordingSelectAllChange);
  $("screen-recording-export-btn").addEventListener("click", handleScreenRecordingExportSelectedClick);
  $("screen-recording-choose-dir-btn").addEventListener("click", handleScreenRecordingChooseDirClick);
  $("screen-recording-reset-dir-btn").addEventListener("click", handleScreenRecordingResetDirClick);
  $("screen-recording-unload-btn").addEventListener("click", () => {
    pywebview.api.unload_screen_recording();
  });

  $("logout-btn").addEventListener("click", handleLogout);

  // -- Live requirement checklists (Change Password's new-password
  // fields, AND Change Username's new-username field -- both are real
  // "creating a new credential value" fields, unlike Change Username's
  // own Current password field or the Login form, neither of which
  // gets a checklist). The current logged-in username comes from
  // #account-current-username, the same field loadAccountState
  // already populates -- so "different from your username" is checked
  // against the account's real username here, the same rule
  // Api.change_password itself enforces server-side.
  $("change-password-new").addEventListener("input", () => {
    checkPasswordRequirementsLive(
      "change-password-new", "account-current-username", "change-password-new-requirements");
    checkPasswordsMatchLive(
      "change-password-new", "change-password-confirm", "change-password-confirm-requirements");
  });
  $("change-password-confirm").addEventListener("input", () => {
    checkPasswordsMatchLive(
      "change-password-new", "change-password-confirm", "change-password-confirm-requirements");
  });
  $("change-username-new").addEventListener("input", () => {
    checkUsernameRequirementsLive("change-username-new", "change-username-new-requirements");
  });

  wireRequirementChecklistVisibility("change-password-new", "change-password-new-requirements");
  wireRequirementChecklistVisibility("change-password-confirm", "change-password-confirm-requirements");
  wireRequirementChecklistVisibility("change-username-new", "change-username-new-requirements");

  guardedClick("change-password-btn", handleChangePassword);
  guardedClick("change-username-btn", handleChangeUsername);
  guardedClick("auto-login-save-btn", handleSaveAutoLogin);
  guardedClick("settings-background-save-btn", handleSaveBackgroundSettings);
  guardedClick("settings-notif-save-btn", handleSaveNotificationSettings);
  guardedClick("reset-account-btn", handleResetAccount);
  guardedClick("uninstall-app-btn", handleUninstallApp);

  $("expose-api-enabled").addEventListener("change", () => {
    $("expose-api-port-block").classList.toggle("hidden", !$("expose-api-enabled").checked);
  });
  guardedClick("expose-api-save-btn", handleExposeApiSave);
  guardedClick("expose-api-reset-btn", handleExposeApiReset);
  $("hotkey-save-btn").addEventListener("click", saveHotkeys);
  $("hotkey-cancel-btn").addEventListener("click", cancelHotkeyEdits);
  $("hotkey-reset-btn").addEventListener("click", resetHotkeys);
  $("task-hotkeys-tasks-select-all").addEventListener(
    "change", () => handleTaskHotkeysSelectAllChange("tasks"));
  $("task-hotkeys-queues-select-all").addEventListener(
    "change", () => handleTaskHotkeysSelectAllChange("queues"));
  $("task-hotkeys-bulk-reset-btn").addEventListener("click", bulkResetTaskHotkeys);
  $("task-hotkey-save-btn").addEventListener("click", saveTaskHotkey);
  $("task-hotkey-cancel-btn").addEventListener("click", cancelTaskHotkeyEdit);
  $("task-hotkey-reset-btn").addEventListener("click", resetTaskHotkey);
  $("expose-api-copy-btn").addEventListener("click", copyExposeApiLink);
  $("public-access-download-btn").addEventListener("click", downloadCloudflared);
  $("public-access-enable-btn").addEventListener("click", handlePublicAccessEnableClick);
  $("public-access-disable-btn").addEventListener("click", handlePublicAccessDisableClick);
  $("public-access-copy-btn").addEventListener("click", copyPublicAccessUrl);
  $("send-link-whatsapp-copy-name-btn").addEventListener("click", () => copySendLinkTaskName("whatsapp"));
  $("send-link-email-copy-name-btn").addEventListener("click", () => copySendLinkTaskName("email"));
  $("send-link-save-btn").addEventListener("click", saveSendLinkSettings);
  $("send-link-cancel-btn").addEventListener("click", cancelSendLinkSettings);
  $("send-link-pause-resume-btn").addEventListener("click", pauseResumeSendLinkTask);
  $("send-link-stop-btn").addEventListener("click", stopSendLinkTask);

  // Every listener above is safe to wire up unconditionally (clicking
  // any of these buttons before login does nothing harmful -- the
  // corresponding Api methods just act on empty/default state), but
  // nothing actually loads real data, and the main UI stays hidden
  // behind #auth-screen (see index.html), until get_auth_state comes
  // back authenticated. See renderAuthState for what happens next.
  pywebview.api.get_auth_state().then(renderAuthState);
});
