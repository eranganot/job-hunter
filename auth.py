"""
auth.py — Authentication helpers for Job Hunter
"""
import hashlib
import hmac
import secrets

import os

import crypto
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie

# Route this module's print() calls through the logging module: timestamps,
# levels, the module name, and the request id of the request in flight.
import log as _log
print = _log.make_print(__name__)  # noqa: A001 - see log.py


# ── Session lifetime ─────────────────────────────────────────────────────────
#
# Sliding, not fixed: a session that is being used is extended, and one that is
# not dies on its own. 30 fixed days meant an abandoned laptop stayed signed in
# for a month; 14 sliding days means an idle session dies in two weeks while an
# active user is never signed out.
#
# The window is only rewritten once it is more than SESSION_REFRESH_AFTER old,
# so an extension costs one UPDATE a day per user rather than one per request.
SESSION_DAYS = int(os.environ.get("JH_SESSION_DAYS", 14))
SESSION_REFRESH_AFTER = int(os.environ.get("JH_SESSION_REFRESH_AFTER_HOURS", 24))

# The format the database compares against.
#
# THIS IS NOT COSMETIC. expires_date used to be written by datetime.now()
# .isoformat(), which produces "2026-10-15T05:48:31.558130" - a "T" separator,
# local time, and microseconds - while every comparison in this file is against
# SQL's datetime('now'), which produces "2026-09-15 05:48:31" - a space, and
# UTC. The comparison is lexicographic on TEXT, and "T" (0x54) sorts after
# " " (0x20), so on the expiry date itself an expired token compared GREATER
# than the current time and was accepted for the rest of that day. Proven by
# observation on 2026-09-15: a token that expired an hour ago was returned by
# the live query. Same format, same clock, or the check does not check.
_SQL_TIME = "%Y-%m-%d %H:%M:%S"


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _stamp(dt) -> str:
    return dt.strftime(_SQL_TIME)


# Injected by app.py
_get_db     = None
_admin_email = ""   # email of the admin user (set from config.json)


def set_db_getter(fn):
    global _get_db
    _get_db = fn


def set_admin_email(email: str):
    global _admin_email
    _admin_email = email.strip().lower()


# ── New-account hook ──────────────────────────────────────────────────────────
# Every account is created in this module (create_user, find_or_create_google_user),
# so the admin's new-user alert fires HERE, after the commit, for every signup path
# - not in each route. 2026-11-11: the alert lived only in the /register route, so
# Google signups never sent one (tests/test_signup_admin_alert.py pins every path).
_user_created_hooks = []


def on_user_created(fn):
    """Register fn(user_id=, email=, name=, provider=) to run after a new account commits."""
    _user_created_hooks.append(fn)
    return fn


def _fire_user_created(user_id, email, name, provider):
    for fn in list(_user_created_hooks):
        try:
            fn(user_id=user_id, email=email, name=name, provider=provider)
        except Exception as e:   # a failed alert must never fail the signup
            print("[admin-notify] ERROR new-user hook failed for user %s: %s" % (user_id, e))


# ── Disabled accounts come back on sign-in (owner, 2026-12-13) ──────────────────
# An early user (Shay) whose account had been disabled signed in with Google:
# the sign-in "worked", the session was refused on the next request, and he was
# back on the landing page with no word; his reset email was never sent. The
# owner's rule: a returning person who proves the account is theirs (right
# password, Google, or a reset link) switches it back on, and the owner hears
# about it. Accounts on the reserved .test domain (test account, probes, E2E)
# stay off - they are switched off on purpose and are not people.
_user_reactivated_hooks = []


def on_user_reactivated(fn):
    """Register fn(user_id=, email=, name=, how=) to run after a disabled account is switched on."""
    _user_reactivated_hooks.append(fn)
    return fn


def _fire_user_reactivated(user_id, email, name, how):
    for fn in list(_user_reactivated_hooks):
        try:
            fn(user_id=user_id, email=email, name=name, how=how)
        except Exception as e:   # a failed alert must never fail the sign-in
            print("[admin-notify] ERROR reactivation hook failed for user %s: %s" % (user_id, e))


def may_reactivate(email) -> bool:
    import testaccount
    return not testaccount.is_test_address(email)


def _usable(conn, row, how):
    """The account as a dict if it may be used now, switching a disabled one back on
    (and telling the owner); None if it must stay off."""
    if row is None:
        return None
    row = dict(row)
    if row.get("is_active", 1):
        return row
    if not may_reactivate(row.get("email")):
        return None
    conn.execute("UPDATE users SET is_active=1 WHERE id=? AND is_active=0", (row["id"],))
    conn.commit()
    row["is_active"] = 1
    print("[account] user %s was disabled - switched back on (%s)" % (row["id"], how))
    _fire_user_reactivated(row["id"], row.get("email"), row.get("name"), how)
    return row


def reactivate(user_id: int, how: str) -> bool:
    """Switch a disabled account back on after it proved itself some other way
    (a used reset link). True if it was off and is now on."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        was_off = bool(row) and not row["is_active"]
        got = _usable(conn, row, how)
        return bool(was_off and got)
    finally:
        conn.close()


# ── Sign-up brake (2026-11-24, launch item C5) ──────────────────────────────────
# JH_SIGNUPS=paused stops new accounts; JH_SIGNUP_DAILY_CAP=N (0 = no cap) stops
# them once N accounts were made today (UTC). Existing users always sign in, the
# admin email always gets in, and a turned-away person lands on the waitlist.
SIGNUP_WAITLIST_MESSAGE = ("Noa is at capacity right now, so new sign-ups are paused for a short while. "
                           "We saved your email and will write to you as soon as a place opens.")


def signup_settings():
    mode = (os.environ.get("JH_SIGNUPS", "open") or "open").strip().lower()
    try:
        cap = max(0, int(os.environ.get("JH_SIGNUP_DAILY_CAP", "0") or 0))
    except ValueError:
        cap = 0
    return ("paused" if mode == "paused" else "open"), cap


def signups_today(conn) -> int:
    day = datetime.now().date().isoformat()
    row = conn.execute("SELECT COUNT(*) FROM users WHERE role != 'admin' AND created_date >= ?", (day,)).fetchone()
    return int(row[0] or 0)


def _signup_blocked(conn, email):
    """The reason a new account may not be made now ('paused' / 'cap'), else None."""
    if _admin_email and email == _admin_email:
        return None
    mode, cap = signup_settings()
    if mode == "paused":
        return "paused"
    if cap and signups_today(conn) >= cap:
        return "cap"
    return None


def _to_waitlist(conn, email, name, provider, reason):
    try:
        conn.execute("INSERT OR IGNORE INTO signup_waitlist (email, name, provider, reason, created_at) "
                     "VALUES (?,?,?,?,?)", (email, (name or "").strip(), provider, reason, _stamp(_utc_now())))
        conn.commit()
    except Exception as e:   # the waitlist is a courtesy; never turn it into a crash
        print("[signup-brake] ERROR could not save %s to the waitlist: %s" % (email, e))
    print("[signup-brake] new account refused (%s); %s added to the waitlist" % (reason, email))


def waitlist_count(conn) -> int:
    try:
        return int(conn.execute("SELECT COUNT(*) FROM signup_waitlist").fetchone()[0] or 0)
    except Exception as e:
        print("[signup-brake] ERROR could not count the waitlist: %s" % e)
        return 0


# ── Password ──────────────────────────────────────────────────────────────────

def hash_password(password: str, salt: str = None):
    if salt is None:
        salt = secrets.token_hex(32)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 260_000)
    return dk.hex(), salt


def verify_password(password: str, stored_hash: str, salt: str) -> bool:
    computed, _ = hash_password(password, salt)
    return hmac.compare_digest(computed, stored_hash)


# ── Users ─────────────────────────────────────────────────────────────────────

def _start_promotion(conn, user_id, role):
    """Every new account joins on the Beta plan (plans.py, 2026-11-09). Admin is
    a role and never needs a plan. A failure here must not fail the signup: the
    account is created on Free and the error is logged loudly."""
    if role == "admin":
        return
    try:
        import entitlements
        entitlements.start_new_user_plan(conn, user_id)
    except Exception as e:
        print("[plans] ERROR could not put new user %s on the Beta plan: %s" % (user_id, e))


# Every new account searches daily (8 Dec 2026). It was "weekly" for everyone but
# the admin, from before plans existed; Beta includes a daily search and the landing
# page promises one, but setup keeps the stored value, so new users were searched on
# Tuesdays only. The plan still decides: the scheduler runs a Free account weekly
# whatever is stored here (app._plan_search_schedule).
DEFAULT_SEARCH_FREQUENCY = "daily"
# Noa's daily letter reaches a new account by email (9 Dec 2026). The default was
# 'none', so the letter went only to web push - which 5 of ~100 users ever turned
# on - and the morning search ended in silence for everyone else. With no
# notification address set, the letter goes to the sign-up address
# (app._email_target); user_profiles.email_address stays the applicant email the
# CV fills. Settings -> Notifications changes or turns it off.
DEFAULT_NOTIFICATION_CHANNEL = "email"


def create_user(name: str, email: str, password: str):
    """Returns (user_id, error_message). error_message is None on success."""
    normalized_email = email.strip().lower()
    # The admin email (from config) gets the 'admin' role
    role               = "admin" if (_admin_email and normalized_email == _admin_email) else "user"

    conn = _get_db()
    try:
        _blocked = _signup_blocked(conn, normalized_email)
        if _blocked:
            if conn.execute("SELECT 1 FROM users WHERE email=?", (normalized_email,)).fetchone():
                return None, "An account with that email already exists."
            _to_waitlist(conn, normalized_email, name, "password", _blocked)
            return None, SIGNUP_WAITLIST_MESSAGE
        pw_hash, salt = hash_password(password)
        conn.execute(
            "INSERT INTO users (name, email, password_hash, salt, created_date, role) VALUES (?,?,?,?,?,?)",
            (name.strip(), normalized_email, pw_hash, salt, datetime.now().isoformat(), role)
        )
        user_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO user_profiles (user_id, schedule_frequency, notification_channel) VALUES (?,?,?)",
            (user_id, DEFAULT_SEARCH_FREQUENCY, DEFAULT_NOTIFICATION_CHANNEL)
        )
        _start_promotion(conn, user_id, role)
        conn.commit()
        _fire_user_created(user_id, normalized_email, name.strip(), "password")
        return user_id, None
    except Exception as e:
        # Never show the database's text: on Postgres a duplicate email read
        # 'duplicate key value violates unique constraint "users_email_key"
        # DETAIL: Key (email)=(...)' on the sign-up page (test week, 2026-11-25) -
        # the check matched SQLite's "UNIQUE" only.
        if "unique" in str(e).lower() or "duplicate key" in str(e).lower():
            return None, "An account with that email already exists."
        print("[auth] ERROR sign-up failed: %s" % e)
        return None, "Something went wrong creating your account. Please try again."
    finally:
        conn.close()


def authenticate(email: str, password: str):
    """Returns (user_dict, error_message)."""
    conn = _get_db()
    try:
        user = conn.execute(
            "SELECT * FROM users WHERE email=?",
            (email.strip().lower(),)
        ).fetchone()
        if not user:
            return None, "Invalid email or password."
        if not verify_password(password, user["password_hash"], user["salt"]):
            return None, "Invalid email or password."
        # Right password on a disabled account: it comes back (2026-12-13).
        user = _usable(conn, user, "password")
        if not user:
            return None, "Invalid email or password."
        return user, None
    finally:
        conn.close()


def change_password(user_id: int, current_pw: str, new_pw: str, keep_token: str = ""):
    conn = _get_db()
    try:
        user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        conn.close()
        if not user:
            return "User not found."
        if not verify_password(current_pw, user["password_hash"], user["salt"]):
            return "Current password is incorrect."
        pw_hash, salt = hash_password(new_pw)
        conn2 = _get_db()
        try:
            conn2.execute(
                "UPDATE users SET password_hash=?, salt=? WHERE id=?",
                (pw_hash, salt, user_id)
            )
            conn2.commit()
            conn2.close()
            # Every other session for this user dies with the old password. `keep_token`
            # is the one making the change, so the user is not signed out of the tab
            # they are typing in.
            revoked = delete_sessions_for_user(user_id, keep_token)
            if revoked:
                print("[auth] password change for user %s revoked %s other session(s)"
                      % (user_id, revoked))
            return None
        finally:
            conn2.close()
    finally:
        conn.close()


# ── Email verification and password reset (Step 5, 2026-11-09) ──────────────
#
# Tokens are random, single-use and expiring; only their SHA-256 is stored, so a
# leaked database row cannot be turned into a working link.

VERIFY_TTL_S = 48 * 3600
RESET_TTL_S = 3600


def _token_hash(raw: str) -> str:
    import hashlib
    return hashlib.sha256((raw or "").encode()).hexdigest()


def issue_token(user_id: int, purpose: str, ttl_s: int) -> str:
    """A new link token; earlier unused ones for the same purpose stop working."""
    raw = secrets.token_urlsafe(32)
    now = _utc_now()
    conn = _get_db()
    try:
        conn.execute("UPDATE auth_tokens SET used_at=? WHERE user_id=? AND purpose=? AND used_at IS NULL",
                     (_stamp(now), user_id, purpose))
        conn.execute("INSERT INTO auth_tokens (user_id, purpose, token_hash, created_at, expires_at) "
                     "VALUES (?,?,?,?,?)",
                     (user_id, purpose, _token_hash(raw), _stamp(now), _stamp(now + timedelta(seconds=ttl_s))))
        conn.commit()
    finally:
        conn.close()
    return raw


def peek_token(raw: str, purpose: str):
    """user_id if the link is still good, without using it up (for showing the form)."""
    conn = _get_db()
    try:
        r = conn.execute("SELECT user_id FROM auth_tokens WHERE token_hash=? AND purpose=? AND used_at IS NULL "
                         "AND expires_at > ?", (_token_hash(raw), purpose, _stamp(_utc_now()))).fetchone()
        return r["user_id"] if r else None
    finally:
        conn.close()


def use_token(raw: str, purpose: str):
    """user_id, consuming the token - exactly once, even with two clicks at the same moment."""
    if not raw:
        return None
    h, now = _token_hash(raw), _stamp(_utc_now())
    conn = _get_db()
    try:
        cur = conn.execute("UPDATE auth_tokens SET used_at=? WHERE token_hash=? AND purpose=? "
                           "AND used_at IS NULL AND expires_at > ?", (now, h, purpose, now))
        conn.commit()
        if cur.rowcount != 1:
            return None
        r = conn.execute("SELECT user_id FROM auth_tokens WHERE token_hash=?", (h,)).fetchone()
        return r["user_id"] if r else None
    finally:
        conn.close()


def mark_email_verified(user_id: int):
    conn = _get_db()
    try:
        conn.execute("UPDATE users SET email_verified_at=COALESCE(email_verified_at, ?) WHERE id=?",
                     (_stamp(_utc_now()), user_id))
        conn.commit()
    finally:
        conn.close()


def is_email_verified(user_id: int) -> bool:
    conn = _get_db()
    try:
        r = conn.execute("SELECT email_verified_at FROM users WHERE id=?", (user_id,)).fetchone()
        return bool(r and r["email_verified_at"])
    finally:
        conn.close()


def reset_password(user_id: int, new_pw: str) -> int:
    """Set a new password from a reset link: every session ends (whoever had the
    old password is signed out), and the address is proven - the link reached it."""
    pw_hash, salt = hash_password(new_pw)
    conn = _get_db()
    try:
        conn.execute("UPDATE users SET password_hash=?, salt=? WHERE id=?", (pw_hash, salt, user_id))
        conn.commit()
    finally:
        conn.close()
    mark_email_verified(user_id)
    return delete_sessions_for_user(user_id, "")


# ── Sessions ──────────────────────────────────────────────────────────────────

def create_session(user_id: int) -> str:
    # Signing in cancels a pending account deletion (Step 6): the request
    # promised "sign in within 14 days to keep your account".
    try:
        import accountdata
        _c = _get_db()
        try:
            if accountdata.cancel_deletion(_c, user_id):
                print("[account] user %s signed in - pending deletion cancelled" % user_id)
        finally:
            _c.close()
    except Exception as e:
        print("[account] ERROR could not check pending deletion for user %s: %s" % (user_id, e))
    token = secrets.token_urlsafe(48)
    expires = _stamp(_utc_now() + timedelta(days=SESSION_DAYS))
    conn = _get_db()
    try:
        conn.execute(
            "INSERT INTO sessions (token, user_id, expires_date) VALUES (?,?,?)",
            (token, user_id, expires)
        )
        conn.commit()
        conn.close()
        return token
    finally:
        conn.close()


def _slide_if_stale(token: str, current_expires) -> bool:
    """Extend a session that is being used. Returns True if it was rewritten.

    Rate-limited by SESSION_REFRESH_AFTER so a busy page does not turn every
    request into a write - the point is to keep an active session alive, not to
    record the exact moment it was last used.
    """
    full = timedelta(days=SESSION_DAYS)
    try:
        current = datetime.strptime(str(current_expires)[:19], _SQL_TIME)
    except (ValueError, TypeError):
        # Unparseable, which includes every row written in the old "T" format.
        # Rewriting it is the right answer: a window nobody can read is a window
        # nobody can enforce.
        current = _utc_now()
    if (full - (current - _utc_now())) < timedelta(hours=SESSION_REFRESH_AFTER):
        return False
    conn = _get_db()
    try:
        conn.execute("UPDATE sessions SET expires_date=? WHERE token=?",
                     (_stamp(_utc_now() + full), token))
        conn.commit()
        return True
    finally:
        conn.close()


def touch_session(token: str) -> bool:
    """Explicit form of the slide, for callers outside the session lookup."""
    if not token:
        return False
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT expires_date FROM sessions WHERE token=?", (token,)).fetchone()
    finally:
        conn.close()
    return _slide_if_stale(token, row["expires_date"]) if row else False


def delete_sessions_for_user(user_id: int, keep_token: str = "") -> int:
    """Sign a user out everywhere, optionally keeping the session doing it.

    Called when the password changes. Without it, changing your password - the
    one thing a user does when they think someone else is in their account -
    left the intruder signed in for the rest of the session's life.
    """
    conn = _get_db()
    try:
        if keep_token:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=? AND token<>?",
                               (user_id, keep_token))
        else:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()
        return cur.rowcount or 0
    finally:
        conn.close()


def get_session_user(token: str):
    """Returns user dict (with profile) or None."""
    if not token:
        return None
    conn = _get_db()
    try:
        row = conn.execute("""
        SELECT u.id, u.name, u.email, u.created_date, u.role, u.plan,
               u.plan_until, u.plan_after, u.plan_source, u.delete_after, u.auth_provider,
               p.cv_path, p.cv_analyzed, p.cv_summary,
               p.cv_filename, p.cv_uploaded_date, p.cv_optimizer_date,
               p.job_titles, p.keywords, p.locations, p.job_types, p.work_setups,
               p.salary_min, p.salary_max, p.experience_years, p.seniority,
               p.linkedin_url, p.phone,
               p.sponsorship_local, p.sponsorship_abroad,
               p.notification_channel,
               p.telegram_token, p.telegram_chat_id,
               p.twilio_account_sid, p.twilio_auth_token, p.whatsapp_number,
               p.email_address,
               p.schedule_frequency, p.search_hour, p.search_day_of_week,
               p.apply_hour, p.apply_day_of_week, p.onboarding_complete,
               p.onboarding_dismissed,
               p.auto_apply_enabled, p.weekdays_only
               , s.expires_date AS _session_expires
        FROM sessions s
        JOIN users u ON u.id = s.user_id
        LEFT JOIN user_profiles p ON p.user_id = u.id
        WHERE s.token=? AND s.expires_date > datetime('now') AND u.is_active=1
    """, (token,)).fetchone()
        conn.close()
        if row is None:
            return None
        row = dict(row)
        # Slide the window using the value this query already read, rather than
        # spending a second round trip per request on it.
        _slide_if_stale(token, row.pop("_session_expires", None))
        # The profile this returns is what /api/me hands the browser, so the
        # credentials have to be readable here or the settings page shows
        # ciphertext in the input boxes.
        return crypto.decrypt_row(row)
    finally:
        conn.close()


def delete_session(token: str):
    conn = _get_db()
    try:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
        conn.commit()
        conn.close()
    finally:
        conn.close()


def cleanup_expired_sessions() -> int:
    """Delete sessions past their expiry. Returns the number removed."""
    conn = _get_db()
    try:
        cur = conn.execute("DELETE FROM sessions WHERE expires_date <= datetime('now')")
        conn.commit()
        return cur.rowcount or 0
    finally:
        conn.close()


def update_profile(user_id: int, **kwargs):
    if not kwargs:
        return
    # Every credential write in the app goes through here, so this is the one
    # place encryption has to happen. Non-secret fields pass through untouched.
    kwargs = crypto.encrypt_fields(kwargs)
    conn = _get_db()
    try:
        sets = ", ".join(f"{k}=?" for k in kwargs)
        vals = list(kwargs.values()) + [user_id]
        conn.execute(f"UPDATE user_profiles SET {sets} WHERE user_id=?", vals)
        conn.commit()
        conn.close()
    finally:
        conn.close()


def update_user(user_id: int, **kwargs):
    if not kwargs:
        return
    conn = _get_db()
    try:
        sets = ", ".join(f"{k}=?" for k in kwargs)
        vals = list(kwargs.values()) + [user_id]
        conn.execute(f"UPDATE users SET {sets} WHERE id=?", vals)
        conn.commit()
        conn.close()
    finally:
        conn.close()


# ── Cookie helpers ────────────────────────────────────────────────────────────

def get_token_from_request(headers) -> str:
    cookie_str = headers.get("Cookie", "")
    cookies = SimpleCookie()
    cookies.load(cookie_str)
    return cookies["session"].value if "session" in cookies else ""


def make_session_cookie(token: str) -> str:
    max_age = 30 * 24 * 3600
    return f"session={token}; Path=/; HttpOnly; Secure; Max-Age={max_age}; SameSite=Lax"


def clear_session_cookie() -> str:
    return "session=; Path=/; HttpOnly; Secure; Max-Age=0; SameSite=Lax"


# ── Google Sign-In (OAuth) ────────────────────────────────────

def find_or_create_google_user(google_sub: str, email: str, name: str = "", avatar_url: str = ""):
    """Resolve a Google identity to a local user.

    Returns (user_dict, is_new, error_message).
      1. Match by google_sub  -> existing linked account.
      2. Match by email       -> link Google onto the existing (password) account.
      3. Otherwise            -> create a new Google-backed user + profile row.
    Only Google-verified emails should reach this function (caller enforces).
    """
    normalized_email = (email or "").strip().lower()
    if not google_sub or not normalized_email:
        return None, False, "Missing Google account details."

    conn = _get_db()
    try:
        # 1. Already linked by Google subject id
        # Disabled accounts are found too and switched back on (2026-12-13): skipping
        # them fell through to "create", hit the unique email, and the race branch
        # below handed back the disabled account as a success - a session that was
        # refused on the next request.
        row = conn.execute(
            "SELECT * FROM users WHERE google_sub=?", (google_sub,)
        ).fetchone()
        if row:
            row = _usable(conn, row, "google")
            if not row:
                return None, False, "This account can't be used."
            return row, False, None

        # 2. Existing account with the same verified email -> link it
        row = conn.execute(
            "SELECT * FROM users WHERE email=?", (normalized_email,)
        ).fetchone()
        if row:
            if not _usable(conn, row, "google"):
                return None, False, "This account can't be used."
            conn.execute(
                "UPDATE users SET google_sub=?, avatar_url=COALESCE(NULLIF(?,''), avatar_url), "
                "email_verified_at=COALESCE(email_verified_at, ?) WHERE id=?",
                (google_sub, avatar_url or "", _stamp(_utc_now()), row["id"])
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
            return dict(updated), False, None

        # 3. Brand-new user. Admin email (from config) gets the admin role.
        _blocked = _signup_blocked(conn, normalized_email)
        if _blocked:
            _to_waitlist(conn, normalized_email, name, "google", _blocked)
            return None, False, SIGNUP_WAITLIST_MESSAGE
        role              = "admin" if (_admin_email and normalized_email == _admin_email) else "user"
        # Google users have no password; store a random unusable hash so the
        # NOT NULL columns are satisfied and password login can never succeed.
        pw_hash, salt = hash_password(secrets.token_urlsafe(32))
        display_name = (name or normalized_email.split("@")[0]).strip()
        conn.execute(
            "INSERT INTO users (name, email, password_hash, salt, created_date, role, "
            "google_sub, auth_provider, avatar_url, email_verified_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (display_name, normalized_email, pw_hash, salt, datetime.now().isoformat(),
             role, google_sub, "google", avatar_url or "", _stamp(_utc_now()))
        )
        user_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO user_profiles (user_id, schedule_frequency, notification_channel) VALUES (?,?,?)",
            (user_id, DEFAULT_SEARCH_FREQUENCY, DEFAULT_NOTIFICATION_CHANNEL)
        )
        _start_promotion(conn, user_id, role)
        conn.commit()
        created = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        _fire_user_created(user_id, normalized_email, display_name, "google")
        return dict(created), True, None
    except Exception as e:
        if "unique" in str(e).lower() or "duplicate key" in str(e).lower():
            # Race: concurrent link/create. Re-fetch by sub or email.
            row = conn.execute(
                "SELECT * FROM users WHERE google_sub=? OR email=?",
                (google_sub, normalized_email)
            ).fetchone()
            row = _usable(conn, row, "google") if row else None
            if row:
                return row, False, None
        print("[auth] ERROR Google sign-up failed: %s" % e)
        return None, False, "Something went wrong signing you in with Google. Please try again."
    finally:
        conn.close()
