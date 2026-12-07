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


def test_the_server_engine_leaves_the_extensions_jobs_alone(stack, users, monkeypatch):
    """One job, one sender (2026-11-29): a job the extension holds (queued or open in
    a tab) is never started by the server engine as well."""
    import json
    import device as dev
    app, db = stack["app"], stack["db"]
    monkeypatch.setenv("APPLY_ENGINE_ENABLED", "1")
    started = []
    monkeypatch.setattr(app, "_apply_selected_bg", lambda uid, ids: started.append(list(ids)))
    monkeypatch.setattr(app.entitlements, "can_auto_apply", lambda u: True)
    uid = _user_id(db, "admin@example.test")
    c = db.get_db()
    c.execute("UPDATE users SET role='admin', email_verified_at='2026-01-01' WHERE id=?", (uid,))
    c.commit(); c.close()
    held = _job(db, uid, "https://job-boards.greenhouse.io/hold/jobs", company="Hold Co", title="PM Held")
    free = _job(db, uid, "https://job-boards.greenhouse.io/free/jobs", company="Free Co", title="PM Free")
    assert dev.queue_add(uid, [held])["queued"] == [held]
    assert dev.in_batch(uid) == {held}
    r = users["admin"].post_json("/api/jobs/apply-selected", {"ids": [held, free]})
    assert r[0] == 200 and started == [[free]], (r, started)
    dev.queue_clear(uid)
    assert dev.in_batch(uid) == set()
    # What the extension sent today is listed for the summaries, apart from the engine's sends.
    assert dev.record(uid, {"job_id": free, "outcome": "sent", "pressed_by": "user"})["ok"]
    assert [s["job_id"] for s in dev.sent_today(uid)][-1] == free


def test_trial_marks_record_the_verdict_and_the_owners_mark(stack, users):
    """B1 trial (2026-11-29): Gate B is decided on the extension's verdict per
    application and the owner's Right/Wrong mark."""
    import json
    import device as dev
    db = stack["db"]; uid = _user_id(db, "admin@example.test")
    j1 = _job(db, uid, "https://jobs.lever.co/trial/a", company="Trial One", title="PM T1")
    j2 = _job(db, uid, "https://www.comeet.com/jobs/trial/b", company="Trial Two", title="PM T2")
    assert dev.record(uid, {"job_id": j1, "outcome": "sent", "verdict": {"sure": True, "reasons": []}})["ok"]
    assert dev.record(uid, {"job_id": j2, "outcome": "sent", "verdict": {"sure": False, "reasons": ["not sure: Salary"]}})["ok"]
    st, _h, body = users["admin"].get("/api/device/trial")
    items = {i["job_id"]: i for i in json.loads(body)["items"]}
    assert st == 200 and items[j1]["verdict_sure"] == 1 and items[j2]["verdict_reasons"] == ["not sure: Salary"]
    st, _h, body = users["admin"].post_json("/api/device/trial/%d" % items[j1]["id"], {"mark": "wrong", "note": "B2C was No"})
    assert st == 200, body
    assert users["admin"].post_json("/api/device/trial/%d" % items[j2]["id"], {"mark": "maybe"})[0] == 400
    s = json.loads(users["admin"].get("/api/device/trial")[2])["summary"]
    assert s["sure_marked"] >= 1 and s["sure_wrong"] >= 1 and s["wrong"] >= 1
    # Only the accounts allowed the extension, and only their own attempts.
    assert users["a"].get("/api/device/trial")[0] == 403
    assert users["a"].post_json("/api/device/trial/%d" % items[j2]["id"], {"mark": "right"})[0] == 403


def test_greenhouse_board_links_open_greenhouses_own_form():
    """Rubrik (2026-12-01): its board link redirects to rubrik.com, which draws its
    own form - the extension never ran. Greenhouse's embed form is the same job."""
    import device as dev
    e = "https://job-boards.greenhouse.io/embed/job_app?for=%s&token=%s"
    assert dev.open_url("https://boards.greenhouse.io/rubrik/jobs/8398158") == e % ("rubrik", "8398158")
    assert dev.open_url("https://job-boards.greenhouse.io/tenableinc/jobs/5491896008") == e % ("tenableinc", "5491896008")
    assert dev.open_url("https://job-boards.eu.greenhouse.io/acme/jobs/12?gh_src=x") == e % ("acme", "12")
    # No board name in the link: unchanged (the careers page may embed the form itself).
    assert dev.open_url("https://www.payoneer.com/careers/position/8355118/?gh_jid=8355118") == \
        "https://www.payoneer.com/careers/position/8355118/?gh_jid=8355118"
    assert dev.open_url("https://jobs.lever.co/acme/abc") == "https://jobs.lever.co/acme/abc"
