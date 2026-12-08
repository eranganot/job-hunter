"""
tests/test_zeropicks.py - the zero-picks readout (8 Dec 2026).

11 launch-week users' first search kept nothing: every scored job was dropped
by the relevance gate. zeropicks.py names which half of the gate failed and
lists recent users with no jobs, with their profile. It must not change what
the gate decides - the first test holds it to relevance.passes().
"""
import json

import pytest

pytest.importorskip("pydantic")

import zeropicks
from ingestion.relevance import passes
from tests.test_routes import (Client, stack, users, _user_id, _new_job)  # noqa: F401

TITLES = ["Senior Product Manager", "Head of Product"]
LOCS = ["Tel Aviv"]
KW = ["product"]

CASES = [
    ("Senior Product Manager", "Tel Aviv, Israel"),       # passes
    ("Backend Engineer", "Herzliya, Israel"),             # title fails
    ("Head of Product", "London, UK"),                    # location fails
    ("Data Engineer", "Remote - US"),                     # both fail
    ("Product Manager", ""),                              # blank location
    ("Head of Product", "Israel"),
]


@pytest.mark.parametrize("title,loc", CASES)
def test_the_verdict_agrees_with_the_gate_it_explains(title, loc):
    assert (zeropicks.gate_verdict(title, loc, TITLES, LOCS, KW) == "") == passes(title, loc, TITLES, LOCS, KW)


def test_the_verdict_names_the_half_that_failed():
    assert zeropicks.gate_verdict("Backend Engineer", "Herzliya, Israel", TITLES, LOCS, KW) == "title"
    assert zeropicks.gate_verdict("Head of Product", "London, UK", TITLES, LOCS, KW) == "location"
    assert zeropicks.gate_verdict("Data Engineer", "Remote - US", TITLES, LOCS, KW) == "both"


def test_the_tally_counts_and_keeps_a_few_examples():
    t = zeropicks.Tally()
    for i in range(10):
        t.add("title", "Job %d" % i, "Tel Aviv")
    t.add("location", "Head of Product", "London")
    t.add("", "kept", "Tel Aviv")
    assert (t.dropped, t.title, t.location, t.both) == (11, 10, 1, 0)
    assert len(t.examples) == 6
    line = t.log_line(42, 0)
    assert "user 42 kept 0, dropped 11 (title 10, location 1, both 0)" in line


def test_the_admin_readout_lists_users_with_no_jobs_and_their_profile(stack, users):
    db = stack["db"]
    alice = _user_id(db, "alice@example.test")
    bob = _user_id(db, "bob@example.test")
    conn = db.get_db()
    conn.execute("UPDATE user_profiles SET job_titles=?, locations=?, seniority=? WHERE user_id=?",
                 (json.dumps(["Head of Product"]), json.dumps(["Tel Aviv"]), "senior", alice))
    conn.commit()
    conn.close()
    _new_job(db, bob)                       # bob has a job, so he is not listed
    t = zeropicks.Tally()
    t.add("title", "Backend Engineer", "Tel Aviv")
    zeropicks.remember(alice, t, 0)

    status, _loc, body = users["admin"].get("/api/admin/zero-picks?days=30")
    assert status == 200
    out = json.loads(body)
    ids = [u["user_id"] for u in out["users"]]
    assert alice in ids and bob not in ids
    a = next(u for u in out["users"] if u["user_id"] == alice)
    assert a["titles"] == ["Head of Product"] and a["locations"] == ["Tel Aviv"]
    assert a["seniority"] == "senior"
    assert a["last_gate"]["title"] == 1 and a["last_gate"]["kept"] == 0


def test_only_the_admin_can_read_it(stack, users):
    status, _loc, _body = users["a"].get("/api/admin/zero-picks")
    assert status == 403


def test_an_empty_first_search_alerts_the_owner_once(stack, users, monkeypatch):
    app = stack["app"]
    sent = []
    monkeypatch.setattr(app, "admin_alert_target", lambda: (1, "test"))
    monkeypatch.setattr(app, "deliver_notification", lambda uid, msg, **kw: sent.append((uid, msg)))
    uid = _user_id(stack["db"], "alice@example.test")
    app._alert_zero_first_search(uid)
    app._alert_zero_first_search(uid)
    assert len(sent) == 1 and "first search kept 0 picks" in sent[0][1]


def test_hebrew_profiles_get_one_english_request_and_a_dry_run_sends_nothing(stack, users):
    db = stack["db"]
    bob = _user_id(db, "bob@example.test")
    conn = db.get_db()
    conn.execute("UPDATE user_profiles SET job_titles=?, locations=? WHERE user_id=?",
                 (json.dumps(["מנהל מכירות B2B", "Sales Manager"]), json.dumps(["ירושלים"]), bob))
    conn.commit()
    sent = []
    dry = zeropicks.english_profile_run(conn, None, "https://x.test")
    assert any(u["user_id"] == bob for u in dry["would_send"]) and not sent
    out = zeropicks.english_profile_run(conn, lambda *a: sent.append(a), "https://x.test")
    assert [u["user_id"] for u in out["sent"]] == [bob]
    to, subject, body, _unsub = sent[0]
    assert to == "bob@example.test" and "מנהל מכירות B2B" in body and "ירושלים" in body
    assert "https://x.test/app?view=prefs" in body and "Sales Manager\n" not in body.split("Could you")[0]
    again = zeropicks.english_profile_run(conn, lambda *a: sent.append(a), "https://x.test")
    assert len(sent) == 1 and again["skipped"][0]["why"] == "already emailed"
    conn.close()


def test_the_admin_can_rerun_a_users_search(stack, users, monkeypatch):
    app = stack["app"]
    queued = []
    monkeypatch.setattr(app.jobqueue, "enqueue", lambda uid, kind, **kw: queued.append((uid, kind)) or 1)
    uid = _user_id(stack["db"], "alice@example.test")
    status, _l, body = users["admin"].post_json(f"/api/admin/users/{uid}/search", {})
    assert status == 200 and json.loads(body)["queued"] is True and queued == [(uid, "search")]
    status, _l, _b = users["a"].post_json(f"/api/admin/users/{uid}/search", {})
    assert status == 403
