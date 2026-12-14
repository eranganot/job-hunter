"""Job descriptions (2026-12-08): a user's LinkedIn 6/6 and Comeet 3/3 open jobs had
no description, so no card opened one. The Comeet and SmartRecruiters fixtures are
real responses captured that day (trimmed to two positions / one posting); the
LinkedIn page could not be fetched from the workspace (LinkedIn answers it with a
bot check), so its test uses the guest page's known markup and the fix is verified
against production data after deploy."""
import json
import os
import sqlite3

import descfill
import links

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "descfill")


def _read(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


# ── Comeet: the board data already had the text ───────────────────────────────

def test_comeet_postings_keep_the_description_from_the_board_data():
    page = _read("comeet_board_coralogix.html")
    links._COMEET_CACHE.clear()
    posts = links.comeet_postings("coralogix/test", fetch=lambda url, t: (200, url, page))
    assert len(posts) == 2
    for p in posts:
        assert len(p["description"]) >= descfill.MIN_CHARS
        assert "<" not in p["description"]            # plain text, not HTML
        assert p["description"].strip().lower() != p["title"].strip().lower()
    assert "Description" in posts[0]["description"] and "Requirements" in posts[0]["description"]


def test_a_comeet_position_without_details_gives_no_description():
    assert descfill.comeet_description({"name": "x", "custom_fields": {}}) == ""
    assert descfill.comeet_description({"name": "x"}) == ""


# ── SmartRecruiters: one GET of the posting ───────────────────────────────────

def test_smartrecruiters_posting_text():
    posting = json.loads(_read("smartrecruiters_posting_wix.json"))
    text = descfill.smartrecruiters_description(posting)
    assert len(text) > 1000 and "<" not in text


def test_fill_reads_smartrecruiters_jobs_that_have_only_a_title():
    posting = json.loads(_read("smartrecruiters_posting_wix.json"))
    asked = []
    job = {"job_title": "Product Designer", "description": "Product Designer",
           "full_description": "Product Designer",
           "url": "https://jobs.smartrecruiters.com/Wix2/744000165930769"}
    st = descfill.fill([job], li_fetch=None, get_json=lambda u: asked.append(u) or posting)
    assert asked == ["https://api.smartrecruiters.com/v1/companies/Wix2/postings/744000165930769"]
    assert st["filled"] == 1 and st["by"] == {"smartrecruiters": 1}
    assert len(job["full_description"]) > 1000 and len(job["description"]) <= 300


# ── LinkedIn: the job's own guest page ────────────────────────────────────────

LI_PAGE = ('<section class="show-more-less-html" data-max-lines="5">'
           '<div class="show-more-less-html__markup show-more-less-html__markup--clamp-after-5 relative overflow-hidden">'
           '<strong>About the job</strong><br><br>We are looking for a part-time Data Analyst to join our team '
           'in Tel Aviv.<ul><li>3+ years with SQL</li><li>Python</li></ul></div></section>'
           '<h3 class="description__job-criteria-subheader">\n Employment type\n </h3>\n'
           '<span class="description__job-criteria-text description__job-criteria-text--criteria">\n Part-time\n </span>')


def test_linkedin_description_from_the_guest_page():
    text = descfill.linkedin_description(LI_PAGE)
    assert text.startswith("About the job") and "3+ years with SQL" in text and "<" not in text


def test_fill_linkedin_sets_description_and_employment_type_from_one_page():
    seen = []
    job = {"job_title": "Data Analyst", "description": "", "source": "linkedin",
           "url": "https://il.linkedin.com/jobs/view/data-analyst-at-acme-4123456789"}
    st = descfill.fill([job], li_fetch=lambda u: seen.append(u) or LI_PAGE, get_json=None)
    assert seen == ["https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4123456789"]
    assert st["filled"] == 1 and "part-time Data Analyst" in job["full_description"]
    assert job["employment_type"] == "Part-time"        # jobtype.fill_linkedin will skip it


def test_fill_leaves_jobs_that_have_a_description_and_known_urls_alone():
    calls = []
    long_text = "A real description. " * 10
    jobs = [{"job_title": "A", "full_description": long_text, "url": "https://www.linkedin.com/jobs/view/1234567"},
            {"job_title": "B", "description": "", "url": "https://www.linkedin.com/jobs/view/7654321"},
            {"job_title": "C", "description": "", "url": "https://boards.greenhouse.io/x/jobs/1"}]
    st = descfill.fill(jobs, li_fetch=lambda u: calls.append(u) or "", get_json=None,
                       skip_urls={"https://www.linkedin.com/jobs/view/7654321"})
    assert calls == [] and st["asked"] == 0


def test_a_failing_page_leaves_the_job_as_it_was():
    def boom(_url):
        raise OSError("429")
    job = {"job_title": "Data Analyst", "description": "", "url": "https://www.linkedin.com/jobs/view/4123456789"}
    st = descfill.fill([job], li_fetch=boom, get_json=None)
    assert st["failed"] == 1 and st["filled"] == 0 and job["description"] == ""


def test_title_only_counts_as_missing():
    assert descfill.missing({"title": "Data Analyst", "full_description": "Data Analyst"})
    assert descfill.missing({"title": "Data Analyst", "description": ""})
    assert not descfill.missing({"title": "Data Analyst", "full_description": "x" * 200})


# ── stored jobs ───────────────────────────────────────────────────────────────

def _db(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def test_backfill_updates_open_title_only_jobs(tmp_path):
    path = str(tmp_path / "jobs.db")
    c = _db(path)
    c.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, user_id INT, title TEXT, company TEXT, url TEXT, "
              "source TEXT, status TEXT, description TEXT, full_description TEXT)")
    c.executemany("INSERT INTO jobs (user_id,title,company,url,source,status,description,full_description) "
                  "VALUES (1,?,?,?,?,?,?,?)", [
        ("Data Analyst", "Acme", "https://www.linkedin.com/jobs/view/4123456789", "linkedin", "new", "", ""),
        ("Data Analyst", "Acme", "https://www.linkedin.com/jobs/view/4999999999", "linkedin", "rejected", "", ""),
        ("Designer", "Wix", "https://jobs.smartrecruiters.com/Wix2/744000165930769", "board-smartrecruiters",
         "approved", "Designer", "Designer"),
    ])
    c.commit()
    c.close()
    posting = json.loads(_read("smartrecruiters_posting_wix.json"))
    st = descfill.backfill(lambda: _db(path), li_fetch=lambda u: LI_PAGE, get_json=lambda u: posting,
                           comeet_postings=lambda ref: [])
    assert st["filled"] == 2
    rows = {r["url"]: dict(r) for r in _db(path).execute("SELECT * FROM jobs")}
    assert "part-time Data Analyst" in rows["https://www.linkedin.com/jobs/view/4123456789"]["full_description"]
    assert rows["https://www.linkedin.com/jobs/view/4999999999"]["full_description"] == ""   # passed: untouched
    assert len(rows["https://jobs.smartrecruiters.com/Wix2/744000165930769"]["full_description"]) > 1000


def test_backfill_reaches_stored_comeet_jobs_through_their_board(tmp_path, monkeypatch):
    import boardsearch
    page = _read("comeet_board_coralogix.html")
    links._COMEET_CACHE.clear()
    posts = links.comeet_postings("coralogix/06.004", fetch=lambda url, t: (200, url, page))
    path = str(tmp_path / "jobs.db")
    c = _db(path)
    c.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, user_id INT, title TEXT, company TEXT, url TEXT, "
              "source TEXT, status TEXT, description TEXT, full_description TEXT)")
    c.execute("INSERT INTO jobs (user_id,title,company,url,source,status,description,full_description) "
              "VALUES (1,?,?,?,'board-comeet','new',?,?)",
              (posts[0]["title"], "Coralogix", posts[0]["url"], posts[0]["title"], posts[0]["title"]))
    c.commit()
    c.close()
    monkeypatch.setattr(boardsearch, "known_boards", lambda get_db: [("comeet", "coralogix/06.004", "Coralogix")])
    st = descfill.backfill(lambda: _db(path), li_fetch=None, get_json=None,
                           comeet_postings=lambda ref: posts if ref == "coralogix/06.004" else [])
    assert st["by"] == {"comeet": 1}
    row = _db(path).execute("SELECT full_description FROM jobs").fetchone()
    assert row[0] == posts[0]["description"]
