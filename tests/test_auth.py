import os
import tempfile
import time
from pathlib import Path

import pytest

from memory_asst import auth


@pytest.fixture(autouse=True)
def isolated_auth_dir(monkeypatch):
    """Every test gets its own throwaway ~/.memory_asst-equivalent
    directory -- never touches the real one, and never leaks state
    between tests."""
    tmpdir = Path(tempfile.mkdtemp())
    monkeypatch.setattr(auth, "AUTH_DIR", tmpdir / ".memory_asst")
    monkeypatch.setattr(auth, "AUTH_PATH", tmpdir / ".memory_asst" / "auth.json")
    yield
    # tmpdir cleanup left to the OS temp-dir sweep, same as every other
    # test in this suite that uses tempfile.mkdtemp() without an
    # explicit teardown -- not worth the extra ceremony for tests that
    # run in milliseconds.


# -- has_credentials / set_credentials / get_username -----------------------

def test_no_credentials_initially():
    assert auth.has_credentials() is False
    assert auth.get_username() is None


def test_set_credentials_creates_file_with_restricted_permissions():
    auth.set_credentials("alice", "correcthorsebattery")
    assert auth.has_credentials() is True
    assert auth.get_username() == "alice"
    assert auth.AUTH_PATH.is_file()
    if os.name != "nt":
        # chmod is only meaningfully enforced on POSIX -- see auth.py's
        # module docstring on why Windows is documented as best-effort
        # rather than asserted here.
        mode = auth.AUTH_PATH.stat().st_mode & 0o777
        assert mode == 0o600


def test_set_credentials_never_stores_plaintext_password():
    auth.set_credentials("alice", "correcthorsebattery")
    raw = auth.AUTH_PATH.read_text()
    assert "correcthorsebattery" not in raw


def test_set_credentials_overwrites_previous():
    auth.set_credentials("alice", "correcthorsebattery")
    auth.set_credentials("bob", "anothergoodpassword")
    assert auth.get_username() == "bob"
    ok, _ = auth.verify_credentials("alice", "correcthorsebattery")
    assert ok is False
    ok, _ = auth.verify_credentials("bob", "anothergoodpassword")
    assert ok is True


# -- validate_new_password ---------------------------------------------------
# Current rule set: 8-32 chars, at least one space-or-special char, at
# least one uppercase/lowercase/digit each, and must not contain the
# username as a substring (case-insensitive).

def test_validate_new_password_rejects_short():
    assert auth.validate_new_password("Short1!", "alice") != ""  # 7 chars, one under the floor


def test_validate_new_password_rejects_long():
    assert auth.validate_new_password("Aa1! " + "a" * 30, "alice") != ""  # 35 chars, over the ceiling


def test_validate_new_password_rejects_missing_space_or_special():
    assert auth.validate_new_password("Password123", "alice") != ""


def test_validate_new_password_rejects_missing_uppercase():
    assert auth.validate_new_password("password123!", "alice") != ""


def test_validate_new_password_rejects_missing_lowercase():
    assert auth.validate_new_password("PASSWORD123!", "alice") != ""


def test_validate_new_password_rejects_missing_digit():
    assert auth.validate_new_password("Password!!!", "alice") != ""


def test_validate_new_password_rejects_containing_username():
    # Substring, not just exact-equality -- "johndoe" appearing anywhere
    # inside an otherwise-valid password must still be rejected.
    assert auth.validate_new_password("JohndoeIsGreat123!", "johndoe") != ""
    # Case-insensitive too.
    assert auth.validate_new_password("JOHNDOE123!good", "johndoe") != ""


def test_validate_new_password_accepts_reasonable_password():
    assert auth.validate_new_password("Correct Horse1", "alice") == ""


# -- password_requirement_checks ---------------------------------------------
# Per-requirement breakdown that backs the Auth Setup/Change Password
# forms' live checklist (see webui_app.Api.check_password_requirements) --
# validate_new_password itself is implemented in terms of this, so these
# cases double as a check that the refactor changed nothing about
# validate_new_password's own pass/fail behavior above.

def test_password_requirement_checks_all_pass():
    checks = auth.password_requirement_checks("Correct Horse1", "alice")
    assert checks == {
        "min_length": True,
        "max_length": True,
        "has_space_or_special": True,
        "has_upper": True,
        "has_lower": True,
        "has_digit": True,
        "not_contains_username": True,
    }


def test_password_requirement_checks_short_password():
    checks = auth.password_requirement_checks("Sh1 rt", "alice")
    assert checks["min_length"] is False


def test_password_requirement_checks_long_password():
    checks = auth.password_requirement_checks("Aa1! " + "a" * 30, "alice")
    assert checks["max_length"] is False


def test_password_requirement_checks_missing_space_or_special():
    checks = auth.password_requirement_checks("Password123", "alice")
    assert checks["has_space_or_special"] is False


def test_password_requirement_checks_missing_upper():
    checks = auth.password_requirement_checks("password123!", "alice")
    assert checks["has_upper"] is False


def test_password_requirement_checks_missing_lower():
    checks = auth.password_requirement_checks("PASSWORD123!", "alice")
    assert checks["has_lower"] is False


def test_password_requirement_checks_missing_digit():
    checks = auth.password_requirement_checks("Password!!!", "alice")
    assert checks["has_digit"] is False


def test_password_requirement_checks_contains_username():
    checks = auth.password_requirement_checks("JohndoeIsGreat123!", "johndoe")
    assert checks["not_contains_username"] is False


def test_password_requirement_checks_empty_password_reads_as_unmet():
    # An untouched/empty password must show NO green checkmarks at all
    # -- confirmed as a real, live bug (reported directly): max_length
    # (0 <= 32) and not_contains_username ("alice" can't be a
    # substring of "") were both vacuously true for an empty string,
    # so a person who'd only just focused a blank password field saw
    # some requirements already showing met before typing anything.
    # Every requirement now reads as unmet for a blank password,
    # unconditionally, regardless of what would otherwise be
    # vacuously true about an empty string.
    checks = auth.password_requirement_checks("", "alice")
    assert checks == {
        "min_length": False,
        "max_length": False,
        "has_space_or_special": False,
        "has_upper": False,
        "has_lower": False,
        "has_digit": False,
        "not_contains_username": False,
    }


def test_password_requirement_checks_empty_username_trivially_satisfies_contains_check():
    # Only meaningful for a NON-empty password -- an empty password is
    # covered separately above, where every requirement (including
    # this one) must read as unmet regardless of username.
    checks = auth.password_requirement_checks("Short1!", "")
    assert checks["not_contains_username"] is True


# -- username_requirement_checks / validate_new_username ----------------------

def test_username_requirement_checks_all_pass():
    checks = auth.username_requirement_checks("john.doe_2")
    assert checks == {
        "length": True,
        "valid_chars": True,
        "starts_with_letter": True,
        "ends_with_letter_or_number": True,
        "no_consecutive_separators": True,
    }


def test_validate_new_username_rejects_too_short():
    assert auth.validate_new_username("ab") != ""


def test_validate_new_username_rejects_too_long():
    assert auth.validate_new_username("a" * 31) != ""


def test_validate_new_username_rejects_uppercase():
    assert auth.validate_new_username("JohnDoe") != ""


def test_validate_new_username_rejects_starting_with_digit():
    assert auth.validate_new_username("1johndoe") != ""


def test_validate_new_username_rejects_starting_with_separator():
    assert auth.validate_new_username(".johndoe") != ""


def test_validate_new_username_rejects_ending_with_separator():
    assert auth.validate_new_username("johndoe_") != ""
    assert auth.validate_new_username("johndoe.") != ""


@pytest.mark.parametrize("bad", ["john..doe", "john__doe", "john._doe", "john_.doe"])
def test_validate_new_username_rejects_consecutive_separators(bad):
    assert auth.validate_new_username(bad) != ""


def test_validate_new_username_accepts_valid_username():
    assert auth.validate_new_username("john.doe_2") == ""


def test_username_requirement_checks_empty_reads_as_length_failure_first():
    checks = auth.username_requirement_checks("")
    assert checks["length"] is False
    assert checks["valid_chars"] is False
    assert checks["starts_with_letter"] is False
    assert checks["ends_with_letter_or_number"] is False
    assert checks["no_consecutive_separators"] is False


# -- verify_credentials -------------------------------------------------------

def test_verify_correct_credentials():
    auth.set_credentials("alice", "correcthorsebattery")
    ok, error = auth.verify_credentials("alice", "correcthorsebattery")
    assert ok is True
    assert error == ""


def test_verify_wrong_password():
    auth.set_credentials("alice", "correcthorsebattery")
    ok, error = auth.verify_credentials("alice", "wrongpassword1")
    assert ok is False
    assert error != ""


def test_verify_wrong_username():
    auth.set_credentials("alice", "correcthorsebattery")
    ok, error = auth.verify_credentials("someoneelse", "correcthorsebattery")
    assert ok is False


def test_verify_wrong_username_and_wrong_password_give_identical_error():
    """The error message must not reveal *which* of username/password
    was wrong -- see verify_credentials' own docstring on why."""
    auth.set_credentials("alice", "correcthorsebattery")
    _, error_wrong_user = auth.verify_credentials("bob", "correcthorsebattery")
    _, error_wrong_pass = auth.verify_credentials("alice", "wrongpassword1")
    assert error_wrong_user == error_wrong_pass


def test_verify_credentials_before_any_are_set():
    ok, error = auth.verify_credentials("alice", "whatever123")
    assert ok is False
    assert error != ""


def test_verify_credentials_username_case_insensitive():
    auth.set_credentials("Alice", "correcthorsebattery")
    ok, _ = auth.verify_credentials("alice", "correcthorsebattery")
    assert ok is True
    ok, _ = auth.verify_credentials("ALICE", "correcthorsebattery")
    assert ok is True


def test_successful_login_clears_prior_failed_attempts():
    auth.set_credentials("alice", "correcthorsebattery")
    auth.verify_credentials("alice", "wrong1")
    auth.verify_credentials("alice", "wrong2")
    ok, _ = auth.verify_credentials("alice", "correcthorsebattery")
    assert ok is True
    locked, remaining = auth.get_lockout_status("alice")
    assert locked is False
    assert remaining == 0


# -- lockout ------------------------------------------------------------------

def test_lockout_after_threshold_failed_attempts():
    auth.set_credentials("alice", "correcthorsebattery")
    for _ in range(auth._LOCKOUT_THRESHOLD):
        auth.verify_credentials("alice", "wrongpassword1")
    locked, remaining = auth.get_lockout_status("alice")
    assert locked is True
    assert remaining > 0


def test_not_locked_out_below_threshold():
    auth.set_credentials("alice", "correcthorsebattery")
    for _ in range(auth._LOCKOUT_THRESHOLD - 1):
        auth.verify_credentials("alice", "wrongpassword1")
    locked, _ = auth.get_lockout_status("alice")
    assert locked is False


def test_correct_password_rejected_while_locked_out():
    """A lockout must actually block the correct password too, not
    just wrong ones -- otherwise it isn't a real lockout, just a
    slightly slower way to keep guessing."""
    auth.set_credentials("alice", "correcthorsebattery")
    for _ in range(auth._LOCKOUT_THRESHOLD):
        auth.verify_credentials("alice", "wrongpassword1")
    ok, error = auth.verify_credentials("alice", "correcthorsebattery")
    assert ok is False
    assert "Too many failed attempts" in error


def test_lockout_is_per_username_not_global():
    """Only tracked if the attempted username matches the actual
    configured one -- see _record_failed_attempt's own docstring on
    why (closing off a denial-of-service angle where an attacker locks
    out the real account by guessing usernames)."""
    auth.set_credentials("alice", "correcthorsebattery")
    for _ in range(auth._LOCKOUT_THRESHOLD + 2):
        auth.verify_credentials("someoneelse", "wrongpassword1")
    locked, _ = auth.get_lockout_status("alice")
    assert locked is False
    ok, _ = auth.verify_credentials("alice", "correcthorsebattery")
    assert ok is True


def test_lockout_persists_across_reload():
    """Persisted (not just in-memory), specifically so restarting the
    process can't be used to bypass it -- see this module's docstring."""
    auth.set_credentials("alice", "correcthorsebattery")
    for _ in range(auth._LOCKOUT_THRESHOLD):
        auth.verify_credentials("alice", "wrongpassword1")
    # Simulate a fresh process: nothing in auth.py holds lockout state
    # in a module-level variable, so re-reading straight from disk
    # (get_lockout_status always does this -- no separate "reload"
    # call exists or is needed) must still reflect it.
    locked, remaining = auth.get_lockout_status("alice")
    assert locked is True
    assert remaining > 0


def test_lockout_escalates_with_repeated_offenses():
    """get_lockout_status's own escalation math -- tested by directly
    setting the stored attempt count rather than driving it through
    real verify_credentials calls, since a real failed attempt at
    tier 1's count immediately re-locks the account for tier 1's own
    cooldown, which would then block every subsequent scripted attempt
    in a tight test loop before the count ever reached tier 2 (exactly
    the intended real-world behavior -- it just isn't a practical way
    to *drive* a test up to a higher tier without waiting out each
    cooldown for real)."""
    auth.set_credentials("alice", "correcthorsebattery")

    data = auth._load_raw()
    data["failed_attempts"] = auth._LOCKOUT_TIERS[0][0]
    data["last_failed_at"] = time.time()
    auth._save_raw(data)
    _, remaining_tier1 = auth.get_lockout_status("alice")

    data["failed_attempts"] = auth._LOCKOUT_TIERS[1][0]
    data["last_failed_at"] = time.time()
    auth._save_raw(data)
    _, remaining_tier2 = auth.get_lockout_status("alice")

    assert remaining_tier2 > remaining_tier1


def test_changing_password_clears_lockout():
    auth.set_credentials("alice", "correcthorsebattery")
    for _ in range(auth._LOCKOUT_THRESHOLD):
        auth.verify_credentials("alice", "wrongpassword1")
    locked, _ = auth.get_lockout_status("alice")
    assert locked is True

    auth.set_credentials("alice", "brandnewpassword1")
    locked, _ = auth.get_lockout_status("alice")
    assert locked is False


# -- reject_env_credentials -----------------------------------------------------
# Reported request: no more env-var credential provisioning at all -- every
# install goes through the in-app setup screen, for maximum security. These
# replace the old bootstrap_from_env tests with the opposite behavior.

def test_reject_env_credentials_strips_username_var(monkeypatch):
    monkeypatch.setenv("MEMORY_ASST_USERNAME", "envuser")
    monkeypatch.setenv("MEMORY_ASST_PASSWORD", "correcthorsebattery")
    auth.reject_env_credentials()
    assert "MEMORY_ASST_USERNAME" not in os.environ
    assert "MEMORY_ASST_PASSWORD" not in os.environ


def test_reject_env_credentials_does_not_seed_any_credentials(monkeypatch):
    monkeypatch.setenv("MEMORY_ASST_USERNAME", "envuser")
    monkeypatch.setenv("MEMORY_ASST_PASSWORD", "correcthorsebattery")
    auth.reject_env_credentials()
    assert auth.has_credentials() is False


def test_reject_env_credentials_safe_when_neither_var_set(monkeypatch):
    monkeypatch.delenv("MEMORY_ASST_USERNAME", raising=False)
    monkeypatch.delenv("MEMORY_ASST_PASSWORD", raising=False)
    auth.reject_env_credentials()  # must not raise
    assert auth.has_credentials() is False


def test_reject_env_credentials_safe_when_only_one_var_set(monkeypatch):
    monkeypatch.setenv("MEMORY_ASST_USERNAME", "envuser")
    monkeypatch.delenv("MEMORY_ASST_PASSWORD", raising=False)
    auth.reject_env_credentials()
    assert "MEMORY_ASST_USERNAME" not in os.environ
    assert auth.has_credentials() is False


def test_reject_env_credentials_does_not_touch_existing_real_credentials(monkeypatch):
    """Confirms this only ever strips the environment variables --
    real, already-set-up credentials (via the setup screen) are
    completely unaffected regardless of what env vars are present."""
    auth.set_credentials("alice", "correcthorsebattery")
    monkeypatch.setenv("MEMORY_ASST_USERNAME", "envuser")
    monkeypatch.setenv("MEMORY_ASST_PASSWORD", "differentpassword1")
    auth.reject_env_credentials()
    assert auth.get_username() == "alice"


# -- session tokens ------------------------------------------------------------

def test_create_session_token_is_random_and_long_enough():
    t1 = auth.create_session_token()
    t2 = auth.create_session_token()
    assert t1 != t2
    assert len(t1) >= 32


# -- delete_credentials -----------------------------------------------------

def test_delete_credentials_removes_auth_file():
    auth.set_credentials("testuser", "a-strong-enough-password-123")
    assert auth.has_credentials() is True
    result = auth.delete_credentials()
    assert result is True
    assert auth.has_credentials() is False
    assert auth.get_username() is None


def test_delete_credentials_safe_when_nothing_exists():
    assert auth.has_credentials() is False
    result = auth.delete_credentials()  # must not raise
    assert result is True


def test_delete_credentials_then_set_credentials_works_normally():
    """Confirms the app can genuinely start fresh afterward -- not
    left in some broken intermediate state."""
    auth.set_credentials("olduser", "a-strong-enough-password-123")
    auth.delete_credentials()
    auth.set_credentials("newuser", "another-strong-password-456")
    assert auth.has_credentials() is True
    assert auth.get_username() == "newuser"


# -- is_auto_login_enabled / set_auto_login_enabled -------------------------

def test_auto_login_defaults_to_disabled():
    assert auth.is_auto_login_enabled() is False


def test_set_auto_login_enabled_persists():
    auth.set_credentials("testuser", "a-strong-enough-password-123")
    auth.set_auto_login_enabled(True)
    assert auth.is_auto_login_enabled() is True
    auth.set_auto_login_enabled(False)
    assert auth.is_auto_login_enabled() is False


def test_auto_login_preference_survives_password_change():
    auth.set_credentials("testuser", "a-strong-enough-password-123")
    auth.set_auto_login_enabled(True)
    auth.set_credentials("testuser", "another-strong-password-456")
    assert auth.is_auto_login_enabled() is True


def test_auto_login_preference_cleared_by_delete_credentials():
    auth.set_credentials("testuser", "a-strong-enough-password-123")
    auth.set_auto_login_enabled(True)
    auth.delete_credentials()
    assert auth.is_auto_login_enabled() is False
