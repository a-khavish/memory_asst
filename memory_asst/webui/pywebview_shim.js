/* pywebview compatibility shim -- only does anything when this page is
 * loaded in a PLAIN BROWSER over the Expose API's HTTP server
 * (expose_api.py), not inside the real pywebview desktop window.
 *
 * Inside the desktop window, pywebview itself injects `window.pywebview
 * .api` (a proxy object whose methods call straight into the running
 * Python process) before firing a `pywebviewready` event -- this is
 * what every `pywebview.api.method_name(...)` call throughout app.js
 * already assumes exists. A plain browser tab has neither: this file
 * fills in an equivalent `window.pywebview.api`, built from a single
 * generic JS Proxy rather than one hand-written wrapper per method, so
 * every one of app.js's 80+ existing `pywebview.api.xxx(...)` calls
 * works completely unchanged, translated into a POST /api/xxx request
 * against expose_api.py's server instead of a direct Python call.
 *
 * LIVE PUSH. Inside the desktop window, Python calls
 * `window.evaluate_js("window.renderPlayState(...)")` directly to push a
 * state change (a countdown ticking, a recording finishing) into the page
 * at any moment, from any background thread. This shim gives a
 * remote/browser session the same thing over HTTP: openEventStream()
 * below opens a Server-Sent Events connection to /events (see
 * expose_api.py), and the same server-side push that updates the desktop
 * window is fanned out to it. So a browser tab now sees background state
 * changes as they happen, not only the results of what it explicitly
 * asked for. What may be pushed is a deny-by-default allowlist gated by
 * the same per-section visibility the /api/* path enforces -- see
 * PUSH_HANDLERS below and expose_api.py's _BROADCAST_ALLOWED.
 */
(function () {
  // Real pywebview's own bridge injection is asynchronous -- it
  // happens after the page has loaded, on its own timeline, not
  // necessarily before this script (a plain, synchronous <script>
  // tag) finishes running. Deciding *immediately* whether this is the
  // native window or a remote/browser session raced against that
  // injection and could lose: on a fast-loading page, this script
  // could conclude "no bridge yet, must be remote" before pywebview
  // had gotten around to injecting anything -- even inside the real
  // native desktop window -- installing this shim's own fake bridge,
  // which then tries to fetch() against an HTTP server that isn't
  // serving *this* window's API at all, surfacing as "Could not reach
  // the server. Check your connection." on login, every time that
  // race was lost.
  //
  // A same-origin location.protocol/hostname check was tried first as
  // a fix for this (checking for a file:// page specifically) and
  // turned out not to be reliable either: webui_app.py hands
  // webview.create_window a bare local file *path*, not an explicit
  // file:// URL, and pywebview's own is_local_url() check (see its
  // util.py) treats a bare path as needing pywebview's *own* bundled
  // local HTTP server -- meaning the real desktop window is actually
  // served over plain http://127.0.0.1:<some port>/..., the exact
  // same scheme a remote/browser session sees from expose_api.py's
  // entirely separate server. There is no reliable synchronous signal
  // (URL, protocol, hostname) available at page-load time that tells
  // these two apart -- pywebview's own bundled server and this app's
  // Network API server are indistinguishable from inside the page by
  // that alone.
  //
  // So: don't guess synchronously at all. Wait briefly to see if
  // window.pywebview shows up on its own first, and only install this
  // shim's fallback once it's had a generous, bounded chance to
  // arrive and genuinely hasn't. A real remote/browser session (where
  // no native bridge is ever coming) only pays this wait once, at
  // page load -- a few seconds tops -- and nothing else is blocked on
  // it in the meantime.
  if (window.pywebview) {
    return; // already here -- nothing to wait for
  }

  function install() {
    if (window.pywebview) return; // arrived while waiting -- nothing to do now

    function callApiMethod(methodName, args) {
      return fetch(`/api/${methodName}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ args: args }),
      })
        .then((response) => response.json().then((data) => ({ response, data })))
        .then(({ response, data }) => {
          if (!response.ok) {
            // Surfaced the same shape webui_app.py's own {"ok": false,
            // "error": "..."} methods already return, so app.js's
            // existing `result.ok` / `result.error` checks work
            // unchanged for an auth failure or a rejected call (e.g.
            // Record over this path -- see expose_api.py) exactly like
            // they do for an ordinary validation failure. Deliberately
            // skips the refresh hook below -- a failed call (401, a
            // rejected method, ...) didn't change anything server-side
            // worth resyncing, and for a 401 specifically, the refresh
            // fetch would just fail the exact same way.
            return { ok: false, error: (data && data.error) || `Request failed (${response.status}).` };
          }
          // Fired after every successful round trip, before this
          // function's own caller ever sees the result -- this is what
          // lets app.js resync the page with whatever this call just
          // changed server-side (see its own window.__onRemoteApiCall
          // for why: there's no live push over HTTP the way the desktop
          // window gets one, so without this, actions like selecting a
          // task would update the server and nothing else). Not awaited
          // and never allowed to affect what this call itself resolves
          // with -- a failure inside app.js's own hook must never turn
          // a real, successful API response into a broken one.
          try {
            if (typeof window.__onRemoteApiCall === "function") window.__onRemoteApiCall(methodName);
          } catch (e) { /* see comment above -- never let this break the actual call */ }
          return data;
        })
        .catch(() => ({ ok: false, error: "Could not reach the server. Check your connection." }));
    }

    window.pywebview = {
      // Marks this as the shim, not the real desktop bridge -- app.js
      // uses this to tell the two apart wherever the difference
      // actually matters (see e.g. its auth-flow handling, which needs
      // to know whether a Python-side push is coming or not; see the
      // KNOWN LIMITATION note up top for why that's not automatic).
      isRemoteShim: true,
      api: new Proxy(
        {},
        {
          get(_target, methodName) {
            if (typeof methodName !== "string") return undefined;
            return function (...args) {
              return callApiMethod(methodName, args);
            };
          },
        }
      ),
    };

    // Live push -- the other half of the bridge. See openEventStream.
    openEventStream();

    // Dispatched on `load` if the page hasn't finished loading yet, or
    // immediately if it already has (the polling loop below can only
    // ever finish *after* load, since load is what lets app.js's own
    // pywebviewready listener exist to catch this in the first place)
    // -- matching the timing real pywebview's own sequencing has (it
    // fires pywebviewready once its bridge is actually ready, which is
    // always after the page's own scripts have finished loading).
    if (document.readyState === "complete") {
      window.dispatchEvent(new Event("pywebviewready"));
    } else {
      window.addEventListener("load", () => {
        window.dispatchEvent(new Event("pywebviewready"));
      });
    }
  }

  // The functions a pushed event is allowed to invoke. Deliberately an
  // explicit allowlist rather than "call whatever the server names": the
  // server already refuses to broadcast anything else (see expose_api.py's
  // own _BROADCAST_ALLOWED), and this is the matching client-side half of
  // that same deny-by-default rule, so a push can only ever reach a known
  // render entry point. Dispatch is by NAME against this list -- never
  // eval() of a server-sent string, which this page's own
  // Content-Security-Policy blocks outright anyway.
  const PUSH_HANDLERS = [
    "renderRecordState",
    "renderPlayState",
    "renderDescribeState",
    "renderEditState",
    "renderManageState",
    "renderQueueState",
    "renderScheduleState",
    "renderScreenRecordingState",
    "renderLogState",
    "showFloatingToast",
  ];

  // Opens the Server-Sent Events stream that gives a remote/browser
  // session the live updates the desktop window has always had (Python
  // calling window.evaluate_js directly). Without this, a browser session
  // only ever saw the result of what it explicitly asked for -- a
  // countdown ticking, a recording finishing, or a queue advancing never
  // arrived on its own. See expose_api.py's /events endpoint.
  //
  // EventSource reconnects on its own after a dropped connection (that's
  // the point of it over a hand-rolled socket), so a brief network blip or
  // a laptop waking from sleep recovers without anything here to do.
  let streamReopenTimer = null;
  function openEventStream() {
    if (typeof EventSource === "undefined") return; // very old browser -- skip
    if (window.__memoryAsstStreamStopped) return;   // real desktop bridge took over

    let stream;
    try {
      // Same-origin, so the session cookie rides along automatically.
      stream = new EventSource("/events");
    } catch (e) {
      scheduleReopen();
      return;
    }
    window.__memoryAsstEventStream = stream;

    stream.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (e) {
        return; // malformed frame -- ignore rather than break the stream
      }
      if (!msg || PUSH_HANDLERS.indexOf(msg.fn) === -1) return;
      const handler = window[msg.fn];
      if (typeof handler !== "function") return; // page hasn't defined it (yet)
      try {
        handler.apply(null, Array.isArray(msg.args) ? msg.args : []);
      } catch (e) {
        // A throwing render function must not kill the stream -- every
        // later push would be lost with it.
        console.error("push handler failed:", msg.fn, e);
      }
    };

    stream.onerror = () => {
      // Two very different cases share this one event, told apart by
      // readyState:
      //   CONNECTING (0): a transient drop -- EventSource is ALREADY
      //     retrying on its own (that's the whole point of using it), so
      //     leave it be. A laptop waking from sleep recovers here.
      //   CLOSED (2): a FATAL error EventSource will never retry -- in
      //     practice a 401, because this stream is opened at page load,
      //     before the user has logged in and a session cookie exists
      //     (the shim has to install first so login can even happen).
      //     Also a session that later expired. Reopen after a short delay
      //     so the now-authenticated session is picked up. This is what
      //     makes live push start working the moment login succeeds,
      //     without the login flow needing to know about the stream.
      if (stream && stream.readyState === EventSource.CLOSED) {
        scheduleReopen();
      }
    };
  }

  function scheduleReopen() {
    if (streamReopenTimer || window.__memoryAsstStreamStopped) return;
    streamReopenTimer = setTimeout(() => {
      streamReopenTimer = null;
      openEventStream();
    }, 4000);
  }

  // Polls for real pywebview's own window.pywebview to show up on its
  // own before installing the fallback above -- see the long comment
  // at the top of this file for why this, not a one-shot synchronous
  // check, is what actually closes the race. 60 attempts at 50ms apart
  // is a generous 3 real seconds before falling back.
  //
  // Crucially, this keeps polling *even after* installing that
  // fallback, rather than stopping there -- a fixed timeout can only
  // ever be a best guess at "how long native injection can take", not
  // a guarantee, and pywebview's own injection (see its js/api.js)
  // unconditionally overwrites window.pywebview whenever it does
  // arrive, real bridge and all, however late. Without this, a
  // genuinely slow-but-real native startup (a cold machine, antivirus
  // scanning, a slow disk) that took longer than the 3s guess would
  // get the fallback installed first, that fallback's one (and, per
  // app.js's own pywebviewready idempotency guard, *only*) setup pass
  // would run against it -- failing every pywebview.api.xxx() call
  // with "Could not reach the server" the whole time, since there's no
  // HTTP server to answer them in native mode -- and then just sit
  // there broken forever even once the real bridge *did* show up
  // moments later, because nothing was watching for that anymore to
  // tell app.js to try again. Every button silently doing nothing,
  // permanently, is exactly that failure mode.
  let installed = false;
  let attempts = 0;
  const fallbackAt = 60;
  const poll = setInterval(() => {
    attempts += 1;
    if (window.pywebview && !window.pywebview.isRemoteShim) {
      // The real bridge is here -- whether this is the very first
      // thing to show up, or a late arrival after our own fallback
      // already ran once against a fake one above. Nothing left to
      // watch for either way.
      clearInterval(poll);
      if (installed) {
        // The fallback ran against a bridge that turned out not to be
        // needed -- close the event stream it opened too (and stop it from
        // reopening), so the desktop window doesn't sit on a pointless
        // connection to a server that isn't serving this window's API
        // (Python pushes straight into this page via evaluate_js in native
        // mode).
        window.__memoryAsstStreamStopped = true;
        if (streamReopenTimer) { clearTimeout(streamReopenTimer); streamReopenTimer = null; }
        try {
          if (window.__memoryAsstEventStream) {
            window.__memoryAsstEventStream.close();
            window.__memoryAsstEventStream = null;
          }
        } catch (e) { /* closing a dead stream is not worth failing over */ }
        // That earlier fallback pass is now stale: it ran app.js's
        // entire setup (including loadMainAppState's initial
        // pywebview.api.get_initial_state() call) against a bridge
        // that could never actually reach anything. Clearing this
        // flag and re-dispatching lets app.js's own pywebviewready
        // listener run its setup again for real, this time against
        // the bridge that can actually answer it -- see its own
        // idempotency guard's comment for why that flag exists in the
        // first place and why resetting it here is safe: it's the
        // same one-run-at-a-time protection, just re-armed once for
        // this one legitimate case.
        window.__memoryAsstReadyHandled = false;
        window.dispatchEvent(new Event("pywebviewready"));
      }
      return;
    }
    if (!installed && attempts >= fallbackAt) {
      installed = true;
      install();
    }
  }, 50);
})();
