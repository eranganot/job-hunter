"""B1.1 Apply all (2026-11-29): the extension's batch queue - one job at a time
with a lease, the duplicate guard, the kill switch, and a report ending a job's turn."""
import itertools

from tests.test_routes import stack, users, _user_id, _new_job  # noqa: F401

_SEQ = itertools.count(1)


def _job(db, uid, url, status="approved", company="Acme", title="Senior PM"):
    jid = _new_job(db, uid, title=title, company=company)
    c = db.get_db()
    c.execute("UPDATE jobs SET status=?, url=? WHERE id=?", (status, url + "/%d" % next(_SEQ), jid))
    c.commit(); c.close()
    return jid


def test_only_fillable_unsent_approved_jobs_are_queued(stack, users):
    import device as dev
    db = stack["db"]; uid = _user_id(db, "alice@example.test")
    ok = _job(db, uid, "https://jobs.lever.co/acme/x", company="Queue Co", title="PM One")
    gh = _job(db, uid, "https://acme.wd1.myworkdayjobs.com/en-US/jobs/job", company="Queue Co", title="PM Two")
    new = _job(db, uid, "https://jobs.lever.co/acme/y", status="new", company="Queue Co", title="PM Three")
    # Wix and ServiceNow got the owner twice (2026-11-23): the same role, already applied.
    _job(db, uid, "https://www.comeet.com/jobs/dup", status="applied", company="Dup Ltd.", title="Head of Product")
    c = db.get_db(); c.execute("UPDATE jobs SET applied_date=datetime('now') WHERE company='Dup Ltd.'"); c.commit(); c.close()
    dup = _job(db, uid, "https://jobs.lever.co/dup/z", company="Dup Ltd", title="Head of Product")
    r = dev.queue_add(uid, [ok, gh, new, dup])
    assert r["queued"] == [ok]
    why = {s["id"]: s["reason"] for s in r["skipped"]}
    assert "can't fill" in why[gh] and why[new] == "not in your queue" and "already" in why[dup]


def test_one_job_at_a_time_with_a_lease_and_a_report_ends_its_turn(stack, users, monkeypatch):
    import device as dev
    db = stack["db"]; uid = _user_id(db, "bob@example.test")
    j1 = _job(db, uid, "https://jobs.lever.co/l1/a", company="Lease One", title="PM A")
    j2 = _job(db, uid, "https://jobs.lever.co/l2/b", company="Lease Two", title="PM B")
    dev.queue_add(uid, [j1, j2])
    first = dev.next_job(uid)
    assert first["job"]["id"] == j1 and first["left"] == 1
    assert dev.next_job(uid)["job"]["id"] == j2          # j1 is claimed: the next call gets j2
    assert dev.next_job(uid)["job"] is None
    # A lease that runs out puts the job back.
    c = db.get_db(); c.execute("UPDATE device_queue SET claim_until='2000-01-01 00:00:00' WHERE job_id=?", (j1,)); c.commit(); c.close()
    assert dev.next_job(uid)["job"]["id"] == j1
    # A report ends the turn; "sent" also makes the job applied, so it can never be queued again.
    assert dev.record(uid, {"job_id": j1, "outcome": "sent", "pressed_by": "user"})["ok"]
    assert dev.queue_status(uid)["done"][str(j1)] == "sent"
    assert dev.queue_add(uid, [j1])["skipped"][0]["reason"] in ("not in your queue", "already sent")
    # The kill switch stops the batch at its next job.
    dev.queue_add(uid, [j2]); dev.queue_done(uid, j2, "skipped by you"); dev.queue_add(uid, [j2])
    monkeypatch.setenv("DEVICE_APPLY_ENABLED", "0")
    assert dev.next_job(uid) == {"job": None, "paused": True, "left": 1}
    monkeypatch.delenv("DEVICE_APPLY_ENABLED")
    assert dev.queue_clear(uid) == 1 and dev.next_job(uid)["job"] is None


def test_the_jobs_list_says_which_jobs_the_extension_fills(stack, users):
    """B1.3: the app tags them "One-click apply" when the extension is in the browser."""
    import json
    db = stack["db"]; uid = _user_id(db, "alice@example.test")
    lv = _job(db, uid, "https://jobs.lever.co/tagco/x", company="Tag Co", title="PM Tag One")
    li = _job(db, uid, "https://www.linkedin.com/jobs/view/123", company="Tag Co", title="PM Tag Two")
    st, _h, body = users["a"].get("/api/jobs?status=approved")
    got = {j["id"]: j["ext_system"] for j in json.loads(body)["jobs"] if j["id"] in (lv, li)} if isinstance(json.loads(body), dict) \
        else {j["id"]: j["ext_system"] for j in json.loads(body) if j["id"] in (lv, li)}
    assert st == 200 and got == {lv: True, li: False}, got
