"""Picks are ready BY the user's hour (8 Dec 2026): 91 searches queued at 11:00 ended
at 12:22, the owner's started at 12:04. The batch starts early, sized by its users."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import auth
import db as database


@pytest.fixture
def env(tmp_path, monkeypatch):
    import app
    database.set_db_path(str(tmp_path / "t.db"))
    database.init_db()
    auth.set_db_getter(database.get_db)
    monkeypatch.setenv("JH_SCHEDULER_ENABLED", "1")
    queued = []
    monkeypatch.setattr(app.jobqueue, "enqueue", lambda uid, kind, **k: queued.append((uid, kind)) or 1)
    monkeypatch.setattr(app, "_can_search", lambda uid, titles: True)

    def at(hour, minute):
        t = datetime(2026, 12, 9, hour, minute, tzinfo=ZoneInfo("Asia/Jerusalem"))
        monkeypatch.setattr(app, "israel_now", lambda now_utc=None: t)
        queued.clear()
        app._check_scheduled_jobs()
        return [u for u, k in queued if k == "search"]
    return app, at


def _users(n, hour):
    ids = []
    for i in range(n):
        uid, err = auth.create_user("U", "u%d-%d@example.com" % (hour, i), "pw123456")
        assert err is None
        ids.append(uid)
    c = database.get_db()
    c.execute("UPDATE user_profiles SET search_hour=? WHERE user_id IN (%s)" % ",".join("?" * n), [hour] + ids)
    c.commit()
    c.close()
    return ids


def test_the_lead_grows_with_the_batch_and_is_capped():
    import app
    assert app._search_lead_minutes(0) == 0
    assert app._search_lead_minutes(1) == 5
    assert 82 <= app._search_lead_minutes(91) <= 100          # 8 Dec: 91 searches took 82 minutes
    assert app._search_lead_minutes(1000) == app.SEARCH_LEAD_MAX


def test_the_window_never_opens_the_day_before():
    import app
    day = lambda h, m: datetime(2026, 12, 9, h, m)
    assert app._search_window_open(day(0, 0), 0, 90)
    assert not app._search_window_open(day(23, 30), 0, 90)
    assert not app._search_window_open(day(12, 0), 11, 90)    # the hour is over
    assert not app._search_window_open(day(11, 0), None, 90)


def test_a_small_batch_starts_minutes_before_its_hour(env):
    app, at = env
    ids = _users(2, 11)
    assert at(10, 50) == []
    assert at(10, 55) == ids
    assert at(11, 59) == ids                                  # still caught if the box was down until then
    assert at(12, 0) == []


def test_a_big_batch_starts_earlier_and_does_not_move_other_hours(env):
    app, at = env
    big, small = _users(30, 11), _users(1, 14)
    assert at(10, 20) == []
    assert at(10, 30) == big
    assert at(13, 30) == []
    assert at(13, 56) == small


def test_searched_early_means_not_searched_again_at_the_hour(env):
    app, at = env
    (uid,) = _users(1, 11)
    assert at(10, 56) == [uid]
    c = database.get_db()
    c.execute("INSERT INTO activity_log (user_id, event_type, details, created_date) "
              "VALUES (?, 'jobs_searched', 'x', '2026-12-09 08:58:00')", (uid,))    # 10:58 Israel
    c.commit()
    c.close()
    assert at(11, 0) == []


def test_an_account_waiting_to_be_deleted_gets_no_search(env):
    """15 Dec 2026: Nofar asked to close her account and stop the job alerts. A
    pending deletion (users.delete_after) stopped every email but not the daily
    search, so for the 14-day grace period she would still get picks and alerts."""
    app, at = env
    keep, leaving = _users(2, 11)
    c = database.get_db()
    c.execute("UPDATE users SET delete_after='2026-12-29 07:41:55' WHERE id=?", (leaving,))
    c.commit()
    c.close()
    assert at(10, 56) == [keep]
    assert app._scheduled_search_pending(leaving) is False
    assert app._scheduled_search_pending(keep) is True
