"""
A disabled account comes back when its owner signs in (owner, 2026-12-13).

Found when Shay, one of the earliest users, could not get in. His account had been
disabled from Admin. Google sign-in skipped disabled accounts, fell through to
"create", hit the unique email, and the race branch handed the disabled account back
as a success: a session the very next request refused, so he was back where he started
with no word (PostHog: three user_logged_in for the account in four minutes). The reset
page only looked up active accounts, so no email ever left while it said one had.

The owner's rule: proving the account is yours (right password, Google, a used reset
link) switches it back on, and the owner is told. Accounts on @job-hunter.test (the
test account, the probes, E2E) stay off.
"""
import sqlite3

import pytest

import auth
from tests.test_google_auth import google_db, _count_users  # noqa: F401
from tests.test_routes import Client, stack  # noqa: F401
from tests.test_email_verification import mails, _link, _register  # noqa: F401


@pytest.fixture
def back(monkeypatch):
    got = []
    monkeypatch.setattr(auth, "_user_reactivated_hooks", [lambda **kw: got.append(kw)])
    return got


def _add(conn, email, active=0, sub=None, pw="right-password-1"):
    h, s = auth.hash_password(pw)
    conn.execute("INSERT INTO users (name,email,password_hash,salt,is_active,google_sub) VALUES (?,?,?,?,?,?)",
                 ("Shay Shaham", email, h, s, active, sub))
    conn.commit()
    return conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]


def _active(conn, uid):
    return conn.execute("SELECT is_active FROM users WHERE id=?", (uid,)).fetchone()[0]


# ── auth, unit ─────────────────────────────────────────────────────────────

def test_google_sign_in_brings_back_a_disabled_account_linked_by_email(google_db, back):
    uid = _add(google_db, "shay@example.com")
    user, is_new, err = auth.find_or_create_google_user("sub-1", "shay@example.com", "Shay", "")
    assert err is None and not is_new and user["id"] == uid and user["is_active"] == 1
    assert _active(google_db, uid) == 1 and _count_users(google_db) == 1
    assert [(b["user_id"], b["how"]) for b in back] == [(uid, "google")]


def test_google_sign_in_brings_back_a_disabled_account_linked_by_google(google_db, back):
    uid = _add(google_db, "shay@example.com", sub="sub-1")
    user, _new, err = auth.find_or_create_google_user("sub-1", "shay@example.com", "Shay", "")
    assert err is None and user["id"] == uid and _active(google_db, uid) == 1
    assert len(back) == 1


def test_an_active_account_signs_in_without_an_alert(google_db, back):
    _add(google_db, "dana@example.com", active=1, sub="sub-2")
    user, _n, err = auth.find_or_create_google_user("sub-2", "dana@example.com", "Dana", "")
    assert err is None and user and back == []


def test_the_right_password_brings_back_a_disabled_account(google_db, back):
    uid = _add(google_db, "shay@example.com")
    user, err = auth.authenticate("Shay@Example.com", "right-password-1")
    assert err is None and user["id"] == uid and _active(google_db, uid) == 1
    assert [b["how"] for b in back] == ["password"]


def test_a_wrong_password_leaves_it_off(google_db, back):
    uid = _add(google_db, "shay@example.com")
    user, err = auth.authenticate("shay@example.com", "wrong-password")
    assert user is None and err == "Invalid email or password."
    assert _active(google_db, uid) == 0 and back == []


@pytest.mark.parametrize("email", ["test-user@job-hunter.test", "probe-qa@job-hunter.test"])
def test_test_and_probe_accounts_stay_off(google_db, back, email):
    uid = _add(google_db, email, sub="sub-t")
    assert auth.authenticate(email, "right-password-1")[0] is None
    user, _n, err = auth.find_or_create_google_user("sub-t", email, "T", "")
    assert user is None and err
    assert _active(google_db, uid) == 0 and back == [] and _count_users(google_db) == 1


# ── the real server: sign-in ends signed in, reset sends a link ────────────

def _disable(stack, email):
    conn = stack["db"].get_db()
    try:
        conn.execute("UPDATE users SET is_active=0 WHERE email=?", (email,))
        conn.commit()
    finally:
        conn.close()


def _is_active(stack, email):
    conn = stack["db"].get_db()
    try:
        return conn.execute("SELECT is_active FROM users WHERE email=?", (email,)).fetchone()[0]
    finally:
        conn.close()


def test_signing_in_to_a_disabled_account_lands_signed_in(stack, mails):
    _register(stack, "returning@example.com", "right-password-1")
    _disable(stack, "returning@example.com")
    c = Client(stack["port"])
    st, _loc, _ = c.post_form("/login", {"email": "returning@example.com", "password": "right-password-1"})
    assert st == 302
    st, _l, body = c.get("/api/me")
    assert st == 200 and b"returning@example.com" in body, (st, body[:200])
    assert _is_active(stack, "returning@example.com") == 1


def test_a_disabled_account_gets_its_reset_link_and_using_it_brings_it_back(stack, mails):
    _register(stack, "reset-me@example.com", "old-password-1")
    _disable(stack, "reset-me@example.com")
    del mails[:]
    anon = Client(stack["port"])
    assert anon.post_form("/forgot-password", {"email": "reset-me@example.com"})[0] == 200
    assert [m[0] for m in mails] == ["reset-me@example.com"], "the reset email never left"
    tok = _link(mails[0][2], "/reset-password")
    st, loc, _ = anon.post_form("/reset-password", {"token": tok, "password": "new-password-1",
                                                    "password2": "new-password-1"})
    assert st == 302 and _is_active(stack, "reset-me@example.com") == 1
    c = Client(stack["port"])
    assert c.post_form("/login", {"email": "reset-me@example.com", "password": "new-password-1"})[0] == 302
    assert c.get("/api/me")[0] == 200
