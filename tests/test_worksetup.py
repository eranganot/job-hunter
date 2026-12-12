"""Work setup - on-site / hybrid / remote (owner, 2026-12-12). The Faye fixture is
four real Comeet positions captured that day, including one whose Comeet field says
On-site while its text says "This position is hybrid to our office"."""
import json
import os

import descfill
import links
import worksetup

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "descfill", "comeet_board_faye.html")


def _faye():
    with open(FIX, encoding="utf-8") as f:
        page = f.read()
    links._COMEET_CACHE.clear()
    return {p["title"]: p for p in links.comeet_postings("withfaye/test", fetch=lambda u, t: (200, u, page))}


def test_comeet_keeps_the_employer_field():
    posts = _faye()
    assert posts["Office Manager"]["workplace_type"] == "On-site"
    assert posts["Head of Strategic Partnerships"]["workplace_type"] == "Remote"


def test_the_employer_field_wins_except_onsite_over_a_hybrid_text():
    posts = _faye()
    got = {t: worksetup.detect(dict(p, full_description=p["description"])) for t, p in posts.items()}
    assert got["Office Manager"] == "onsite"
    assert got["Head of Strategic Partnerships"] == "remote"
    assert got["Senior Backend Engineer"] == "hybrid"
    assert got["Claims Experience Specialist - Richmond, VA"] == "hybrid"   # text: "This position is hybrid..."


def test_location_and_text_when_there_is_no_field():
    assert worksetup.detect({"title": "Data Analyst", "location": "Tel Aviv (Hybrid)"}) == "hybrid"
    assert worksetup.detect({"title": "Data Analyst", "location": "Israel - Remote"}) == "remote"
    assert worksetup.detect({"title": "PM", "full_description": "This is a hybrid role, 3 days a week in our office."}) == "hybrid"
    assert worksetup.detect({"title": "PM", "full_description": "We offer a fully remote position."}) == "remote"
    assert worksetup.detect({"title": "PM", "full_description": "Experience with hybrid cloud and remote sensing."}) == ""
    assert worksetup.detect({"title": "PM", "full_description": "Great team, great product."}) == ""


def test_clean_choice():
    assert worksetup.clean('["hybrid","remote"]') == ["hybrid", "remote"]
    assert worksetup.clean('["onsite","hybrid","remote"]') == []      # all = any
    assert worksetup.clean("") == [] and worksetup.clean('["nonsense"]') == []


def test_keep_drops_only_a_stated_setup_the_user_did_not_pick():
    jobs = [{"title": "A", "workplace_type": "On-site"},
            {"title": "B", "workplace_type": "Hybrid"},
            {"title": "C", "workplace_type": "Remote"},
            {"title": "D"}]
    kept = worksetup.keep([dict(j) for j in jobs], ["hybrid", "remote"])
    assert [j["title"] for j in kept] == ["B", "C", "D"]
    assert [j["work_setup"] for j in kept] == ["hybrid", "remote", ""]
    assert len(worksetup.keep([dict(j) for j in jobs], [])) == 4       # no choice: all kept


def test_unstated_ranks_lower_only_when_onsite_is_not_picked():
    unstated = {"work_setup": ""}
    assert worksetup.penalty(unstated, ["hybrid", "remote"]) == worksetup.SETUP_PENALTY
    assert worksetup.penalty(unstated, ["onsite", "hybrid"]) == 0
    assert worksetup.penalty(unstated, []) == 0
    assert worksetup.penalty({"work_setup": "hybrid"}, ["hybrid"]) == 0


# ── a real search run ────────────────────────────────────────────────────────

import socket

import pytest

import boardsearch
import gemini
from tests.test_first_matches import _me, _new_user, mails  # noqa: F401,E402
from tests.test_routes import stack, users  # noqa: F401,E402


def _board(n, **kw):
    return dict({"job_title": "QA Engineer", "title": "QA Engineer", "company": "Acme %d" % n, "location": "Tel Aviv",
                 "url": "https://boards.greenhouse.io/acme%d/jobs/%d" % (n, n), "description": "QA",
                 "full_description": "QA", "source": "greenhouse"}, **kw)


def _run(stack, monkeypatch, email, setups):
    c, uid = _new_user(stack, email)
    body = {"job_titles": ["QA Engineer"], "keywords": ["Selenium"], "locations": ["Tel Aviv"]}
    if setups is not None:
        body["work_setups"] = setups
    assert c.post_json("/api/save-profile", body)[0] == 200
    assert json.loads(_me(c)["work_setups"]) == worksetup.clean(setups or [])

    def no_net(*a, **k):
        raise OSError("no network in tests")
    monkeypatch.setattr(socket, "create_connection", no_net)
    jobs = [_board(1, workplace_type="On-site"), _board(2, workplace_type="Hybrid"),
            _board(3, workplace_type="Remote"), _board(4)]
    monkeypatch.setattr(boardsearch, "search", lambda *a, **k: ([dict(j) for j in jobs], {
        "boards": 1, "asked": 1, "postings": 4, "by_ats": {}, "not_reached": 0, "seconds": 0}))

    def ai(*a, **k):
        sent = json.dumps([a, k], default=str)
        kept = [dict(j, candidate_score=80, match_score=80, fit_reason="ok") for j in jobs if j["url"] in sent]
        return json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(kept)}]}}]})
    monkeypatch.setattr(gemini, "generate", ai)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    stack["app"].run_job_search(uid)
    db = stack["db"].get_db()
    try:
        return c, {r["company"]: (r["work_setup"], r["setup_penalty"]) for r in
                   db.execute("SELECT company, work_setup, setup_penalty FROM jobs WHERE user_id=?", (uid,))}
    finally:
        db.close()


def test_a_search_with_no_choice_keeps_all_and_labels_them(stack, mails, monkeypatch):
    _c, got = _run(stack, monkeypatch, "ws-1@example.test", None)
    assert got == {"Acme 1": ("onsite", 0), "Acme 2": ("hybrid", 0), "Acme 3": ("remote", 0), "Acme 4": ("", 0)}


def test_a_search_drops_a_stated_setup_and_ranks_unstated_lower(stack, mails, monkeypatch):
    _c, got = _run(stack, monkeypatch, "ws-2@example.test", ["hybrid", "remote"])
    assert got == {"Acme 2": ("hybrid", 0), "Acme 3": ("remote", 0), "Acme 4": ("", worksetup.SETUP_PENALTY)}


def test_a_bad_choice_is_refused(stack, mails):
    c, _uid = _new_user(stack, "ws-3@example.test")
    assert c.post_json("/api/save-profile", {"work_setups": ["hybrid"]})[0] == 200
    assert c.post_json("/api/save-profile", {"work_setups": ["beach"]})[0] == 400
    assert c.post_json("/api/save-profile", {"work_setups": "hybrid"})[0] == 400
    assert c.post_json("/api/save-profile", {"keywords": ["SQL"]})[0] == 200
    assert json.loads(_me(c)["work_setups"]) == ["hybrid"]
