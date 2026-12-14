"""Every email Noa sends ends with the owner's sign-off (2026-12-14):

    I work for you,
    Noa,
    Your personal AI headhunter at Job Hunter

Renders every template that goes out from Noa and checks the sign-off is there,
exactly once, as the last lines of the letter (before any footer), and that the
old "...headhunter agent at Job Hunter,\\nNoa" sign-off is gone everywhere.
"""
import pytest

import auth
import db as database
import dailymsg
import followup
import laterlist
import lifecycle
import zeropicks

SIG = "I work for you,\nNoa,\nYour personal AI headhunter at Job Hunter"
OLD = "headhunter agent at Job Hunter,\nNoa"
LINK = "https://job-hunter.work/app"
TOP = [("Senior Product Manager", "Lumen Health", "Your B2B SaaS years fit.")]


def _letter(body: str) -> str:
    """The letter without the footers that follow the sign-off."""
    for cut in ("\n\n--\n", "\n\n" + dailymsg.FOOTER):
        if cut in body:
            body = body.split(cut)[0]
    return body


def _signed(body: str, where: str):
    assert OLD not in body, where
    assert body.count(SIG) == 1, where
    assert _letter(body).endswith(SIG), where


def test_the_signoff_is_the_owners_wording():
    assert lifecycle.NOA_SIG == SIG


def test_every_lifecycle_email_from_noa_is_signed():
    previews = lifecycle.previews("Maya", LINK)
    noa = [p for p in previews if p["sender"] == "noa"]
    assert noa, "no Noa variants rendered"
    for p in noa:
        _signed(p["body"], "lifecycle %s/%s" % (p["step"], p["variant"]))
    for p in previews:                      # Eran's day-3 note keeps his own sign-off
        if p["sender"] == "eran":
            assert SIG not in p["body"] and "The human behind Noa" in p["body"]


def test_the_daily_letters_are_signed():
    for name, m in (("new", dailymsg.new_picks("Maya", TOP, 3, LINK)),
                    ("more", dailymsg.more_picks("Maya", TOP, 2, LINK)),
                    ("none", dailymsg.no_picks("Maya", LINK, later=2))):
        _signed(m["body"], "daily " + name)


def test_the_other_noa_emails_are_signed():
    _signed(followup.compose("Dana", [(1, "Senior Product Manager", "Lumen Health")], "https://job-hunter.work")[1],
            "followup")
    _signed(laterlist.compose("Dana", 4, [("PM", "Orbitly"), ("Designer", "")], LINK)[1], "later list")
    _signed(zeropicks.compose_english("Dana", {"titles": ["מנהל מכירות"], "locations": ["ירושלים"]}, LINK)[1],
            "english profile")


@pytest.fixture
def env(tmp_path, monkeypatch):
    import app
    database.set_db_path(str(tmp_path / "t.db"))
    database.init_db()
    auth.set_db_getter(database.get_db)
    auth.create_user("Maya Levi", "maya@e.test", "pw123456")
    conn = database.get_db()
    uid = conn.execute("SELECT id FROM users WHERE email=?", ("maya@e.test",)).fetchone()["id"]
    conn.execute("UPDATE user_profiles SET notification_channel='email', email_address='maya@e.test' "
                 "WHERE user_id=?", (uid,))
    conn.commit()
    conn.close()
    emails = []
    monkeypatch.setattr(app, "send_web_push_to_user",
                        lambda u, m, suf="", url=None, title="":
                        {"configured": True, "devices": 1, "sent": 1, "failed": 0, "errors": []})
    monkeypatch.setattr(app, "send_email", lambda **k: emails.append(k))
    return app, uid, emails


def test_a_short_message_from_noa_gets_the_signoff(env):
    """No letter of its own (a security code, the apply summary): Noa still signs it."""
    app, uid, emails = env
    app.deliver_notification(uid, "Your employer emailed you a security code.", url_suffix="/app")
    (mail,) = emails
    assert mail["body"].endswith(SIG) and mail["body"].count(SIG) == 1


def test_a_letter_keeps_its_own_single_signoff(env):
    app, uid, emails = env
    m = dailymsg.new_picks("Maya", TOP, 3, LINK)
    app.deliver_notification(uid, m["push"], url_suffix="/app#new", subject=m["subject"], body=m["body"])
    (mail,) = emails
    assert mail["body"] == m["body"] and mail["body"].count(SIG) == 1


def test_account_news_is_not_signed_by_noa(env):
    app, uid, emails = env
    app.deliver_notification(uid, "Job Hunter notification check", url_suffix="/app", from_noa=False)
    (mail,) = emails
    assert SIG not in mail["body"]
