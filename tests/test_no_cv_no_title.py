"""A1 (owner, Day 1 2026-12-01): Noa searches only with a CV or at least one job title.

User 34 skipped setup 24 s after signing up, with no CV and no title. No first search
started (it needed a title), the 11:00 scheduler then ran him anyway and scored 1,814
jobs against nothing, and his first picks came 45 minutes after sign-up.
Now: a CV OR a title starts the first search at once; neither starts nothing anywhere
(first search, scheduler, run itself); adding one later starts the first search."""
import json

import pytest

from tests.test_routes import Client, stack, users, _upload_cv  # noqa: F401


@pytest.fixture
def quiet(stack, monkeypatch):
    monkeypatch.setattr(stack["app"], "send_email", lambda *a, **k: None)
    import ratelimit
    ratelimit.reset_all()


def _signup(stack, email):
    c = Client(stack["port"])
    st, _loc, _b = c.post_form("/register", {"name": "New User", "email": email,
                                             "password": "pw-long-enough-1", "password2": "pw-long-enough-1"})
    assert st == 302
    db = stack["db"].get_db()
    try:
        uid = db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]
    finally:
        db.close()
    return c, uid


def _runs(stack, uid):
    db = stack["db"].get_db()
    try:
        return db.execute("SELECT COUNT(*) AS n FROM job_runs WHERE user_id=? AND kind='search'",
                          (uid,)).fetchone()["n"]
    finally:
        db.close()


def _finish(c):
    return c.post_json("/api/save-schedule", {"schedule_frequency": "daily", "search_hour": 9,
                                              "onboarding_complete": 1})


def _me(c):
    st, _l, body = c.get("/api/me")
    assert st == 200
    return json.loads(body)


def test_no_cv_and_no_title_starts_no_search_and_the_app_is_told(stack, quiet):
    c, uid = _signup(stack, "a1-none@example.test")
    st, _l, body = _finish(c)
    assert st == 200 and json.loads(body)["first_search_started"] is False
    assert _runs(stack, uid) == 0
    assert _me(c)["needs_cv_or_title"] is True


def test_a_cv_alone_starts_the_first_search(stack, quiet):
    c, uid = _signup(stack, "a1-cv@example.test")
    assert _upload_cv(c)[0] == 200                 # during setup: onboarding not complete yet
    assert _runs(stack, uid) == 0
    st, _l, body = _finish(c)
    assert json.loads(body)["first_search_started"] is True
    assert _runs(stack, uid) == 1
    assert _me(c)["needs_cv_or_title"] is False


def test_a_title_alone_starts_the_first_search(stack, quiet):
    c, uid = _signup(stack, "a1-title@example.test")
    c.post_json("/api/save-profile", {"job_titles": ["Product Manager"]})
    assert _runs(stack, uid) == 0                  # setup not finished yet
    assert json.loads(_finish(c)[2])["first_search_started"] is True
    assert _runs(stack, uid) == 1


def test_a_title_added_after_skipping_starts_the_first_search_once(stack, quiet):
    c, uid = _signup(stack, "a1-later-title@example.test")
    _finish(c)                                     # skipped with nothing
    assert _runs(stack, uid) == 0
    assert c.post_json("/api/save-profile", {"job_titles": ["QA Engineer"]})[0] == 200
    assert _runs(stack, uid) == 1
    assert _me(c)["needs_cv_or_title"] is False
    c.post_json("/api/save-profile", {"job_titles": ["QA Engineer", "QA Lead"]})
    assert _runs(stack, uid) == 1                  # a search exists: nothing new


def test_a_cv_added_after_skipping_starts_the_first_search(stack, quiet):
    c, uid = _signup(stack, "a1-later-cv@example.test")
    _finish(c)
    assert _upload_cv(c)[0] == 200
    assert _runs(stack, uid) == 1


def test_an_empty_title_list_saved_after_skipping_starts_nothing(stack, quiet):
    c, uid = _signup(stack, "a1-empty@example.test")
    _finish(c)
    c.post_json("/api/save-profile", {"job_titles": [], "locations": ["Haifa"]})
    assert _runs(stack, uid) == 0


def test_the_search_itself_refuses_a_user_with_neither(stack, quiet, monkeypatch):
    """Belt and braces for the scheduler and the Search button: run_job_search returns
    before collecting anything (no network, no AI)."""
    c, uid = _signup(stack, "a1-run@example.test")
    _finish(c)
    app = stack["app"]
    called = []
    monkeypatch.setattr(app, "_search_stage", lambda *a, **k: called.append(a))
    app.run_job_search(uid)
    stages = [a[1] for a in called]
    assert "score" not in stages and "check" not in stages   # out before collecting or scoring
    assert uid not in app._search_running


def test_can_search_rule():
    import app
    assert app._can_search(10**9, '["Data Analyst"]') is True
    assert app._can_search(10**9, "Data Analyst, BI") is True
    assert app._can_search(10**9, "[]") is False       # no titles and no CV stored for this id
    assert app._can_search(10**9, "") is False


def test_the_scheduler_skips_users_with_neither():
    src = open(__file__.replace("tests/test_no_cv_no_title.py", "app.py"), encoding="utf-8").read()
    assert "u.search_paused_at, p.job_titles " in src
    assert "if run_search and not _can_search(uid, row[13]):" in src
