"""
/api/admin/clear-old-new (owner, 2026-12-13): Shay came back after months to a list
of jobs found long ago. 'New' jobs found before the cut-off become system passes with a
marker; recent ones, other statuses and other users are left alone; dry_run changes nothing.
"""
import json
from datetime import datetime, timedelta

from tests.test_routes import Client, stack, users  # noqa: F401


def _uid(stack, email):
    c = stack["db"].get_db()
    try:
        return c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]
    finally:
        c.close()


def _job(stack, uid, days_ago, status="new", n=[0]):
    n[0] += 1
    found = None if days_ago is None else (datetime.now() - timedelta(days=days_ago)).isoformat()
    c = stack["db"].get_db()
    try:
        c.execute("INSERT INTO jobs (user_id,title,company,location,url,status,match_score,found_date) "
                  "VALUES (?,?,?,?,?,?,?,?)",
                  (uid, "PM", "Acme", "Tel Aviv", "https://example.test/clear/%d" % n[0], status, 80, found))
        jid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.commit()
        return jid
    finally:
        c.close()


def _row(stack, jid):
    c = stack["db"].get_db()
    try:
        r = c.execute("SELECT status, rejected_by, notes FROM jobs WHERE id=?", (jid,)).fetchone()
        return r["status"], r["rejected_by"], r["notes"] or ""
    finally:
        c.close()


def test_only_old_new_jobs_of_that_user_are_cleared(stack, users):
    a, b = _uid(stack, "alice@example.test"), _uid(stack, "bob@example.test")
    old = _job(stack, a, 60)
    no_date = _job(stack, a, None)
    recent = _job(stack, a, 2)
    old_approved = _job(stack, a, 60, status="approved")
    other_user = _job(stack, b, 60)

    st, _l, body = users["admin"].post_json("/api/admin/clear-old-new", {"user_id": a, "dry_run": True})
    got = json.loads(body)
    assert st == 200 and got["dry_run"] and got["old"] >= 2 and got["cleared"] == 0 and got["kept"] >= 1
    assert _row(stack, old)[0] == "new", "a dry run changed something"

    st, _l, body = users["admin"].post_json("/api/admin/clear-old-new", {"user_id": a, "days": 7})
    got = json.loads(body)
    assert st == 200 and got["cleared"] >= 2
    for jid in (old, no_date):
        status, by, notes = _row(stack, jid)
        assert (status, by) == ("rejected", "system") and "[admin: cleared old new]" in notes
    assert _row(stack, recent)[0] == "new"
    assert _row(stack, old_approved)[0] == "approved"
    assert _row(stack, other_user)[0] == "new"


def test_only_an_admin_may_clear(stack, users):
    a = _uid(stack, "alice@example.test")
    st, _l, _b = users["b"].post_json("/api/admin/clear-old-new", {"user_id": a})
    assert st == 403


def test_bad_input_is_refused(stack, users):
    assert users["admin"].post_json("/api/admin/clear-old-new", {"user_id": "x"})[0] == 400
    assert users["admin"].post_json("/api/admin/clear-old-new", {"user_id": 1, "days": 0})[0] == 400
    assert users["admin"].post_json("/api/admin/clear-old-new", {"user_id": 999999})[0] == 404
