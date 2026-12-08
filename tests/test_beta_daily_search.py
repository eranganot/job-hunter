"""Beta users are searched every day (8 Dec 2026). Sign-up stored 'weekly' for
everyone but the admin, so a plan that includes a daily search ran on Tuesdays only."""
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


def _row(uid):
    c = database.get_db()
    try:
        return dict(c.execute(
            "SELECT u.role, u.plan, u.plan_until, u.plan_after, p.schedule_frequency, p.search_day_of_week "
            "FROM users u JOIN user_profiles p ON p.user_id=u.id WHERE u.id=?", (uid,)).fetchone())
    finally:
        c.close()


def _days(app, uid, **over):
    r = dict(_row(uid), **over)
    f, d = app._plan_search_schedule(r["schedule_frequency"], r["search_day_of_week"], r)
    return [app._search_runs_today(f, d, 0, None, i) for i in range(7)]


def test_a_new_password_user_is_searched_every_day(app):
    uid, err = auth.create_user("A", "a@example.com", "pw123456")
    assert err is None and _row(uid)["plan"] == "beta"
    assert _days(app, uid) == [True] * 7


def test_a_new_google_user_is_searched_every_day(app):
    u, is_new, err = auth.find_or_create_google_user("sub-1", "g@example.com", "G")
    assert is_new and err is None
    assert _days(app, u["id"]) == [True] * 7


def test_a_free_account_still_searches_once_a_week(app):
    uid, _ = auth.create_user("A", "a@example.com", "pw123456")
    assert sum(_days(app, uid, plan="free", plan_until=None)) == 1


def test_the_migration_moves_existing_beta_users_only(app):
    beta, _ = auth.create_user("A", "a@example.com", "pw123456")
    other, _ = auth.create_user("B", "b@example.com", "pw123456")
    c = database.get_db()
    try:
        c.execute("UPDATE user_profiles SET schedule_frequency='weekly'")
        c.execute("UPDATE users SET plan='premium' WHERE id=?", (other,))
        migrations.m0058_beta_searches_daily(c)
        migrations.m0058_beta_searches_daily(c)
        c.commit()
    finally:
        c.close()
    assert _row(beta)["schedule_frequency"] == "daily"
    assert _row(other)["schedule_frequency"] == "weekly"
