# Security Policy

`memory_asst` records and replays input on the machine it runs on, and can
optionally expose a control surface over the network. That makes its security
posture worth stating plainly. This document describes the threat model, the
protections in place, the residual risks you should understand before turning
on the network features, and how to report a vulnerability.

## What this tool is (and is not)

`memory_asst` is a **local, consent-based automation tool**. It records *your
own* clicks, keystrokes, and scrolls on *your own* computer, at *your* request,
and replays them. Recording is always started explicitly by the person at the
keyboard (or by a schedule that person configured). It is not covert
surveillance software: there is no hidden capture, no exfiltration of captured
input to a third party, and every recording lives only in your own
`~/.memory_asst` directory.

## Threat model

The app is designed against three distinct threats:

1. **Another person with physical access to your computer.** A login gate
   (username + password) guards the whole app and is shown on every fresh
   launch — an already-running app is not the same as an unlocked one.
2. **Another device on your local network**, when the optional **Network API**
   is enabled (it is off by default). That surface binds to `0.0.0.0` and every
   request goes through the same login/session system.
3. **The public internet**, when the optional **Public Access** tunnel
   (Cloudflare quick tunnel) is enabled (also off by default, and not persisted
   across restarts unless you opt in). This is the widest blast radius, and the
   hardening below is scaled to it.

## Credential handling

- Passwords are never stored in plaintext. Only a salted **PBKDF2-HMAC-SHA256**
  hash (600,000 iterations, a fresh 32-byte random salt per credential set —
  OWASP's current recommendation) is written to `~/.memory_asst/auth.json`,
  `chmod 0600`.
- Verification uses constant-time comparison (`hmac.compare_digest`) on **both**
  the username and the password, so response timing never reveals whether just
  the username was correct.
- Failed logins are rate-limited with a **persisted, escalating lockout** per
  username (5 → 30s, 10 → 2min, 15+ → 10min) that survives an app restart, so a
  brute-force script cannot reset the counter by relaunching. Attempts against a
  *non-configured* username are not counted, so an attacker cannot lock out the
  real account by guessing names.
- There is no password-recovery backdoor: losing the password means deleting
  `auth.json` and setting new credentials through the first-run screen.

## Network API / Public Access hardening

When the HTTP control surface is enabled, it applies defense-in-depth
appropriate to a possibly-public endpoint:

- **Session cookies** are `HttpOnly; SameSite=Strict`, held in memory only, and
  expire at a fixed 12 hours from login (not an inactivity timeout). Toggling
  the server off, or restarting the app, invalidates every session.
- **CSRF protection**: every `/api/*` POST is refused unless its `Origin` header
  (when present) matches the request `Host`. Combined with `SameSite=Strict`,
  this blocks a malicious third-party page from riding an authenticated session
  to trigger actions — including the `text/plain` "simple request" trick that
  dodges a CORS preflight.
- **Security headers** on every response: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control:
  no-store`, and a restrictive **Content-Security-Policy** on served HTML
  (`script-src 'self'`, `object-src 'none'`, `base-uri 'self'`,
  `frame-ancestors 'none'`).
- **Request-body size cap** (64 MB), refused up front on `Content-Length`, so a
  declared-but-never-sent giant body cannot exhaust memory on the threaded
  server.
- **Server-side section gating**: sensitive sections (Account, Record, Screen
  Recording, Settings) default to private and are enforced server-side, not just
  hidden in the UI. Network-settings and hotkey methods are refused over the
  network unconditionally.
- **No internal-error disclosure**: unexpected exceptions return a generic
  message to the remote caller; the full traceback goes only to the operator's
  own console.

## Residual risks — read before enabling network features

- **The Network API speaks plain HTTP.** On an untrusted or shared network,
  another device on it can observe traffic, including the login and session
  cookie. Enable it only on networks you trust, or place it behind a TLS
  terminator (a reverse proxy, or a WireGuard/Tailscale tunnel). Public Access
  via Cloudflare *does* wrap the public hop in HTTPS, but the local hop remains
  HTTP.
- **Downloaded helper binaries** (`cloudflared`, `ffmpeg`) are fetched over
  HTTPS from their official GitHub release pages into `~/.memory_asst`. They are
  not currently checksum-pinned (the "latest" release moves), so the trust
  anchor is GitHub + TLS.
- **`os.chmod(0600)` is best-effort on Windows**, where NTFS ACLs — not POSIX
  bits — govern access. The practical protection there is that
  `~/.memory_asst` already sits inside the user's ACL-protected profile
  directory.

## Reporting a vulnerability

Please report suspected vulnerabilities privately rather than opening a public
issue. Open a GitHub **security advisory** on the repository (Security →
Report a vulnerability), or contact the maintainer directly. Include steps to
reproduce, the affected version/commit, and the impact you observed. You can
expect an acknowledgement and, for confirmed issues, a fix and a coordinated
disclosure.
