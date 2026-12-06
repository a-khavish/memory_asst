"""
Local authentication -- a login gate in front of the whole app, for two
distinct threat models at once (both explicitly requested, not just the
more obvious one):

  (a) Someone else with physical access to this same computer opening
      the app. The login screen shows on every fresh launch of the
      process, not just once ever -- an already-authenticated session
      does NOT persist across restarts (see webui_app.Api's
      _authenticated flag, which always starts False), so leaving the
      app running isn't the same as leaving it "logged in forever";
      closing and relaunching it always asks again.
  (b) The future network-exposed surface (remote control from a phone
      or another PC) this whole system is being built ahead of. See
      README.md's Authentication section for the full design
      discussion, including what's deliberately NOT built yet (the
      actual network listener) and why the pieces here are built to
      already be correct for that surface once it exists, not just for
      today's local-only case.

# What's stored, and how

Nothing plaintext ever touches disk. Every install goes through the
in-app first-run setup screen -- see reject_env_credentials's own
docstring for why MEMORY_ASST_USERNAME/MEMORY_ASST_PASSWORD are no
longer read to provision credentials at all, even though earlier
versions of this project supported that. Once set, only a salted
PBKDF2 hash is ever persisted, in ~/.memory_asst/auth.json. There is no
"recover my password" path and no plaintext copy anywhere to recover --
losing the password means deleting auth.json and setting new
credentials via the first-run setup screen again, the same tradeoff
any password manager with no cloud recovery makes.

Hashing: PBKDF2-HMAC-SHA256, 600,000 iterations, a fresh cryptographically
random 32-byte salt per credential set -- OWASP's current (2023+)
Password Storage Cheat Sheet recommendation for PBKDF2-SHA256
(https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html#pbkdf2).
Implemented via the standard library's hashlib.pbkdf2_hmac rather than a
third-party KDF (Argon2id is stronger against GPU/ASIC attacks, but
would add a compiled dependency for a desktop app that has to install
cleanly on three OSes with `pip install .` and no system package
manager assumptions -- PBKDF2 at OWASP's recommended cost factor is a
reasonable, dependency-free floor for this app's actual threat model).
Verification uses hmac.compare_digest, not `==`, so comparing a
correct-length-but-wrong hash never takes measurably different time
than comparing a right one (a timing side-channel that a naive `==`
comparison is vulnerable to).

Lockout: failed attempts are tracked *per username*, persisted (not
just in-memory) specifically so a lockout can't be trivially bypassed
by restarting the app -- 5 failed attempts locks that username out for
an escalating cooldown (see _LOCKOUT_THRESHOLD/_LOCKOUT_SECONDS) rather
than a fixed one, so a script hammering the login can't just wait out
the same fixed delay forever. A successful login clears the counter.

File permissions: chmod 0600 (owner read/write only) is applied after
every write, on every OS this runs on -- effective, verifiable
enforcement on Linux/macOS; on Windows, os.chmod's effect is much more
limited (Windows uses NTFS ACLs, not POSIX permission bits), so this is
defense in depth there rather than a guarantee -- the practical
protection on Windows is that ~/.memory_asst already inherits the
owning user's normal profile-folder ACL (other local accounts can't
read another user's profile directory by default), not this chmod
call. Documented here rather than overclaimed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import string
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

AUTH_DIR = Path.home() / ".memory_asst"
AUTH_PATH = AUTH_DIR / "auth.json"

_PBKDF2_ALGORITHM = "sha256"
_PBKDF2_ITERATIONS = 600_000  # OWASP's current PBKDF2-HMAC-SHA256 recommendation
_SALT_BYTES = 32
_HASH_LEN = 32  # SHA-256 digest size

# Escalating lockout: 5 failed attempts -> 30s, 10 -> 2min, 15+ -> 10min.
# Deliberately not a single fixed delay -- a fixed delay can just be
# waited out forever by an automated attempt; escalating cost makes
# sustained brute-forcing progressively less worthwhile without ever
# permanently locking a legitimate user out of their own account (the
# counter always resets on a successful login, and even the longest
# tier is a wait, not a permanent lock).
_LOCKOUT_THRESHOLD = 5
_LOCKOUT_TIERS = [(5, 30), (10, 120), (15, 600)]  # (attempt count, seconds)

# A common-weak-password blocklist was considered and deliberately
# dropped in favor of the app's own explicit, user-specified rule set
# below (length bounds, character-class requirements, and a
# not-contains-username check) -- every rule actually enforced here is
# also shown on the live checklist, with no hidden extra check.

_USERNAME_MIN_LEN = 3
_USERNAME_MAX_LEN = 30
_USERNAME_CHARSET_RE = re.compile(r"^[a-z0-9._]+$")
_USERNAME_CONSECUTIVE_SEPARATOR_RE = re.compile(r"[._]{2,}")

_PASSWORD_MIN_LEN = 8
_PASSWORD_MAX_LEN = 32
_PASSWORD_SPACE_OR_SPECIAL_RE = re.compile(r"[^A-Za-z0-9]")


def _load_raw() -> dict:
    if not AUTH_PATH.is_file():
        return {}
    try:
        return json.loads(AUTH_PATH.read_text())
    except (OSError, ValueError):
        return {}


def _save_raw(data: dict) -> None:
    AUTH_DIR.mkdir(parents=True, exist_ok=True)
    AUTH_PATH.write_text(json.dumps(data, indent=2))
    try:
        # 0600 -- owner read/write only. Best-effort on Windows; see
        # this module's docstring for why that's not a gap that
        # matters much there in practice.
        os.chmod(AUTH_PATH, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def has_credentials() -> bool:
    data = _load_raw()
    return bool(data.get("username")) and bool(data.get("hash"))


def delete_credentials() -> bool:
    """Removes auth.json entirely, returning the app to its pre-setup
    state (has_credentials() becomes False again -- the same state a
    genuinely fresh install would be in). Used by webui_app.py's own
    reset_account, itself gated behind re-verifying the current
    password first (this function has no password check of its own --
    it's a pure, unconditional delete, exactly like _save_raw has no
    validation of its own either; the check belongs at the call site
    that decides whether this should run at all). Returns True if
    nothing was there to delete in the first place -- same idempotent,
    not-an-error contract every other remove()-style function in this
    project uses."""
    try:
        AUTH_PATH.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def is_auto_login_enabled() -> bool:
    """Whether this computer's own launch of the app should skip the
    login screen entirely once credentials already exist (see
    webui_app.Api.try_auto_login) -- stored alongside the credentials
    themselves, not in a separate settings file, since it only ever
    makes sense in the context of a specific set of credentials
    existing at all (has_credentials() is always checked alongside
    this at the actual call site). Off by default -- same reasoning as
    every other new capability in this project (see player.py's own
    verify_focus/restore_window_state, or background_settings.py's own
    docstring): skipping the login screen is a real, deliberate step
    down in this computer's own protection against someone else with
    physical access to it (see this module's own docstring on that
    exact threat model), and should be something a person turns on
    knowingly, with the warning webui_app.py's own set_auto_login
    surfaces, not a default a fresh install quietly opts them into."""
    data = _load_raw()
    return bool(data.get("auto_login_enabled", False))


def set_auto_login_enabled(enabled: bool) -> None:
    """Persists the preference itself -- see webui_app.Api.set_auto_login
    for the password re-verification gate this is called behind (this
    function, like set_credentials, has no validation of its own; the
    check belongs at the call site)."""
    data = _load_raw()
    data["auto_login_enabled"] = bool(enabled)
    _save_raw(data)


def get_username() -> Optional[str]:
    """The currently configured username, or None if no credentials
    exist yet. Public accessor -- callers outside this module should
    use this instead of reaching into _load_raw() directly."""
    data = _load_raw()
    return data.get("username")


def _hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac(
        _PBKDF2_ALGORITHM, password.encode("utf-8"), salt, _PBKDF2_ITERATIONS, dklen=_HASH_LEN)


def password_requirement_checks(password: str, username: str) -> Dict[str, bool]:
    """Per-requirement pass/fail breakdown of validate_new_password's
    own rules -- used by the live, real-time requirement checklist the
    Auth Setup and Change Password forms show as someone types (see
    webui_app.Api.check_password_requirements), so the UI can show a
    live checkmark per requirement without a second, independently-
    maintained copy of these rules ever existing in JavaScript, where
    it could silently drift out of sync with this, the actual
    enforcement point. validate_new_password itself is rewritten in
    terms of this, immediately below, so there is exactly one source
    of truth for what each rule actually checks.

    An empty password reports every single requirement as unmet,
    including ones that would otherwise be vacuously true for an empty
    string -- max_length (0 <= 32) and not_contains_username (a blank
    string never "contains" anything) were both confirmed to do
    exactly that before this guard existed, which meant the live
    checklist showed some items green for a completely blank,
    just-focused field before anything had even been typed. A field
    with nothing in it hasn't met any requirement yet, full stop."""
    password = password or ""
    username = username or ""
    if password == "":
        return {
            "min_length": False, "max_length": False, "has_space_or_special": False,
            "has_upper": False, "has_lower": False, "has_digit": False,
            "not_contains_username": False,
        }
    return {
        "min_length": len(password) >= _PASSWORD_MIN_LEN,
        "max_length": len(password) <= _PASSWORD_MAX_LEN,
        "has_space_or_special": bool(_PASSWORD_SPACE_OR_SPECIAL_RE.search(password)),
        "has_upper": any(c.isupper() for c in password),
        "has_lower": any(c.islower() for c in password),
        "has_digit": any(c.isdigit() for c in password),
        "not_contains_username": username == "" or username.lower() not in password.lower(),
    }


def validate_new_password(password: str, username: str) -> str:
    """Returns an error message, or "" if the password is acceptable.
    Implemented in terms of password_requirement_checks above so there
    is exactly one source of truth for what each rule actually checks;
    checked in the same order as that function's own dict, first
    failure wins."""
    checks = password_requirement_checks(password, username)
    if not checks["min_length"]:
        return f"Password must be at least {_PASSWORD_MIN_LEN} characters."
    if not checks["max_length"]:
        return f"Password must be no more than {_PASSWORD_MAX_LEN} characters."
    if not checks["has_space_or_special"]:
        return "Password must contain a space or a special character."
    if not checks["has_upper"]:
        return "Password must contain an uppercase letter."
    if not checks["has_lower"]:
        return "Password must contain a lowercase letter."
    if not checks["has_digit"]:
        return "Password must contain a number."
    if not checks["not_contains_username"]:
        return "Password can't contain your username."
    return ""


def username_requirement_checks(username: str) -> Dict[str, bool]:
    """Per-requirement pass/fail breakdown of this app's username
    format rules -- the single source of truth both
    validate_new_username (below) and the live Auth Setup checklist
    (see webui_app.Api.check_username_requirements) are built from,
    the same "one dict of booleans, one error-string wrapper on top
    of it" pattern password_requirement_checks/validate_new_password
    already establish just above."""
    username = username or ""
    return {
        "length": _USERNAME_MIN_LEN <= len(username) <= _USERNAME_MAX_LEN,
        "valid_chars": bool(_USERNAME_CHARSET_RE.match(username)) if username else False,
        "starts_with_letter": bool(username) and username[0] in string.ascii_lowercase,
        "ends_with_letter_or_number": bool(username) and (
            username[-1] in string.ascii_lowercase or username[-1].isdigit()),
        "no_consecutive_separators": username != "" and not _USERNAME_CONSECUTIVE_SEPARATOR_RE.search(username),
    }


def validate_new_username(username: str) -> str:
    """Returns an error message, or "" if the username is acceptable.
    Checked in the same order as username_requirement_checks' own
    dict, mirroring validate_new_password's own established
    "one rule per line, first failure wins" style."""
    username = username or ""
    checks = username_requirement_checks(username)
    if not checks["length"]:
        return f"Username must be {_USERNAME_MIN_LEN}-{_USERNAME_MAX_LEN} characters."
    if not checks["valid_chars"]:
        return "Username can only contain lowercase letters, numbers, periods, and underscores."
    if not checks["starts_with_letter"]:
        return "Username must start with a letter."
    if not checks["ends_with_letter_or_number"]:
        return "Username must end with a letter or a number."
    if not checks["no_consecutive_separators"]:
        return "Username can't have two periods/underscores in a row (or a mix of them back to back)."
    return ""


def set_credentials(username: str, password: str) -> None:
    """Overwrites whatever credentials (if any) previously existed.
    Callers are responsible for their own confirmation/validation
    before calling this -- see webui_app.Api.setup_credentials for the
    actual UI-facing flow, including validate_new_password above."""
    salt = secrets.token_bytes(_SALT_BYTES)
    hashed = _hash_password(password, salt)
    data = _load_raw()
    data["username"] = username
    data["salt"] = salt.hex()
    data["hash"] = hashed.hex()
    data["iterations"] = _PBKDF2_ITERATIONS
    # Changing the password is exactly the moment to also clear any
    # standing lockout -- someone who just successfully proved they
    # know (or are setting) the credentials shouldn't still be locked
    # out from attempts against the *old* password.
    data.pop("failed_attempts", None)
    data.pop("last_failed_at", None)
    _save_raw(data)


def change_username(new_username: str, current_password: str) -> Tuple[bool, str]:
    """Requires the *current* password (verified against the
    *existing* username, not the new one -- there's nothing to verify
    it against yet) -- same reasoning as webui_app.Api.change_password:
    someone who found the app already unlocked and unattended
    shouldn't be able to change who the account belongs to without
    proving they know the password first. Does not touch the salt/hash
    at all -- only the stored username field changes, so the existing
    password keeps working unchanged after this."""
    new_username = (new_username or "").strip()
    error = validate_new_username(new_username)
    if error:
        return False, error

    data = _load_raw()
    current_username = data.get("username")
    if not current_username:
        return False, "No account exists yet."

    ok, error = verify_credentials(current_username, current_password or "")
    if not ok:
        return False, "Current password is incorrect."

    if new_username.lower() == current_username.lower():
        return False, "That's already the current username."

    data["username"] = new_username
    _save_raw(data)
    return True, ""


def get_lockout_status(username: str) -> Tuple[bool, int]:
    """Returns (is_locked_out, seconds_remaining). seconds_remaining is
    0 when not locked out."""
    data = _load_raw()
    if (data.get("username") or "").lower() != (username or "").lower():
        return False, 0
    attempts = int(data.get("failed_attempts", 0))
    last_failed_at = data.get("last_failed_at")
    if attempts < _LOCKOUT_THRESHOLD or not last_failed_at:
        return False, 0
    wait_seconds = _LOCKOUT_TIERS[0][1]
    for threshold, seconds in _LOCKOUT_TIERS:
        if attempts >= threshold:
            wait_seconds = seconds
    elapsed = time.time() - float(last_failed_at)
    remaining = wait_seconds - elapsed
    if remaining <= 0:
        return False, 0
    return True, int(remaining) + 1


def _record_failed_attempt(username: str) -> None:
    data = _load_raw()
    if (data.get("username") or "").lower() != (username or "").lower():
        # A failed attempt against a *different* username than the one
        # actually configured isn't tracked at all -- there's nothing
        # to lock, and doing so would let an attacker lock out the
        # real account merely by guessing usernames, a denial-of-
        # service angle worth closing off rather than a nice-to-have.
        return
    data["failed_attempts"] = int(data.get("failed_attempts", 0)) + 1
    data["last_failed_at"] = time.time()
    _save_raw(data)


def _clear_failed_attempts(username: str) -> None:
    data = _load_raw()
    if data.get("failed_attempts") or data.get("last_failed_at"):
        data.pop("failed_attempts", None)
        data.pop("last_failed_at", None)
        _save_raw(data)


def verify_credentials(username: str, password: str) -> Tuple[bool, str]:
    """Returns (ok, error_message). error_message is user-facing and
    deliberately identical whether the username or the password was
    wrong -- distinguishing "unknown username" from "wrong password"
    in the response tells an attacker which usernames are even worth
    guessing against, for zero benefit to a legitimate user (who
    already knows which one they meant to type)."""
    locked, remaining = get_lockout_status(username)
    if locked:
        return False, f"Too many failed attempts. Try again in {remaining}s."

    data = _load_raw()
    stored_username = data.get("username")
    stored_salt_hex = data.get("salt")
    stored_hash_hex = data.get("hash")
    if not stored_username or not stored_salt_hex or not stored_hash_hex:
        return False, "Invalid username or password."

    # Constant-time on both the username AND the password comparison --
    # comparing an obviously-wrong username with `==` and short-
    # circuiting before ever hashing the password would let a timing
    # difference reveal whether the username alone was correct.
    username_ok = hmac.compare_digest(
        (username or "").lower().encode("utf-8"), stored_username.lower().encode("utf-8"))
    computed_hash = _hash_password(password or "", bytes.fromhex(stored_salt_hex))
    password_ok = hmac.compare_digest(computed_hash, bytes.fromhex(stored_hash_hex))

    if username_ok and password_ok:
        _clear_failed_attempts(stored_username)
        return True, ""

    _record_failed_attempt(username)
    return False, "Invalid username or password."


def reject_env_credentials() -> None:
    """Deliberately the opposite of what this function used to do.
    MEMORY_ASST_USERNAME/MEMORY_ASST_PASSWORD are no longer read to
    provision credentials at all -- every install now goes through the
    in-app setup screen, no exceptions, for the strongest guarantee
    that a real person actually set (and saw) their own credentials
    rather than inheriting whatever happened to already be sitting in
    a shell's environment (a leftover env var from an old script, a
    misconfigured CI/provisioning tool, or -- the actual risk this is
    now guarding against -- someone else's attempt to seed an account
    on this machine without the person present ever seeing a setup
    screen at all).

    If either variable is set, both are removed from THIS process's
    own environment (os.environ, not the shell/OS-level environment
    the process was launched from, which Python has no way to modify
    even if it wanted to) so nothing else running in this same process
    can read them either, and has_credentials() below is what
    ultimately decides whether setup is needed -- never these
    variables, regardless of whether they're present."""
    for key in ("MEMORY_ASST_USERNAME", "MEMORY_ASST_PASSWORD"):
        os.environ.pop(key, None)


def create_session_token() -> str:
    """A fresh, cryptographically random, opaque session token --
    verification is a simple membership/expiry check against whatever
    the caller (webui_app.Api) tracks in memory for the current
    process; nothing here persists a token to disk, and a token is
    never valid across a process restart. See this module's docstring
    for why that's deliberate (threat model (a))."""
    return secrets.token_urlsafe(32)
