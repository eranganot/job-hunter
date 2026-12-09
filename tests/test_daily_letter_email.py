"""Noa's daily letter reaches every account by email unless the user chose otherwise
(9 Dec 2026). The default channel was 'none': the morning search ran and only web
push - on for 5 of ~100 users - carried the result."""
import pytest

import auth
import db as database
import migrations


@pytest.fixture
def app(tmp_path):
    import app as _app
    database.set_db_path(str(tmp_path / "t.db"))
    database.init_db()
    auth.set_db_getter(database.get_db)
    return _app


def _p(uid):
    c = database.get_db()
    try:
        return dict(c.execute("SELECT notification_channel, email_address FROM user_profiles "
                              "WHERE user_id=?", (uid,)).fetchone())
    finally:
        c.close()


def test_a_new_password_user_gets_the_letter_by_email(app):
    uid, err = auth.create_user("A", "A@Example.com", "pw123456")
    assert err is None
    # email_address stays the applicant email the CV fills; the letter falls back
    # to the sign-up address.
    assert _p(uid) == {"notification_channel": "email", "email_address": ""}
    assert app._channel_missing("email", dict(_p(uid), account_email="a@example.com")) == ""
    assert app._channel_missing("email", _p(uid)) != ""


def test_a_new_google_user_gets_the_letter_by_email(app):
    u, is_new, err = auth.find_or_create_google_user("sub-1", "g@example.com", "G")
    assert is_new and err is None
    assert _p(u["id"])["notification_channel"] == "email"


def test_the_daily_letter_is_emailed_to_a_new_user(app, monkeypatch):
    uid, _ = auth.create_user("A", "a@example.com", "pw123456")
    sent = []
    monkeypatch.setattr(app, "send_web_push_to_user",
                        lambda *a, **k: {"sent": 0, "failed": 0, "devices": 0, "configured": True, "errors": []})
    monkeypatch.setattr(app, "send_email", lambda **k: sent.append(k))
    out = app.deliver_notification(uid, "Today's 3 are in.", subject="Today's picks", body="Hi A,")
    assert out.get("email") == "sent"
    assert sent and sent[0]["to_addr"] == "a@example.com" and sent[0]["subject"] == "Today's picks"


def _set(sql, *args):
    c = database.get_db()
    try:
        c.execute(sql, args)
        c.commit()
    finally:
        c.close()


def test_the_migration_moves_accounts_that_never_chose(app):
    plain, _ = auth.create_user("A", "a@example.com", "pw123456")
    tele, _ = auth.create_user("B", "b@example.com", "pw123456")
    out, _ = auth.create_user("C", "c@example.com", "pw123456")
    gone, _ = auth.create_user("D", "d@example.com", "pw123456")
    kept, _ = auth.create_user("E", "e@example.com", "pw123456")
    _set("UPDATE user_profiles SET notification_channel='none', email_address=''")
    _set("UPDATE user_profiles SET notification_channel='telegram' WHERE user_id=?", tele)
    _set("UPDATE users SET lifecycle_opt_out=1 WHERE id=?", out)
    _set("UPDATE users SET delete_after='2099-01-01 00:00:00' WHERE id=?", gone)
    _set("UPDATE user_profiles SET notification_channel=NULL, email_address='work@e.com' WHERE user_id=?", kept)
    c = database.get_db()
    try:
        migrations.m0059_daily_letter_by_email(c)
        migrations.m0059_daily_letter_by_email(c)
        c.commit()
    finally:
        c.close()
    assert _p(plain) == {"notification_channel": "email", "email_address": ""}
    assert _p(tele)["notification_channel"] == "telegram"
    assert _p(out)["notification_channel"] == "none"
    assert _p(gone)["notification_channel"] == "none"
    assert _p(kept) == {"notification_channel": "email", "email_address": "work@e.com"}


def test_a_notification_address_wins_over_the_sign_up_one(app, monkeypatch):
    uid, _ = auth.create_user("A", "a@example.com", "pw123456")
    _set("UPDATE user_profiles SET email_address='alerts@a.com' WHERE user_id=?", uid)
    sent = []
    monkeypatch.setattr(app, "send_web_push_to_user",
                        lambda *a, **k: {"sent": 0, "failed": 0, "devices": 0, "configured": True, "errors": []})
    monkeypatch.setattr(app, "send_email", lambda **k: sent.append(k))
    app.deliver_notification(uid, "x", subject="s", body="b")
    assert sent[0]["to_addr"] == "alerts@a.com"


def test_turning_email_off_in_settings_stops_it(app, monkeypatch):
    uid, _ = auth.create_user("A", "a@example.com", "pw123456")
    _set("UPDATE user_profiles SET notification_channel='none' WHERE user_id=?", uid)
    sent = []
    monkeypatch.setattr(app, "send_web_push_to_user",
                        lambda *a, **k: {"sent": 0, "failed": 0, "devices": 0, "configured": True, "errors": []})
    monkeypatch.setattr(app, "send_email", lambda **k: sent.append(k))
    app.deliver_notification(uid, "x", subject="s", body="b")
    assert sent == []


def test_the_migration_skips_the_test_account(app):
    uid, _ = auth.create_user("T", "test-user@job-hunter.test", "pw123456")
    _set("UPDATE user_profiles SET notification_channel='none', email_address='' WHERE user_id=?", uid)
    c = database.get_db()
    try:
        migrations.m0059_daily_letter_by_email(c)
        c.commit()
    finally:
        c.close()
    assert _p(uid)["notification_channel"] == "none"
