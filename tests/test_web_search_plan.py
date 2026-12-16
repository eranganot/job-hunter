"""Web search: at most 3 searches, once a day per user (owner, 2026-12-13).

Since Gemini 3.x, every Google query Gemini runs is billed; the supplemental web
search ran up to 7 grounded prompts on every search - ~70% of the bill."""
import json
import socket

import boardsearch
import gemini
import websearchplan
from tests.test_first_matches import _new_user, mails  # noqa: F401
from tests.test_routes import stack, users  # noqa: F401

T = ["PM jobs in Tel Aviv", "Senior PM jobs in Tel Aviv", "Product Lead jobs in Tel Aviv", "x jobs in y"]
BROAD = "PM startup Israel site:greenhouse.io"


def test_web_search_is_off_by_default(monkeypatch):
    """Owner, 2026-12-16: little value for the money - off unless Railway turns it on."""
    monkeypatch.delenv("JH_WEB_SEARCH_QUERIES", raising=False)
    assert websearchplan.max_queries() == 0
    assert websearchplan.plan(T, BROAD) == []
    monkeypatch.setenv("JH_WEB_SEARCH_QUERIES", "not-a-number")
    assert websearchplan.plan(T, BROAD) == []


def test_two_titles_and_the_broad_ats_query(monkeypatch):
    monkeypatch.setenv("JH_WEB_SEARCH_QUERIES", "3")
    assert websearchplan.plan(T, BROAD) == T[:2] + [BROAD]
    assert websearchplan.plan(T, None) == T[:3]
    assert websearchplan.plan(T[:1], BROAD) == [T[0], BROAD]
    assert websearchplan.plan([], BROAD) == [BROAD]


def test_the_limit_is_a_railway_variable(monkeypatch):
    monkeypatch.setenv("JH_WEB_SEARCH_QUERIES", "1")
    assert websearchplan.plan(T, BROAD) == [T[0]]
    monkeypatch.setenv("JH_WEB_SEARCH_QUERIES", "0")
    assert websearchplan.plan(T, BROAD) == []


JOB = {"job_title": "Product Manager", "title": "Product Manager", "company": "Acme", "location": "Tel Aviv",
       "url": "https://boards.greenhouse.io/acme/jobs/1", "description": "PM", "full_description": "PM",
       "source": "greenhouse"}


def test_a_second_search_the_same_day_skips_the_web_search(stack, mails, monkeypatch):
    monkeypatch.setenv("JH_WEB_SEARCH_QUERIES", "3")    # switched on, as Railway would
    app = stack["app"]
    c, uid = _new_user(stack, "wsplan-1@example.test")
    c.post_json("/api/save-profile", {"job_titles": ["Product Manager", "Senior Product Manager", "Product Lead",
                                                     "Group Product Manager"],
                                      "keywords": ["B2B"], "locations": ["Tel Aviv"], "seniority": "Senior"})

    def no_net(*a, **k):
        raise OSError("no network in tests")
    monkeypatch.setattr(socket, "create_connection", no_net)
    monkeypatch.setattr(boardsearch, "search", lambda *a, **k: ([dict(JOB)], {
        "boards": 1, "asked": 1, "postings": 1, "by_ats": {}, "not_reached": 0, "seconds": 0}))
    calls = []
    monkeypatch.setattr(gemini, "generate", lambda *a, **k: calls.append(k.get("purpose")) or "[]")
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    app.run_job_search(uid)
    first = calls.count("web_search")
    assert first == 3                                   # was 4 titles + 1 broad = 5
    app.run_job_search(uid, by_user=True)
    assert calls.count("web_search") == first           # "search now" later that day: none
    assert any(p and p != "web_search" for p in calls)  # the rest of the search still ran


def test_a_search_runs_no_web_search_by_default_and_the_rest_still_runs(stack, mails, monkeypatch):
    monkeypatch.delenv("JH_WEB_SEARCH_QUERIES", raising=False)
    app = stack["app"]
    c, uid = _new_user(stack, "wsplan-off@example.test")
    c.post_json("/api/save-profile", {"job_titles": ["Product Manager", "Product Lead"],
                                      "keywords": ["B2B"], "locations": ["Tel Aviv"], "seniority": "Senior"})

    def no_net(*a, **k):
        raise OSError("no network in tests")
    monkeypatch.setattr(socket, "create_connection", no_net)
    monkeypatch.setattr(boardsearch, "search", lambda *a, **k: ([dict(JOB)], {
        "boards": 1, "asked": 1, "postings": 1, "by_ats": {}, "not_reached": 0, "seconds": 0}))
    calls = []
    monkeypatch.setattr(gemini, "generate", lambda *a, **k: calls.append(k.get("purpose")) or "[]")
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    app.run_job_search(uid)
    assert calls.count("web_search") == 0
    assert any(p and p != "web_search" for p in calls)  # scoring etc. still ran
