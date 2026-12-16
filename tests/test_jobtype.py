"""Full-time / part-time / temporary (2026-12-07): reading a job's type, and a real
search run leaving out what the user did not choose."""
import json
import socket

import pytest

import boardsearch
import gemini
import jobtype
import links
from jobtype import FULL, PART, TEMP
from tests.test_first_matches import _me, _new_user, mails  # noqa: F401
from tests.test_routes import Client, stack, users  # noqa: F401


def _t(title="Engineer", declared="", text=""):
    return jobtype.types_of({"title": title, "employment_type": declared, "full_description": text})


@pytest.mark.parametrize("declared,want", [
    ("Full-time", {FULL}), ("FullTime", {FULL}), ("FULL_TIME", {FULL}), ("Part-time", {PART}), ("PartTime", {PART}),
    ("Temporary", {TEMP}), ("Contract", {TEMP}), ("CONTRACTOR", {TEMP}), ("Full-time, Part-time", {FULL, PART}),
    ("Full-time, Contract", {TEMP}), ("permanent contract", {FULL}), ("Hourly", {FULL, PART}),
    ("Intern", set()), ("Other", set()), ("", set())])
def test_what_sources_call_it(declared, want):
    assert _t(declared=declared) == want


@pytest.mark.parametrize("title,want", [
    ("PPC Specialist (part-time, 60%)", {PART}), ("Student/ Part time Marcom Specialist", {PART}),
    ("Marketing Manager (9-Month Maternity Cover)", {TEMP}), ("יוצר/ת תוכן דיגיטלי - פרילנס", {TEMP}),
    ("מנהל/ת משרד - החלפת חל\"ד", {TEMP}), ("מנהל/ת חשבונות משרה חלקית", {PART}), ("Data Analyst - Contract", {TEMP}),
    ("Designer (Contract)", {TEMP}), ("Contract Manager", set()), ("Smart Contract Engineer", set()),
    ("Senior Manager, Contracts", set()), ("Freelancer Success Manager", set()), ("Maternity Ward Nurse", set()),
    ("Template Designer", set())])
def test_titles(title, want):
    assert _t(title) == want


@pytest.mark.parametrize("text,want", [
    ("This is a part-time position, 3 days a week.", {PART}), ("היקף משרה: משרה חלקית", {PART}),
    ("Part-time role with the option of full-time", {PART, FULL}), ("A 50% position in our Haifa office", {PART}),
    ("We are looking for a maternity leave replacement", {TEMP}), ("6-month contract, hybrid", {TEMP}),
    ("דרוש/ה להחלפה לחופשת לידה", {TEMP}), ("This is a fixed-term contract", {TEMP}),
    # ordinary words that say nothing about the job's type
    ("Own contract negotiation and contract management", set()), ("Create temporary files and tables", set()),
    ("18 weeks of maternity leave for all employees", set()), ("Benefits for full-time and part-time employees", set()),
    ("This is not a contract position", set()), ("Grew revenue 50% in 12 months", set())])
def test_text(text, want):
    assert _t(text=text) == want


def test_a_maternity_cover_left_on_full_time_is_temporary():
    assert _t("HR Manager", "Full-time", "Maternity leave cover for 8 months") == {TEMP}
    assert _t("Designer (part-time)", "Full-time") == {PART}


def test_the_owners_rules():
    unstated, part = {"title": "Designer"}, {"title": "Designer", "employment_type": "Part-time"}
    assert jobtype.keep([unstated, part], []) == [unstated, part]            # nothing chosen: any type
    assert jobtype.keep([unstated, part], [FULL]) == [unstated]              # not stated = full-time
    assert jobtype.keep([unstated, part], [PART, TEMP]) == [part]
    assert jobtype.keep([unstated, part], [FULL, PART]) == [unstated, part]


def test_search_words():
    assert jobtype.queries(["A", "B"], []) == jobtype.queries(["A", "B"], list(jobtype.ALL)) == ["A", "B"]
    assert jobtype.queries(["A"], [FULL]) == ["A"]
    assert jobtype.queries(["A"], [PART]) == ["part time A"]
    assert jobtype.queries(["A"], [FULL, TEMP]) == ["A", "temporary A"]


LI_PAGE = ('<h3 class="description__job-criteria-subheader">\n Employment type\n </h3>\n'
           '<span class="description__job-criteria-text description__job-criteria-text--criteria">\n Part-time\n </span>')


def test_linkedin_type_is_read_from_the_posting():
    a = {"title": "Designer", "url": "https://il.linkedin.com/jobs/view/designer-at-x-4482103255"}
    known = {"title": "Designer", "url": "https://il.linkedin.com/jobs/view/designer-at-y-4482103256"}
    down = {"title": "Designer", "url": "https://il.linkedin.com/jobs/view/designer-at-z-4482103257"}
    asked = []

    def fetch(url):
        asked.append(url)
        if url.endswith("57"):
            raise OSError("429")
        return LI_PAGE
    got = jobtype.fill_linkedin([a, known, down, {"title": "D", "url": "https://x.test/1"}], fetch, {known["url"]})
    assert got == (2, 1) and len(asked) == 2
    assert a["employment_type"] == "Part-time" and "employment_type" not in down


def test_the_type_survives_dedup_and_the_comeet_board():
    from ingestion import deduplicate_raw
    out = deduplicate_raw([{"title": "QA", "company": "Acme", "url": "https://a.test/1", "employment_type": "Part-time"},
                           {"title": "QA", "company": "Acme", "url": "https://boards.greenhouse.io/acme/jobs/1",
                            "full_description": "longer text"}])
    assert [j["employment_type"] for j in out] == ["Part-time"]
    links._COMEET_CACHE.clear()
    page = "COMPANY_POSITIONS_DATA = " + json.dumps(
        [{"name": "QA", "url_active_page": "https://a.test/2", "location": None, "employment_type": "Part-time"}]) + ";"
    assert links.comeet_postings("jt/1.1", fetch=lambda u, t: (200, u, page))[0]["employment_type"] == "Part-time"


def _board(n, **kw):
    return dict({"job_title": "QA Engineer", "title": "QA Engineer", "company": "Acme %d" % n, "location": "Tel Aviv",
                 "url": "https://boards.greenhouse.io/acme%d/jobs/%d" % (n, n), "description": "QA",
                 "full_description": "QA", "source": "greenhouse"}, **kw)


def _search(stack, monkeypatch, email, types):
    c, uid = _new_user(stack, email)
    body = {"job_titles": ["QA Engineer"], "keywords": ["Selenium"], "locations": ["Tel Aviv"]}
    if types is not None:
        body["job_types"] = types
    assert c.post_json("/api/save-profile", body)[0] == 200
    assert json.loads(_me(c)["job_types"]) == jobtype.clean(types or [])

    def no_net(*a, **k):
        raise OSError("no network in tests")
    monkeypatch.setattr(socket, "create_connection", no_net)
    jobs = [_board(1), _board(2, employment_type="Part-time"), _board(3, employment_type="Contract")]
    monkeypatch.setattr(boardsearch, "search", lambda *a, **k: ([dict(j) for j in jobs], {
        "boards": 1, "asked": 1, "postings": 3, "by_ats": {}, "not_reached": 0, "seconds": 0}))
    sent = []

    def ai(*a, **k):
        sent.append(json.dumps([a, k], default=str))
        kept = [dict(j, candidate_score=80, match_score=80, fit_reason="ok") for j in jobs if j["url"] in sent[-1]]
        return json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(kept)}]}}]})
    monkeypatch.setattr(gemini, "generate", ai)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("JH_WEB_SEARCH_QUERIES", "3")   # web search is off by default since 2026-12-16
    stack["app"].run_job_search(uid)
    db = stack["db"].get_db()
    try:
        got = {r["company"] for r in db.execute("SELECT company FROM jobs WHERE user_id=?", (uid,)).fetchall()}
    finally:
        db.close()
    return got, "\n".join(sent)


@pytest.mark.parametrize("n,types,want", [
    (1, None, {"Acme 1", "Acme 2", "Acme 3"}), (2, [], {"Acme 1", "Acme 2", "Acme 3"}),
    (3, ["full_time"], {"Acme 1"}), (4, ["part_time"], {"Acme 2"}), (5, ["temporary", "part_time"], {"Acme 2", "Acme 3"})])
def test_a_search_brings_only_the_chosen_types(stack, mails, monkeypatch, n, types, want):
    got, sent = _search(stack, monkeypatch, "jt-%d@example.test" % n, types)
    assert got == want
    assert ("as the posting states" in sent) == bool(types)      # no choice: the same prompts as before


def test_an_unknown_type_is_refused_and_other_saves_leave_the_choice(stack, mails):
    c, _uid = _new_user(stack, "jt-9@example.test")
    assert c.post_json("/api/save-profile", {"job_types": ["part_time", "full_time"]})[0] == 200
    assert c.post_json("/api/save-profile", {"job_types": ["nights"]})[0] == 400
    assert c.post_json("/api/save-profile", {"job_types": "part_time"})[0] == 400
    assert c.post_json("/api/save-profile", {"keywords": ["SQL"]})[0] == 200
    assert json.loads(_me(c)["job_types"]) == ["full_time", "part_time"]
