"""
Expose API -- optionally makes the same authenticated `Api` instance
the desktop window already talks to also reachable over plain HTTP, on
a configurable port, to any device on the same local network.

# Scope -- what this is and isn't

Bound to 0.0.0.0 -- "Network API" means reachable from any other
device on the same local network (a phone, another PC, a tablet), not
just this machine. Every request still goes through the same
login/session system described below, but that login now travels over
plain HTTP: on an untrusted or shared network, anyone else on it can
see the traffic, including the username/password on login and the
session cookie afterward. This is a deliberate, "convenient on your
own home/trusted network" tradeoff, not a hardened remote-access
feature -- see README.md's Authentication section for the fuller
reasoning on why genuine LAN/remote exposure benefits from more
(HTTPS, in particular) before it's safe on a network you don't fully
trust, none of which is built yet. If that matters for your setup,
keep this off outside networks you trust, or put it behind something
like a WireGuard tunnel or reverse proxy that adds TLS.

Every request still goes through the exact same login/session-token
system the desktop window uses (see auth.py) -- this module adds a
transport (HTTP) and a dispatch mechanism (JSON-RPC-style, one POST
endpoint per Api method), not a separate, weaker access path. A
request with no valid session cookie gets exactly the same "not
authenticated" treatment the desktop window's own JS would get calling
get_initial_state() before login.

# Live push updates

Python calling `window.evaluate_js(...)` to tell the desktop window's JS
"a countdown just ticked" or "recording stopped" now HAS an HTTP
equivalent: the `/events` endpoint below is a Server-Sent Events stream,
one per remote session, fed by `broadcast()`. webui_app.py routes its
state pushes through a single `_push()` helper that updates the desktop
window (evaluate_js) AND calls `broadcast()` here, so a browser tab sees
the same background state changes (a recording finishing, a queue task
completing, a countdown ticking) as they happen -- not only the results
of what it explicitly asked for.

What is allowed to leave this machine over that stream is a deliberately
narrow, deny-by-default allowlist (`_BROADCAST_ALLOWED`), and each push
is gated by the SAME per-section visibility the `/api/*` path enforces,
so a section marked private stops pushing as well as stops answering.
The desktop window's own login state and the always-force-hidden
sections (Expose API, hotkeys) are never broadcast at all. Pushes are
sent as structured `{"fn", "args"}` events the client dispatches by name
against its own allowlist -- never raw JavaScript, which the page's
Content-Security-Policy blocks and which would be an injection surface.

# Section visibility, and Expose API's own special case

Which sections a remote (HTTP) client's frontend renders is controlled
by the visibility settings in ExposeApiSettings.visibility -- but
that's a *frontend* courtesy, not the actual security boundary: the
real enforcement is server-side (see do_POST's own visibility checks
for Record/Account, and _is_forced_hidden_method for Expose API).
Expose API's own checkbox in the settings UI is locked to "hidden" and
uneditable in the frontend for exactly this reason (see webui_app.py's
save_expose_api_settings, which silently forces it server-side too, on
the chance a tampered client ever sent something else) -- it controls
this very server's own network exposure, so a remote client
reconfiguring (or simply reading out) the settings of the connection
it's already using is a self-referential risk worth ruling out
unconditionally rather than trusting a checkbox that same remote
client could, in principle, have been the one to set.

Record, by contrast, is an ordinary toggleable section (default
private, like Account) -- starting/stopping/cancelling a recording
from another device is a legitimate "remote control" use case, since
the recording itself still only ever captures *this* computer's own
screen and input, regardless of which device asked for it to start.
What it doesn't do is let that other device *see* the recording
happen -- there's no live video feed back to a remote session, only
blind start/stop control -- see the Record screen's own info banner
(shown to a remote session only) about the planned follow-up.
"""

from __future__ import annotations

import contextlib
import json
import mimetypes
import queue
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

SETTINGS_PATH = Path.home() / ".memory_asst" / "expose_api.json"
DEFAULT_PORT = 8765
_ASSETS_DIR = Path(__file__).parent / "webui"

# Hard ceiling on the size of a request body this server will read into
# memory for a single /api/* POST -- see do_POST's own use of it. Every
# request body is read whole into memory (json.loads needs the complete
# document), and ThreadingHTTPServer hands each concurrent request its
# own thread, so an un-capped Content-Length is a trivial memory-
# exhaustion lever for anyone who can reach the port (which, with
# Public Access on, is the entire internet). 64 MB is far above any
# legitimate JSON-RPC payload this app actually sends (the largest real
# ones are task imports with embedded Screen IR template images), while
# still refusing an attacker's "declare a 10 GB body" outright, before
# a single byte of it is read.
_MAX_REQUEST_BODY_BYTES = 64 * 1024 * 1024

# Response headers added to EVERY response this server sends (injected
# in the Handler's own end_headers override below, so send_error's
# built-in error responses get them too, not just the hand-built JSON/
# static/media ones). Defense-in-depth hardening for a server that,
# with Public Access on, is reachable from the open internet:
#   * nosniff       -- stops a browser MIME-sniffing a response into a
#                      more dangerous type than its declared Content-Type.
#   * DENY framing   -- this app is never meant to be embedded in an
#                      <iframe>; refusing it outright closes clickjacking.
#   * no-referrer    -- never leak the (public tunnel) URL to third
#                      parties via the Referer header.
#   * no-store       -- this is a control surface, not a CDN; nothing it
#                      returns should sit in a shared/browser cache.
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

# Content-Security-Policy for the HTML documents this server serves.
# Confirmed safe for the remote frontend (index.html + app.js + doc):
# static analysis shows NO inline <script> blocks, no eval/new Function,
# and no inline on* handlers in those pages, so `script-src 'self'`
# doesn't break them. style-src keeps 'unsafe-inline' because the pages
# do use inline `style="..."` attributes (and app.js builds some via
# innerHTML); img-src/media-src allow data: and blob: because Screen IR
# and the recording previews render captured frames as data:/blob: URLs.
# The desktop-only overlay windows (screen_ir_window.html and friends,
# which DO carry one inline <script> each) are loaded by pywebview
# directly, never over this HTTP server, so this policy never touches
# them. The payoff: an injected/reflected external or inline script is
# refused, the page can't be framed, and <base>/<object> hijacks are
# closed -- real XSS/clickjacking hardening for a surface that can be
# public when the tunnel is on.
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

# Explicit content types for the static assets the frontend serves --
# so a browser gets the right type (and, with nosniff on, actually
# honors it) for every asset the UI references, including the new brand
# assets (SVG logo, PNG/ICO icons, fonts). Anything not listed falls
# back to text/plain rather than text/html, so an unexpected file can
# never be served as, or sniffed into, an executable document.
_STATIC_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".map": "application/json",
    ".txt": "text/plain; charset=utf-8",
}


def get_lan_ip() -> str:
    """Best-effort guess at this machine's LAN IP -- the address other
    devices on the same network (a phone, another PC) would actually
    use to reach the server bound to 0.0.0.0 below, as opposed to
    "localhost"/127.0.0.1 which only ever resolves to "this machine"
    from that same machine.

    Opens a UDP "connection" to a public address -- 8.8.8.8 here,
    chosen only because it's virtually always routable, nothing is
    actually sent (UDP connect() is just a local routing-table lookup)
    -- and reads back which local interface/IP the OS would use to
    reach it, which in practice is this machine's LAN IP. Falls back
    to 127.0.0.1 (i.e. "just show localhost") if that lookup fails for
    any reason, e.g. no network connection at all -- a display-only
    fallback, not something that changes what the server actually
    binds to.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()

# Every section this app's sidebar has, in the order the visibility
# list is shown -- Expose API is the one still always force-hidden
# (see module docstring, and the comment on _ALWAYS_HIDDEN_SECTIONS
# just below); everything else defaults to visible (unchecked, i.e.
# "not private") the first time settings are created, matching "expose
# everything except the always-hidden ones" as the least-surprising
# starting point for something a person just turned on to actually use
# remotely. Account and Record are the two exceptions to that default
# -- see _DEFAULT_PRIVATE_SECTIONS.
ALL_SECTIONS = ["record", "play", "describe", "queue", "schedule", "edit", "manage",
                "screen-recording", "logs", "account", "expose-api", "customize-hotkeys",
                "task-hotkeys", "settings"]

# Forced private, unconditionally, regardless of what's stored on disk
# -- not just defaulted, genuinely un-toggleable (the frontend renders
# this locked/disabled in the visibility list). Expose API controls
# this very server's own network exposure -- letting a remote client
# reconfigure (or simply just read out) the settings of the connection
# it's already using is exactly the kind of self-referential risk
# worth ruling out unconditionally rather than trusting a checkbox
# that same remote client could, in principle, have been the one to
# set.
#
# Record used to live here too. It's a toggleable, default-private
# section now instead (see _DEFAULT_PRIVATE_SECTIONS) -- recording
# still only ever captures *this* computer's own screen/input
# regardless of which device asked for it to start (there's no
# version of this feature where a remote browser's own screen gets
# captured instead), so triggering Start/Stop/Cancel from another
# device is a legitimate "remote control" use case someone can opt
# into, not a broken one. What it still isn't is a way to *see* what's
# being recorded from that other device -- there's no live video feed
# back to a remote session, only the ability to start and stop it
# blind. See the Record screen's own info banner for the planned
# follow-up (VNC/RDP-style remote viewing) that would close that gap.
# Customize Hotkeys joins Expose API here too, for a related but
# distinct reason: unlike every other section, there is no "remote"
# version of what it controls at all. A hotkey binding only ever
# reconfigures which *physical key presses on this computer's own
# keyboard* trigger an action -- a remote device has no local hotkeys
# of its own to bind in the first place, and letting one reach in and
# change what a key combo does on somebody else's keyboard, over the
# network, is a real (if narrow) risk with no corresponding legitimate
# use case the way Record's own remote start/stop has. Task Hotkeys
# joins them for the exact same reason as Customize Hotkeys: it's a
# different UI over the same underlying idea (a physical key
# combination on THIS computer's own keyboard triggering an action),
# and a remote device has no local keyboard of its own for any of this
# to mean anything -- see task_hotkey_persistence.py's own module
# docstring for how it otherwise differs from Customize Hotkeys.
_ALWAYS_HIDDEN_SECTIONS = {"expose-api", "customize-hotkeys", "task-hotkeys"}

# Not forced, but defaults to private the first time settings are
# created (or when upgrading a settings file saved before these
# sections existed) -- opt-in rather than opt-out for the two sections
# with a meaningfully bigger blast radius than an ordinary toggleable
# one if left visible by accident on a network that turns out not to
# be as trusted as assumed: Account (changing this app's own login
# credentials) and Record (starting/stopping a screen recording on
# this computer from another device). A person who actually wants
# either exposed remotely can still turn it on explicitly.
# Screen Recording joins Account and Record as default-private -- it
# shows raw screen-capture video (whatever was on screen while a
# Start/Stop Screen Recording special action ran during playback),
# the same "actual footage of this machine" sensitivity Record's own
# default-private reasoning above is about, not just task metadata
# the way Manage's recorded-tasks list is.
# Settings joins them too -- it's where the autostart/background
# toggle (a real OS-level startup registration change) and the
# notifications/webhook configuration (including the webhook URL
# itself, effectively an outbound endpoint this app will POST to)
# live. Neither is "just task metadata" either -- both change how
# this machine behaves even when nobody's looking at it, the same
# bigger-blast-radius reasoning Account/Record/Screen Recording
# already follow.
_DEFAULT_PRIVATE_SECTIONS = _ALWAYS_HIDDEN_SECTIONS | {
    "account", "record", "screen-recording", "settings"}

# Api method names that touch live recording -- refused over the HTTP
# path only when Record's own visibility setting says private (the
# default) -- same pattern as _ACCOUNT_METHOD_NAMES below, now that
# Record is a toggleable section rather than a forced one. See
# _ALWAYS_HIDDEN_SECTIONS' own comment for why triggering these
# remotely is safe to allow at all.
_RECORD_METHOD_PREFIXES = ("begin_record", "stop_record", "cancel_record")

# Screen Recording's own management methods (list/select/rename/export/
# delete existing recordings, plus the save-location picker) -- refused
# over the HTTP path only when Screen Recording's own visibility
# setting says private (the default -- see _DEFAULT_PRIVATE_SECTIONS).
# The video/media bytes themselves are already separately gated by
# ExposeApiServer's own _serve_media (_MEDIA_SECTIONS), but that only
# ever covered the raw file stream -- these are the ordinary Api calls
# a remote session would otherwise be able to make regardless of the
# checkbox (list what recordings exist, export or delete them, change
# where future ones save), the exact same "checkbox has no server-side
# teeth" gap Account/Record are already protected against below.
_SCREEN_RECORDING_METHOD_NAMES = (
    "choose_screen_recording_save_dir", "reset_screen_recording_save_dir",
    "export_screen_recording", "export_screen_recordings",
    "refresh_screen_recording_list", "select_screen_recording_by_path",
    "unload_screen_recording", "rename_screen_recording", "delete_screen_recordings",
)

# Settings section's own methods -- background/autostart and the
# notifications/webhook configuration -- refused over the HTTP path
# only when Settings' own visibility setting says private (the
# default -- see _DEFAULT_PRIVATE_SECTIONS). Same "the checkbox must
# actually do something server-side" reasoning as Account/Record/
# Screen Recording above; Settings had no gating of its own at all
# until this was added, meaning a remote session could silently
# change this machine's autostart registration or notification/
# webhook URL regardless of what this checkbox said.
_SETTINGS_METHOD_NAMES = (
    "get_background_settings_state", "save_background_settings",
    "get_notification_settings", "save_notification_settings",
    "get_notifications_master_enabled", "set_notifications_master_enabled",
)

# Expose API's own settings methods -- refused outright over the HTTP
# path regardless of visibility settings, same reasoning as
# _ALWAYS_HIDDEN_SECTIONS above.
_EXPOSE_API_METHOD_NAMES = ("get_expose_api_state", "save_expose_api_settings", "reset_expose_api_settings",
                            "download_cloudflared", "get_cloudflared_download_status",
                            "enable_public_access", "disable_public_access",
                            "get_hotkey_customize_state", "save_custom_hotkeys", "reset_custom_hotkeys",
                            "get_task_hotkeys_state", "save_task_hotkey", "reset_task_hotkeys")

# Account's and Record's methods -- both refused over the HTTP path
# only when that section's own visibility setting says private (the
# default for both -- see _DEFAULT_PRIVATE_SECTIONS). Unlike Expose
# API above, these two *are* just their checkbox, since neither
# carries Expose API's "reconfigures this very connection" risk.
_ACCOUNT_METHOD_NAMES = ("change_password", "change_username", "get_current_username")

# -- live push (Server-Sent Events) -----------------------------------------
# The desktop window gets state changes pushed straight into its page
# (webui_app.py's own _eval -> window.evaluate_js). A remote browser had no
# equivalent -- it only ever saw what it explicitly asked for, so a countdown
# ticking or a recording finishing never appeared until something triggered a
# fresh request. The /events endpoint below closes that gap: one long-lived
# SSE stream per remote session, fed by broadcast() below.
#
# DENY BY DEFAULT: only the pushes named here are ever allowed to leave this
# machine, and each carries the section it belongs to so the SAME per-section
# visibility gating the /api/* path enforces also applies to pushes. Anything
# not listed is never broadcast -- notably renderAuthState (the DESKTOP
# window's own login state, which is a different session from any remote
# one and must never be pushed at it), renderExposeApiState, and the hotkey
# states, all of which belong to sections that are force-hidden remotely.
_UNSET = object()
_BROADCAST_ALLOWED = {
    "renderRecordState": "record",
    "renderPlayState": "play",
    "renderDescribeState": "describe",
    "renderEditState": "edit",
    "renderManageState": "manage",
    "renderQueueState": "queue",
    "renderScheduleState": "schedule",
    "renderScreenRecordingState": "screen-recording",
    "renderLogState": "logs",
    # Not section-scoped -- a general "something happened" toast.
    "showFloatingToast": None,
}

# How long a stream sits idle before a keepalive comment is sent. Without
# this, an idle connection can be dropped by an intermediary (notably the
# Cloudflare tunnel used by Public Access) with neither end noticing.
_SSE_HEARTBEAT_SECONDS = 20
# Each open stream holds one server thread for its whole lifetime, so the
# number of them is capped rather than unbounded -- a client that opened
# streams in a loop would otherwise be a trivial thread-exhaustion lever.
_MAX_SSE_CLIENTS = 8
# Per-client buffer. A client too slow to keep up has events dropped rather
# than being allowed to block the app thread that produced them.
_SSE_QUEUE_MAXSIZE = 100


def _default_settings() -> dict:
    return {
        "enabled": False,
        "port": DEFAULT_PORT,
        "visibility": {s: (s in _DEFAULT_PRIVATE_SECTIONS) for s in ALL_SECTIONS},
        # Public Access's own persisted "keep this on across restarts"
        # choice -- deliberately a SEPARATE field from "enabled" above
        # (which is Network API's own persisted on/off), saved by
        # webui_app.py's own enable_public_access/disable_public_access
        # rather than through this module's own save_settings (that one
        # is tied to the Network API port/visibility form specifically;
        # this is its own, independent toggle -- see
        # save_public_access_keep_alive below). Defaults False: Public
        # Access opts INTO persisting across restarts, it doesn't opt
        # out of the old "always starts private" behavior by default --
        # see webui_app.py's own Api.__init__ for exactly how this
        # gets honored (or not) at launch.
        "public_access_keep_alive": False,
        # "Send the public URL automatically via WhatsApp/Email"
        # opt-ins -- another independent toggle, same reasoning as
        # public_access_keep_alive just above: this has nothing to do
        # with the Network API port/visibility form, so it gets its
        # own save function (save_send_link_settings) rather than
        # riding along with save_settings. Both default False -- a
        # person has to explicitly opt in, and (see webui_app.py's own
        # qualification check) the checkbox stays unusable regardless
        # until a real, qualifying task exists anyway.
        "send_link_settings": {"whatsapp_enabled": False, "email_enabled": False},
    }


def load_settings() -> dict:
    if not SETTINGS_PATH.is_file():
        return _default_settings()
    try:
        data = json.loads(SETTINGS_PATH.read_text())
    except (OSError, ValueError):
        return _default_settings()
    settings = _default_settings()
    settings["enabled"] = bool(data.get("enabled", False))
    settings["public_access_keep_alive"] = bool(data.get("public_access_keep_alive", False))
    stored_send_link = data.get("send_link_settings")
    if not isinstance(stored_send_link, dict):
        stored_send_link = {}
    settings["send_link_settings"] = {
        "whatsapp_enabled": bool(stored_send_link.get("whatsapp_enabled", False)),
        "email_enabled": bool(stored_send_link.get("email_enabled", False)),
    }
    try:
        settings["port"] = int(data.get("port", DEFAULT_PORT))
    except (TypeError, ValueError):
        settings["port"] = DEFAULT_PORT
    stored_visibility = data.get("visibility", {})
    for section in ALL_SECTIONS:
        if section in _ALWAYS_HIDDEN_SECTIONS:
            settings["visibility"][section] = True  # forced, never read from disk
        else:
            # Falls back to this section's own default (private for
            # Account, visible for everything else) rather than a
            # single hardcoded False for all of them -- matters most
            # for a settings file saved before Account existed, where
            # stored_visibility simply has no "account" key yet.
            settings["visibility"][section] = bool(
                stored_visibility.get(section, section in _DEFAULT_PRIVATE_SECTIONS))
    return settings


def validate_port(port) -> str:
    """Returns an error message, or "" if the port is acceptable."""
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        return "Port must be a number."
    if not (1 <= port_int <= 65535):
        return "Port must be between 1 and 65535."
    if port_int < 1024:
        return ("Ports below 1024 are reserved by the OS and usually need "
                "administrator/root privileges -- pick 1024 or higher.")
    return ""


def save_settings(enabled: bool, port, visibility: dict) -> tuple:
    """Returns (ok, error, settings). Record's and Expose API's
    visibility are forced to hidden here unconditionally, regardless
    of what `visibility` contains -- see module docstring and
    _ALWAYS_HIDDEN_SECTIONS. A falsy `port` (None, "", 0) falls back to
    DEFAULT_PORT *before* validation, not after -- "leave it blank to
    use the default" (this module's promised behavior, and
    webui_app.py's own Api.save_expose_api_settings already relies on
    it) has to actually resolve to a valid port before being checked,
    not be rejected by validate_port for not looking like one yet.

    Preserves the existing public_access_keep_alive and
    send_link_settings values rather than resetting them to
    _default_settings' own defaults -- this form (the Network API
    port/visibility Save button) has nothing to do with either of
    those independent, separately-saved toggles, and saving THIS form
    must never
    silently wipe out a choice made through THAT one."""
    effective_port = port if port else DEFAULT_PORT
    error = validate_port(effective_port) if enabled else ""
    if error:
        return False, error, load_settings()

    settings = _default_settings()
    settings["public_access_keep_alive"] = load_settings()["public_access_keep_alive"]
    settings["send_link_settings"] = load_settings()["send_link_settings"]
    settings["enabled"] = bool(enabled)
    settings["port"] = int(effective_port)
    for section in ALL_SECTIONS:
        if section in _ALWAYS_HIDDEN_SECTIONS:
            settings["visibility"][section] = True
        else:
            settings["visibility"][section] = bool(
                (visibility or {}).get(section, section in _DEFAULT_PRIVATE_SECTIONS))

    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2))
    return True, "", settings


def save_public_access_keep_alive(keep_alive: bool) -> dict:
    """Public Access's own independent persisted toggle -- see
    _default_settings' own comment on why this is separate from
    "enabled" (Network API's). Called from webui_app.py's own
    enable_public_access (True, once a tunnel actually starts
    successfully) and disable_public_access (False, unconditionally --
    clicking Disable IS the "turn it off manually" action the
    checkbox's own label promises), never directly from the frontend.
    Loads the rest of the current settings first and only changes this
    one field, the same "don't disturb anything else" reasoning
    save_settings above now also follows for this same field."""
    settings = load_settings()
    settings["public_access_keep_alive"] = bool(keep_alive)
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2))
    return settings


def save_send_link_settings(whatsapp_enabled: bool, email_enabled: bool) -> dict:
    """The Send Public URL via WhatsApp/Email opt-ins' own Save button
    -- called only from webui_app.py's own save_send_link_settings,
    which validates BOTH checkboxes' own qualification (a real task
    named exactly right, Extreme priority, interruption allowed) are
    still true before ever calling this; this function itself just
    persists whatever it's given; it isn't the place that re-checks
    qualification. Loads the rest of the current settings first and
    only changes these two fields, same "don't disturb anything else"
    reasoning every other independent toggle in this module already
    follows."""
    settings = load_settings()
    settings["send_link_settings"] = {
        "whatsapp_enabled": bool(whatsapp_enabled),
        "email_enabled": bool(email_enabled),
    }
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2))
    return settings


def reset_settings() -> dict:
    settings = _default_settings()
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2))
    return settings


def _is_record_method(method_name: str) -> bool:
    return any(method_name == p or method_name.startswith(p) for p in _RECORD_METHOD_PREFIXES)


def _is_screen_recording_method(method_name: str) -> bool:
    return method_name in _SCREEN_RECORDING_METHOD_NAMES


def _is_settings_method(method_name: str) -> bool:
    return method_name in _SETTINGS_METHOD_NAMES


def _is_forced_hidden_method(method_name: str) -> bool:
    """Expose API's own settings methods -- refused over this HTTP
    path unconditionally, regardless of what the stored visibility
    settings say. See _ALWAYS_HIDDEN_SECTIONS. Record used to be
    covered here too; it's a toggleable, conditionally-blocked section
    now (see do_POST's own _is_record_method check, which gates on
    Record's visibility setting the same way _is_account_method
    does)."""
    return method_name in _EXPOSE_API_METHOD_NAMES


def _is_account_method(method_name: str) -> bool:
    return method_name in _ACCOUNT_METHOD_NAMES


def stream_file_with_range_support(handler: BaseHTTPRequestHandler, file_path: Path):
    """Serves file_path with basic HTTP Range support -- without it,
    <video>'s own seek bar and Chromium/Safari's usual "does the
    server support ranges at all" probe both fail; this is the
    minimum needed for the debug recording preview to actually be
    scrubbable, not just playable start-to-finish. Shared by
    ExposeApiServer's own _serve_media (the remote/network path) and
    LocalMediaServer (the desktop window's own path, see that class's
    docstring) -- the range-serving logic itself has nothing to do
    with who's asking, only the access-control wrapped around it
    differs between the two.

    A <video> element routinely aborts one in-flight range request the
    instant it issues the next one -- every seek (including the
    Describe screen's own per-action timestamp links) does exactly
    this. The client hanging up mid-response is normal, expected HTTP
    server behavior, not a bug in this app, so every socket operation
    below is wrapped to let that happen quietly rather than print an
    alarming (and, on Windows, quite long) traceback to the console
    for something that isn't actually wrong.
    """
    try:
        file_size = file_path.stat().st_size
        content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        range_header = handler.headers.get("Range", "")
        start, end = 0, file_size - 1
        is_partial = False
        if range_header.startswith("bytes="):
            try:
                start_str, end_str = range_header[len("bytes="):].split("-", 1)
                start = int(start_str) if start_str else 0
                end = int(end_str) if end_str else file_size - 1
                is_partial = True
            except ValueError:
                start, end = 0, file_size - 1
        end = min(end, file_size - 1)
        if start < 0 or start > end or file_size == 0:
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{file_size}")
            handler.end_headers()
            return
        handler.send_response(206 if is_partial else 200)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(end - start + 1))
        handler.send_header("Accept-Ranges", "bytes")
        if is_partial:
            handler.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        handler.end_headers()
        with file_path.open("rb") as f:
            f.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                remaining -= len(chunk)
    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
        # The client (almost always the <video> element itself,
        # mid-seek) hung up before this finished sending -- nothing to
        # recover, nothing to report, just stop.
        pass


class LocalMediaServer:
    """A tiny, always-on, localhost-only (127.0.0.1) HTTP server whose
    only job is serving media files (currently just Edit Task's and
    Describe's debug recording preview) to the DESKTOP window's own
    <video> tag as a real, plain http:// URL -- instead of a file://
    one, which is what this used to be and turned out not to be
    reliably loadable by every WebView engine (WebView2 on Windows and
    WebKitGTK on Linux each have their own, not-fully-documented
    quirks around a <video> loading a file:// source, even one from
    the same page's own file:// origin) -- exactly the "works over the
    web, not on the desktop app" bug this class exists to make
    structurally impossible rather than debug further: this serves the
    exact same bytes over plain http://127.0.0.1, a scheme every
    WebView engine reliably loads <video>/<audio> from.

    Bound to 127.0.0.1 specifically, never 0.0.0.0 -- this has nothing
    to do with the separate, user-toggleable Network API server (see
    ExposeApiServer above); it exists purely so THIS computer's own
    desktop window can reach it, runs unconditionally with no
    settings/toggle of its own, and is never reachable from another
    device. No authentication of its own either: anything able to
    reach a 127.0.0.1-bound port is already running ON this computer,
    the same trust boundary the desktop app itself already relies on
    (this mirrors the very first design of this whole file, before
    Network API's 0.0.0.0 mode existed -- see this module's own
    docstring history).
    """

    def __init__(self, api):
        self._api = api
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> Optional[int]:
        """Starts the server on an OS-assigned free port and returns
        it. Idempotent -- calling it again just returns the already-
        running port. Returns None (rather than raising) if the local
        socket bind itself fails for some unusual reason -- the video
        preview simply won't load in that rare case, which is a far
        smaller problem than the app failing to start entirely over
        a feature this incidental."""
        if self._httpd is not None:
            return self._httpd.server_address[1]

        api = self._api

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass  # matches ExposeApiServer's own quiet logging

            def do_GET(self):
                parsed = urlparse(self.path)
                if not parsed.path.startswith("/media/"):
                    self.send_error(404)
                    return
                name = parsed.path[len("/media/"):]
                file_path = api.get_media_file(name)
                if file_path is None or not file_path.is_file():
                    self.send_error(404)
                    return
                stream_file_with_range_support(self, file_path)

        try:
            self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except OSError:
            return None
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self._httpd.server_address[1]

    def stop(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
            self._thread = None

    @property
    def port(self) -> Optional[int]:
        return self._httpd.server_address[1] if self._httpd is not None else None


class ExposeApiServer:
    """A network-reachable HTTP server bridging to an existing `Api`
    instance -- started/stopped based on the "Network API" checkbox
    (see webui_app.Api.save_expose_api_settings). One instance per app
    process; `start()`/`stop()` are idempotent (calling either twice,
    or stop() before start(), is a safe no-op).

    Session model: a session cookie (`memory_asst_session`), issued by
    a successful POST /api/login and checked on every other /api/*
    request -- the exact same session-token concept auth.py already
    has for the desktop window, just carried over HTTP via a cookie
    instead of held in a Python variable across direct function calls.
    Sessions are held in memory only (a plain dict on this server
    instance) -- restarting the app, or toggling the Network API
    checkbox off and back on, invalidates every existing session, the
    same "never persisted, never survives a restart" property
    auth.py's module docstring establishes for the desktop window's
    own session.

    Expiry: fixed duration from login (SESSION_DURATION_SECONDS below),
    not an inactivity timeout -- a remote session is only ever good for
    that long after it was actually issued, active or not, and a
    logged-in browser tab left open past that point has to log in
    again rather than staying silently authenticated forever just
    because someone kept using it. This is deliberately a different,
    stricter model than the local desktop window's own -- see
    webui_app.Api._authenticated's own docstring for that one (never
    persists across a restart, but has no time limit within a single
    running session) -- since a browser tab on another device is a
    meaningfully different exposure than a window on the same physical
    machine the person is sitting at.
    """

    # Fixed at 12 hours -- long enough to comfortably cover a full day
    # of active use without re-prompting mid-task, short enough that a
    # forgotten, still-open browser tab on another device doesn't stay
    # silently authenticated indefinitely. Not (yet) exposed as a
    # user-configurable setting -- "fixed duration from login" was the
    # specific model asked for; a person wanting a different duration
    # can ask for that as a follow-up rather than this being scoped
    # bigger than what was actually requested.
    SESSION_DURATION_SECONDS = 12 * 60 * 60

    def __init__(self, api):
        self._api = api
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._sessions: dict = {}  # token -> expiry (a time.monotonic() timestamp)
        self._lock = threading.Lock()
        # Live-push (SSE) state -- one Queue per connected remote stream.
        # Its own lock, not self._lock: a push happening on an app thread
        # must never contend with session checks on request threads.
        self._sse_clients: list = []
        self._sse_lock = threading.Lock()
        self._sse_shutdown = threading.Event()
        # Per-thread, not per-instance -- ThreadingHTTPServer hands
        # each request its own thread, so this can't leak "is remote"
        # from one concurrent request into another the way a plain
        # instance attribute would.
        self._call_context = threading.local()

    def is_remote_call(self) -> bool:
        """True only while the calling thread is inside an Api method
        this server itself dispatched (see _mark_remote_call in
        do_POST below) -- lets a shared Api method (webui_app.py) tell
        a remote/HTTP caller apart from the desktop window's own
        direct call, in the same process, without changing every
        method's signature to take an explicit flag. Always False for
        the desktop window's own calls, since those never go through
        this server at all."""
        return getattr(self._call_context, "active", False)

    def is_remote_call_authenticated(self) -> bool:
        """Whether THIS specific request's own session cookie was
        valid -- i.e. this particular browser/device actually logged
        in, as opposed to webui_app.Api._authenticated, which reflects
        the desktop window's own, entirely separate login state. Only
        meaningful (and only True) while is_remote_call() is also
        True; see get_auth_state's use of this, which is what a remote
        client's "am I logged in" check has to answer honestly instead
        of borrowing the desktop window's answer to a different
        question."""
        return self.is_valid_session(getattr(self._call_context, "token", None))

    def invalidate_current_session(self):
        """Ends only the one session this request's own cookie
        belongs to -- used by a remote logout, which must never affect
        any other session (another device, or the desktop window's
        own unrelated login state) the way invalidate_all_sessions
        deliberately does on a full server stop/restart."""
        token = getattr(self._call_context, "token", None)
        if token:
            with self._lock:
                self._sessions.pop(token, None)

    @contextlib.contextmanager
    def _mark_remote_call(self, session_token: Optional[str]):
        self._call_context.active = True
        self._call_context.token = session_token
        try:
            yield
        finally:
            self._call_context.active = False
            self._call_context.token = None

    def issue_session(self) -> str:
        token = secrets.token_urlsafe(32)
        expiry = time.monotonic() + self.SESSION_DURATION_SECONDS
        with self._lock:
            self._sessions[token] = expiry
        return token

    def is_valid_session(self, token: Optional[str]) -> bool:
        """True only if this exact token was issued AND its fixed
        expiry (see SESSION_DURATION_SECONDS) hasn't passed yet -- see
        this class's own docstring for why this is a fixed duration
        from login, not an inactivity timeout. An expired token is
        also removed from the dict right here (lazy cleanup on the
        next thing that happens to check it, rather than a separate
        background sweep thread) -- simple and sufficient given how
        few remote sessions this app realistically ever has open at
        once."""
        if not token:
            return False
        with self._lock:
            expiry = self._sessions.get(token)
            if expiry is None:
                return False
            if time.monotonic() >= expiry:
                del self._sessions[token]
                return False
            return True

    def invalidate_all_sessions(self):
        with self._lock:
            self._sessions.clear()

    # -- live push -----------------------------------------------------

    def _register_sse(self, q) -> bool:
        """Adds a stream's queue to the broadcast set. Returns False (and
        registers nothing) once _MAX_SSE_CLIENTS streams are already open,
        so the caller can answer 503 rather than opening an unbounded
        number of long-lived threads."""
        with self._sse_lock:
            if len(self._sse_clients) >= _MAX_SSE_CLIENTS:
                return False
            self._sse_clients.append(q)
            return True

    def _unregister_sse(self, q) -> None:
        with self._sse_lock:
            try:
                self._sse_clients.remove(q)
            except ValueError:
                pass

    def sse_client_count(self) -> int:
        with self._sse_lock:
            return len(self._sse_clients)

    def broadcast(self, fn: str, args: list) -> None:
        """Fans one state push out to every connected remote stream, as a
        STRUCTURED {"fn": ..., "args": [...]} event -- deliberately not the
        raw JavaScript string the desktop window is sent, since replaying
        arbitrary JS in the browser would mean eval() (blocked by this
        server's own Content-Security-Policy, and a genuine injection
        surface besides). The client dispatches it by name against its own
        allowlist instead.

        Silently does nothing when the server isn't running, when `fn`
        isn't in _BROADCAST_ALLOWED (deny by default), or when the section
        that push belongs to is currently marked private -- the same
        boundary the /api/* path enforces, applied to pushes too, so
        turning a section off really does stop its data leaving.

        Never raises and never blocks: a client too slow to drain its own
        queue has this event dropped rather than stalling the app thread
        that produced it."""
        if self._httpd is None:
            return
        section = _BROADCAST_ALLOWED.get(fn, _UNSET)
        if section is _UNSET:
            return  # not an allowlisted push -- never leaves this machine
        if section is not None and load_settings()["visibility"].get(section, True):
            return  # that section is private on this connection
        try:
            payload = json.dumps({"fn": fn, "args": args})
        except (TypeError, ValueError):
            return  # not serializable -- nothing useful to send
        with self._sse_lock:
            clients = list(self._sse_clients)
        for client_queue in clients:
            try:
                client_queue.put_nowait(payload)
            except queue.Full:
                pass  # slow client -- drop this update, keep the app moving

    def is_running(self) -> bool:
        return self._httpd is not None

    def start(self, port: int) -> tuple:
        """Returns (ok, error)."""
        if self._httpd is not None:
            return True, ""
        try:
            server = self
            api = self._api

            class Handler(BaseHTTPRequestHandler):
                # HTTP/1.1 (the stdlib default is 1.0) -- required for the
                # /events SSE stream: a browser's EventSource treats a 1.0
                # response as complete once the initial bytes arrive and
                # closes for good (readyState CLOSED), so live push never
                # started. 1.1 keeps the connection open for streaming.
                # Every other response on this handler already sends an
                # explicit Content-Length, so keep-alive reuse of the
                # connection is well-formed for them too.
                protocol_version = "HTTP/1.1"

                # Silences the default per-request stderr access log --
                # this is a local utility server, not something that
                # needs traffic logging by default, and a noisy stderr
                # would be a strange side effect of an unrelated
                # settings checkbox.
                def log_message(self, format, *args):
                    pass

                def end_headers(self):
                    # Inject the shared security headers into EVERY
                    # response (JSON, static, media, and send_error's own
                    # built-in error pages), in one place, rather than
                    # relying on each response path to remember them. Only
                    # added if the response didn't already set them itself
                    # (none currently do -- this is purely future-proofing
                    # against a later path that legitimately overrides one).
                    existing = {h.lower() for h, _ in self._headers_buffer_names()}
                    for header, value in _SECURITY_HEADERS.items():
                        if header.lower() not in existing:
                            self.send_header(header, value)
                    super().end_headers()

                def _headers_buffer_names(self):
                    # BaseHTTPRequestHandler accumulates outgoing headers in
                    # self._headers_buffer as raw "Name: value\r\n" byte
                    # lines; recover just the names so end_headers above can
                    # avoid duplicating a header a response already set. A
                    # private-attribute read, tolerated because the header-
                    # buffer shape is stable stdlib behavior and the
                    # alternative (tracking sent headers separately) is more
                    # fragile, not less.
                    names = []
                    for raw in getattr(self, "_headers_buffer", []) or []:
                        try:
                            line = raw.decode("latin-1", "replace")
                        except Exception:
                            continue
                        if ":" in line:
                            names.append((line.split(":", 1)[0], None))
                    return names

                def _origin_allowed(self) -> bool:
                    """CSRF guard for state-changing /api/* POSTs. A
                    browser sends an `Origin` header on cross-origin POSTs
                    (including the "simple" text/plain ones that dodge a
                    CORS preflight), so if an Origin is present it MUST
                    match the Host this request was addressed to -- the
                    app's own pages always will (same origin), a malicious
                    third-party page never will. A missing Origin is
                    allowed: native clients (curl, the mobile shell) and
                    some same-origin navigations legitimately omit it, and
                    those aren't the cross-site-scripted-request threat this
                    is about. Works transparently through the Cloudflare
                    quick tunnel too, since cloudflared forwards the public
                    Host header and the browser's Origin carries that same
                    public hostname."""
                    origin = self.headers.get("Origin")
                    if not origin:
                        return True
                    host = self.headers.get("Host", "")
                    try:
                        origin_host = urlparse(origin).netloc
                    except ValueError:
                        return False
                    return bool(origin_host) and origin_host == host

                def _send_json(self, status: int, payload: dict, set_cookie: Optional[str] = None):
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    if set_cookie:
                        # SameSite=Strict: the browser never attaches this
                        # session cookie to a request the app's own pages
                        # didn't initiate, so a malicious third-party page
                        # can't ride an authenticated session to POST to
                        # /api/* (CSRF). Paired with the explicit Origin
                        # check in do_POST below, which also covers the
                        # non-browser / pre-SameSite cases SameSite alone
                        # doesn't. No `Secure` flag: this transport is
                        # plain HTTP by design (see module docstring), and
                        # Secure would make the cookie unusable rather than
                        # add protection.
                        self.send_header(
                            "Set-Cookie",
                            f"memory_asst_session={set_cookie}; HttpOnly; Path=/; SameSite=Strict")
                    self.end_headers()
                    self.wfile.write(body)

                def _session_token(self) -> Optional[str]:
                    cookie_header = self.headers.get("Cookie", "")
                    for part in cookie_header.split(";"):
                        part = part.strip()
                        if part.startswith("memory_asst_session="):
                            return part.split("=", 1)[1]
                    return None

                def _serve_static(self, path: str):
                    if path == "/":
                        path = "/index.html"
                    file_path = (_ASSETS_DIR / path.lstrip("/")).resolve()
                    # Refuses anything that resolves outside _ASSETS_DIR
                    # -- a plain, deliberate path-traversal guard (e.g.
                    # a request for "/../../../etc/passwd" must not be
                    # able to walk out of the webui/ folder this is
                    # meant to serve).
                    try:
                        file_path.relative_to(_ASSETS_DIR.resolve())
                    except ValueError:
                        self.send_error(403)
                        return
                    if not file_path.is_file():
                        self.send_error(404)
                        return
                    content_type = _STATIC_CONTENT_TYPES.get(
                        file_path.suffix.lower(), "text/plain; charset=utf-8")
                    data = file_path.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    # Content-Security-Policy belongs on the HTML document
                    # itself (it governs what that document may load/run),
                    # not on the JS/CSS/image sub-resources -- see
                    # _CONTENT_SECURITY_POLICY for why this policy is safe
                    # for the remote frontend specifically.
                    if content_type.startswith("text/html"):
                        self.send_header("Content-Security-Policy", _CONTENT_SECURITY_POLICY)
                    self.end_headers()
                    self.wfile.write(data)

                # Which section a /media/<name> request belongs to, so
                # it can be refused the same way any other method
                # belonging to a private section would be -- otherwise
                # a hidden Edit Task screen wouldn't stop its debug
                # recording from still being directly fetchable by
                # anyone who guessed (or was previously given) the URL.
                # Extend this alongside get_media_file (webui_app.py)
                # if more named media types are ever added.
                _MEDIA_SECTIONS = {"edit-video": "edit", "describe-video": "describe",
                                    "screen-recording-video": "screen-recording"}
                # "edit-screen-ir-template/" isn't a single fixed name
                # like the three above -- it's a prefix followed by
                # each step's own template path (see get_media_file's
                # own docstring), so it can't live in the same exact-
                # match dict; matched separately below by
                # _media_section_for, which both branches go through.
                _MEDIA_PREFIX_SECTIONS = {"edit-screen-ir-template/": "edit",
                                           "describe-screen-ir-template/": "describe"}

                def _media_section_for(self, name: str):
                    section = self._MEDIA_SECTIONS.get(name)
                    if section is not None:
                        return section
                    for prefix, sec in self._MEDIA_PREFIX_SECTIONS.items():
                        if name.startswith(prefix):
                            return sec
                    return None

                def _serve_media(self, name: str):
                    token = self._session_token()
                    if not server.is_valid_session(token):
                        self.send_error(401)
                        return
                    section = self._media_section_for(name)
                    if section is not None and load_settings()["visibility"].get(section, False):
                        self.send_error(403)
                        return
                    file_path = api.get_media_file(name)
                    if file_path is None or not file_path.is_file():
                        self.send_error(404)
                        return
                    stream_file_with_range_support(self, file_path)

                def _serve_events(self):
                    """The live-push stream (see _BROADCAST_ALLOWED above).
                    Holds the connection open for this session's lifetime,
                    writing one SSE `data:` frame per broadcast and a comment
                    keepalive when idle."""
                    if not server.is_valid_session(self._session_token()):
                        self.send_error(401)
                        return
                    client_queue = queue.Queue(maxsize=_SSE_QUEUE_MAXSIZE)
                    if not server._register_sse(client_queue):
                        # Already at the cap -- refuse rather than opening
                        # another unbounded-lifetime thread.
                        self.send_error(503)
                        return
                    try:
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        self.send_header("Connection", "keep-alive")
                        # Tells any reverse proxy in front of this (the
                        # Cloudflare tunnel, most likely) not to buffer the
                        # stream, which would defeat the whole point.
                        self.send_header("X-Accel-Buffering", "no")
                        self.end_headers()
                        self.wfile.write(b": connected\n\n")
                        self.wfile.flush()
                        while not server._sse_shutdown.is_set():
                            try:
                                payload = client_queue.get(timeout=_SSE_HEARTBEAT_SECONDS)
                            except queue.Empty:
                                self.wfile.write(b": ping\n\n")  # keepalive
                                self.wfile.flush()
                                continue
                            if payload is None:
                                break  # shutdown sentinel
                            self.wfile.write(b"data: " + payload.encode("utf-8") + b"\n\n")
                            self.wfile.flush()
                    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
                        # The browser navigated away/closed the tab -- normal
                        # for a long-lived stream, not an error worth noise.
                        pass
                    finally:
                        server._unregister_sse(client_queue)

                def do_GET(self):
                    parsed = urlparse(self.path)
                    if parsed.path == "/events":
                        self._serve_events()
                        return
                    if parsed.path.startswith("/media/"):
                        self._serve_media(parsed.path[len("/media/"):])
                        return
                    self._serve_static(parsed.path)

                def do_POST(self):
                    parsed = urlparse(self.path)
                    if not parsed.path.startswith("/api/"):
                        self.send_error(404)
                        return
                    method_name = parsed.path[len("/api/"):]

                    # CSRF guard -- see _origin_allowed. Refused before the
                    # body is even read, so a cross-site page can't trigger
                    # any work (or any large-body read) at all.
                    if not self._origin_allowed():
                        self._send_json(403, {"error": "Cross-origin request refused."})
                        return

                    try:
                        length = int(self.headers.get("Content-Length", 0))
                    except (TypeError, ValueError):
                        self._send_json(400, {"error": "Malformed request body."})
                        return
                    if length < 0 or length > _MAX_REQUEST_BODY_BYTES:
                        # Refuse an absurd (or negative) declared length
                        # up front, before reading a single byte -- an
                        # un-capped read here is a memory-exhaustion lever
                        # for anyone who can reach the port.
                        self._send_json(413, {"error": "Request body too large."})
                        return

                    try:
                        raw_body = self.rfile.read(length) if length else b"{}"
                        body = json.loads(raw_body or b"{}")
                    except (ValueError, json.JSONDecodeError):
                        self._send_json(400, {"error": "Malformed request body."})
                        return
                    if not isinstance(body, dict):
                        self._send_json(400, {"error": "Malformed request body."})
                        return
                    args = body.get("args", [])
                    kwargs = body.get("kwargs", {})

                    # Computed once, up front, regardless of which
                    # method this is -- login/setup_credentials/
                    # get_auth_state/check_password_requirements/
                    # check_username_requirements are
                    # reachable with no session at
                    # all (there isn't one yet, or the caller is
                    # asking precisely because it wants to find out),
                    # but even they need to know whether a session
                    # cookie was sent and, if so, whether it's a real
                    # one -- see get_auth_state's own use of
                    # is_remote_call_authenticated() below for why
                    # "reachable without a session" isn't the same
                    # question as "authenticated".
                    token = self._session_token()
                    session_valid = server.is_valid_session(token)

                    # login/setup_credentials/get_auth_state/
                    # check_password_requirements/
                    # check_username_requirements are the
                    # only methods reachable without an existing,
                    # valid session -- every other method requires
                    # one, checked here, not left to each individual
                    # Api method to remember to check itself (see this
                    # module's docstring on why a per-request check at
                    # the transport layer, not per-method, is the real
                    # enforcement point).
                    if method_name not in (
                            "login", "get_auth_state", "setup_credentials",
                            "check_password_requirements", "check_username_requirements"):
                        if not session_valid:
                            self._send_json(401, {"error": "Not authenticated."})
                            return

                    if _is_record_method(method_name) and load_settings()["visibility"].get("record", True):
                        self._send_json(
                            403, {"error": "Recording isn't available on this connection."})
                        return

                    if method_name in _EXPOSE_API_METHOD_NAMES:
                        self._send_json(
                            403, {"error": "Network settings can only be managed on this "
                                            "computer directly."})
                        return

                    if _is_account_method(method_name) and load_settings()["visibility"].get("account", True):
                        self._send_json(
                            403, {"error": "Account management isn't available on this connection."})
                        return

                    if (_is_screen_recording_method(method_name)
                            and load_settings()["visibility"].get("screen-recording", True)):
                        self._send_json(
                            403, {"error": "Screen Recording isn't available on this connection."})
                        return

                    if (_is_settings_method(method_name)
                            and load_settings()["visibility"].get("settings", True)):
                        self._send_json(
                            403, {"error": "Settings isn't available on this connection."})
                        return

                    method = getattr(api, method_name, None)
                    if method_name.startswith("_") or not callable(method):
                        self._send_json(404, {"error": "Unknown method."})
                        return

                    try:
                        with server._mark_remote_call(token):
                            result = method(*args, **kwargs)
                    except Exception:
                        # Never echo the raw exception (message, file
                        # paths, internal state) back to a remote caller
                        # -- that's information disclosure over a surface
                        # that may be public. The detail still goes to the
                        # server's own stderr for the operator to see.
                        import traceback
                        traceback.print_exc()
                        self._send_json(500, {"error": "Internal server error."})
                        return

                    # A fresh session cookie for this specific browser/
                    # device the moment either method reports success
                    # -- see webui_app.py's login()/setup_credentials()
                    # remote branches, which deliberately return
                    # {"ok": True} without otherwise doing anything
                    # that would establish a session themselves; this
                    # is the one place that actually happens.
                    if (method_name in ("login", "setup_credentials")
                            and isinstance(result, dict) and result.get("ok")):
                        new_token = server.issue_session()
                        self._send_json(200, result, set_cookie=new_token)
                        return
                    self._send_json(200, result if isinstance(result, dict) else {"result": result})

            httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        except OSError as e:
            return False, f"Could not start server on port {port}: {e}"

        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever, daemon=True, name="memory_asst-expose-api")
        self._thread.start()
        return True, ""

    def stop(self):
        if self._httpd is None:
            return
        httpd = self._httpd
        self._httpd = None
        self.invalidate_all_sessions()
        # Wake every open event stream so its handler thread returns
        # promptly instead of sitting on its queue until the next
        # heartbeat -- without this, shutdown/server_close can be left
        # waiting on connections that have no reason to still be open.
        self._sse_shutdown.set()
        with self._sse_lock:
            clients = list(self._sse_clients)
        for client_queue in clients:
            try:
                client_queue.put_nowait(None)  # sentinel
            except queue.Full:
                pass
        httpd.shutdown()
        httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None
        # Re-armed so a later start() on this same instance serves again.
        self._sse_shutdown.clear()
