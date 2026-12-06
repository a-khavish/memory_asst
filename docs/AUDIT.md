# memory_asst — Code, Security & UX Audit

_Audit performed on the codebase at the point the modernization work began,
covering ~38K lines of Python, ~21K lines of frontend, and ~37K lines of
tests. Line counts and the test total below are a snapshot from that moment;
both have grown since._

This is a written record of what was reviewed, what was found, and what was
done about it. It doubles as a map of the app's security-relevant surfaces for
future contributors.

## 1. Summary

`memory_asst` is a mature, unusually well-documented desktop automation app. It
is **not** a codebase riddled with obvious holes — the authentication module in
particular is exemplary. The audit therefore focused on the subtle, higher-blast-
radius surfaces (the network control plane) and on modernization (brand, theme,
packaging). The concrete security fixes landed in this pass are listed in §4 and
in `SECURITY.md`.

Overall assessment: **healthy**. Strong test coverage (2,287 passing tests at
baseline), consistent architecture, and careful documentation. The main risks
live in the optional network-exposure features, which is exactly where the
hardening in this pass was concentrated.

## 2. Scope reviewed

| Area | Modules | Verdict |
| --- | --- | --- |
| Authentication | `auth.py` | Strong; no changes needed |
| Network control surface | `expose_api.py` | Hardened (see §4) |
| Public tunnel | `tunnel.py` | Solid; residual risks documented |
| Local media server | `expose_api.py` (`LocalMediaServer`) | 127.0.0.1-only; fine |
| Playback / matching engine | `player.py` | Correct; recently fixed (scroll-inertia, scale) |
| Recording | `recorder.py` | Consent-based; fine |
| Frontend | `webui/*` | Restyled; CSP-clean |
| Packaging | `pyproject.toml` | Fixed package-data gaps |

## 3. Strengths observed

- **Password storage** follows OWASP to the letter: PBKDF2-HMAC-SHA256 at
  600,000 iterations, per-credential 32-byte salt, constant-time verification of
  *both* username and password, and a persisted escalating lockout that resists
  restart-to-reset and username-guessing DoS.
- **Section visibility is enforced server-side**, not just hidden in the UI —
  the code explicitly notes that "the checkbox is a courtesy, the server is the
  boundary," and backs it up.
- **Threading correctness**: the remote-call context is thread-local, so a
  concurrent request can't leak "is remote / which session" into another.
- **Frontend discipline**: no inline `<script>`, no `eval`, no inline event
  handlers in the pages served over the network — which is what made a strict
  Content-Security-Policy possible without breakage.
- **Documentation density**: nearly every non-obvious decision carries a comment
  explaining the "why," including prior bugs and the reasoning behind fixes.

## 4. Findings and fixes (this pass)

All fixes are in `expose_api.py` and covered by new end-to-end socket tests in
`tests/test_expose_api.py`.

| # | Severity | Finding | Fix |
| --- | --- | --- | --- |
| S1 | High | Cookie-only auth with no CSRF defense; the JSON endpoint accepted `text/plain` bodies that dodge a CORS preflight, so a third-party page could trigger state-changing POSTs. | `SameSite=Strict` cookie **and** a strict `Origin == Host` check on every `/api/*` POST. |
| S2 | Medium | No security headers on responses. | `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, injected on every response via an `end_headers` override. |
| S3 | Medium | No Content-Security-Policy; an injected/reflected script would run. | Strict CSP on served HTML (`script-src 'self'`, `object-src/base-uri/frame-ancestors` locked). Verified live in a headless browser — zero violations. |
| S4 | Medium | Unbounded request-body read → memory-exhaustion lever on a threaded server. | 64 MB cap, refused on `Content-Length` before any read. |
| S5 | Low/Med | 500 responses echoed `str(e)`, leaking exception text and file paths to remote callers. | Generic message to the client; full traceback to the operator's own stderr. |
| S6 | Low | Static server returned `text/html` for unknown suffixes; new asset types unhandled. | Explicit content-type map; unknown types fall back to `text/plain`, never an executable document. |

## 5. Residual risks (accepted / documented, not code-fixed)

- **Plain-HTTP transport** for the Network API is a deliberate "trusted-network"
  tradeoff. Documented in `SECURITY.md`; the recommended mitigation is a TLS
  terminator or a WireGuard/Tailscale tunnel.
- **Helper-binary downloads** (`cloudflared`, `ffmpeg`) are not checksum-pinned
  because they track "latest." Trust anchor is GitHub + TLS. A future
  enhancement could pin per-release checksums via the GitHub API.
- **Method dispatch is allow-by-default** (any public `Api` method is callable
  with a valid session, subject to section gates). This is bounded to
  authenticated LAN/tunnel users and mitigated by the section gating; a future
  hardening could move to an explicit `@remote_exposed` allowlist.

## 6. Modernization performed alongside the audit

- New brand identity: an indigo→violet "replay loop" logo, authored as scalable
  SVG, with a simplified favicon and regenerated multi-resolution app icons.
- A full modern UI redesign (not just a recolor): system-sans typography with
  monospace scoped to technical content, an icon-based sidebar with pill active
  states, modern buttons/inputs/selects/checkboxes, a left-aligned reading
  column, and refreshed section cards — all through CSS + minimal markup so
  every `app.js` DOM hook is preserved.
- The per-section accent-color system (collision-checked) was kept intact; the
  redesign works with it rather than replacing it.
- A full opt-in **light theme** with a sidebar toggle (no-flash, persisted in
  `localStorage`, shared with the docs window), deriving per-section light
  accents from each section's own color via `color-mix`.
- Integrated the logo into the sidebar, auth screen, and docs window; added
  favicon/theme-color metadata.
- Verified live in headless Chromium at desktop/tablet/mobile widths, in both
  themes, including the data-heavy screens (Manage, Play, Logs, Schedule)
  rendered against a seeded real backend.
- Added `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, a CI workflow, this audit,
  and a README with a brand banner, real-data screenshots, and an animated tour.

## 7. Recommended next steps (backlog)

1. Optional TLS for the Network API (self-signed or ACME via the tunnel).
2. `@remote_exposed` allowlist to make remote dispatch deny-by-default.
3. Checksum-pinned helper-binary downloads.
4. ~~WebSocket/SSE push so remote clients see live state~~ — **done**: a
   Server-Sent Events stream (`/events`) now pushes state to remote sessions
   live, gated by the same deny-by-default allowlist + per-section visibility
   as the API.
5. Refresh the in-app instructional `doc-images/` (still on the pre-redesign
   theme) — they depict specific populated app states.
6. A screen-captured demo video recorded on a real desktop running the app
   (the README ships an animated UI tour in the meantime).
