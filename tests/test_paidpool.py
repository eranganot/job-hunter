"""paidpool.py - the shared paid-source pool and its free-tier guard (2026-11-09).

The owner: "make sure that you will not pass the free tier". What must hold:
the cap never exceeds the free allowance; spend is reserved before a call and
only fits under the cap; a 4xx gives the reservation back, a timeout keeps it;
the month is spread over its days; each source runs once a day; nothing is
fetched per user."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import migrations
import paidpool

NOW = datetime(2026, 11, 9, 10, 0, 0, tzinfo=timezone.utc)      # 12:00 in Israel


@pytest.fixture
def conn(monkeypatch):
    for s in paidpool.SOURCES.values():
        for k in s["keys"]:
            monkeypatch.delenv(k, raising=False)
    for n in paidpool.SOURCES:
        monkeypatch.delenv("JH_POOL_CAP_%s" % n.upper(), raising=False)
    monkeypatch.delenv("JH_POOL_ALLOW_ABOVE_FREE", raising=False)
    monkeypatch.setenv("JH_PAID_POOL_SOURCES", ",".join(paidpool.SOURCES))
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    migrations.run(c)
    c.execute("INSERT INTO users (id, name, email, password_hash, salt, created_date, role, plan) "
              "VALUES (1,'a','a@x.test','h','s','2026-11-01','user','beta')")
    c.execute("INSERT INTO users (id, name, email, password_hash, salt, created_date, role, plan) "
              "VALUES (2,'b','b@x.test','h','s','2026-11-01','user','free')")
    c.execute("INSERT INTO user_profiles (user_id, job_titles) VALUES (1, ?)",
              (json.dumps(["Head of Product", "Director of Product"]),))
    c.execute("INSERT INTO user_profiles (user_id, job_titles) VALUES (2, ?)",
              (json.dumps(["Data Analyst"]),))
    c.commit()
    yield c
    c.close()


class _NoClose:
    def __init__(self, c):
        self.c = c

    def __getattr__(self, n):
        return getattr(self.c, n)

    def close(self):
        pass


def _fake(jobs=None, exc=None, seen=None):
    def f(titles, limit):
        if seen is not None:
            seen.append((titles, limit))
        if exc:
            raise exc
        return (jobs or [])[:limit]
    return f


def _jobs(n, prefix="j"):
    return [{"provider_job_id": "%s%d" % (prefix, i), "title": "Head of Product %d" % i,
             "company": "Acme", "location": "Tel Aviv, Israel",
             "url": "https://acme.example/jobs/%s%d" % (prefix, i), "description": "", "posted_at": ""}
            for i in range(n)]


# ── the cap ────────────────────────────────────────────────────────────────

def test_caps_never_exceed_the_free_allowance(monkeypatch):
    assert paidpool.cap("theirstack") == 180 and paidpool.cap("hirebase") == 450
    monkeypatch.setenv("JH_POOL_CAP_THEIRSTACK", "5000")
    assert paidpool.cap("theirstack") == 200                      # clamped to the free 200
    monkeypatch.setenv("JH_POOL_ALLOW_ABOVE_FREE", "1")
    assert paidpool.cap("theirstack") == 5000                     # only with an explicit opt-in
    for s in paidpool.SOURCES.values():
        assert s["default_cap"] <= s["hard_limit"]
    assert paidpool.cap("fantastic") == 450                        # trial: 500 per period


def test_reserve_refuses_anything_past_the_cap(conn):
    assert paidpool.reserve(conn, "theirstack", 170, NOW)
    assert not paidpool.reserve(conn, "theirstack", 11, NOW)      # 181 > 180
    assert paidpool.reserve(conn, "theirstack", 10, NOW)
    assert paidpool.spent(conn, "theirstack", NOW) == 180
    assert paidpool.budget_today(conn, "theirstack", NOW) == 0


def test_the_cycle_is_spread_over_its_days(conn):
    # TheirStack's cycle is Oct 28 - Nov 28: 180 over 19 days -> 9 today, not the whole cap
    assert paidpool.budget_today(conn, "theirstack", NOW) == 9
    # Hirebase's is the calendar month: 450 over 22 days -> 20
    assert paidpool.budget_today(conn, "hirebase", NOW) == 20


def test_each_provider_has_the_billing_cycle_its_dashboard_shows():
    """Read off each dashboard on 2026-11-09. A ledger on calendar months would
    let the pool spend two of its "months" inside one TheirStack cycle."""
    d = lambda *a: datetime(*a).date()
    assert paidpool._cycle_bounds("theirstack", NOW) == (d(2026, 10, 28), d(2026, 11, 28))
    assert paidpool._cycle_bounds("apify", NOW) == (d(2026, 10, 29), d(2026, 11, 29))
    assert paidpool._cycle_bounds("fantastic", NOW) == (d(2026, 11, 9), d(2026, 12, 9))
    assert paidpool._cycle_bounds("hirebase", NOW) == (d(2026, 11, 1), d(2026, 12, 1))
    # the cycle turns on its own day, not on the 1st
    late = datetime(2026, 11, 28, 1, 0, tzinfo=timezone.utc)
    assert paidpool._cycle_bounds("theirstack", late) == (d(2026, 11, 28), d(2026, 12, 28))
    assert paidpool._cycle("theirstack", late) != paidpool._cycle("theirstack", NOW)
    assert paidpool._cycle("hirebase", NOW) == "2026-11"           # same key as before cycles
    # day 29 in February clamps to its last day
    feb = datetime(2027, 2, 15, tzinfo=timezone.utc)
    assert paidpool._cycle_bounds("apify", feb) == (d(2027, 1, 29), d(2027, 2, 28))


def test_spend_in_one_cycle_does_not_count_against_the_next(conn):
    assert paidpool.reserve(conn, "theirstack", 180, NOW)
    assert paidpool.budget_today(conn, "theirstack", NOW) == 0
    nxt = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)
    assert paidpool.spent(conn, "theirstack", nxt) == 0 and paidpool.budget_today(conn, "theirstack", nxt) > 0
    # ...and the calendar month turning over does NOT reset TheirStack mid-cycle
    dec1 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    assert paidpool.reserve(conn, "theirstack", 170, nxt)
    assert not paidpool.reserve(conn, "theirstack", 11, dec1)


# ── one run ────────────────────────────────────────────────────────────────

def test_a_run_bills_only_what_came_back_and_fills_the_pool(conn, monkeypatch):
    monkeypatch.setenv("THEIRSTACK_API_KEY", "k")
    seen = []
    res = paidpool.run_source(conn, "theirstack", NOW, {"theirstack": _fake(_jobs(3), seen=seen)})
    assert res["status"] == "ok" and res["fetched"] == 3 and res["added"] == 3
    assert seen[0][1] == 9                                        # asked for today's budget
    assert "Head of Product" in seen[0][0] and "Data Analyst" not in seen[0][0]   # Free user excluded
    assert paidpool.spent(conn, "theirstack", NOW) == 3           # reserved 8, settled to 3
    assert len(paidpool.jobs_for_search(conn, NOW)) == 3


def test_a_4xx_gives_the_reservation_back_a_timeout_keeps_it(conn, monkeypatch):
    monkeypatch.setenv("HIREBASE_API_KEY", "k")
    res = paidpool.run_source(conn, "hirebase", NOW,
                              {"hirebase": _fake(exc=paidpool.SourceError("HTTP 401 bad key", 401))})
    assert res["status"] == "error" and paidpool.spent(conn, "hirebase", NOW) == 0
    res = paidpool.run_source(conn, "hirebase", NOW,
                              {"hirebase": _fake(exc=paidpool.SourceError("TimeoutError: timed out"))})
    assert res["status"] == "error" and paidpool.spent(conn, "hirebase", NOW) == 20   # assume billed


def test_no_key_spends_nothing(conn):
    res = paidpool.run_source(conn, "theirstack", NOW, {"theirstack": _fake(_jobs(3))})
    assert res["status"] == "no_key" and paidpool.spent(conn, "theirstack", NOW) == 0


# ── the daily schedule ─────────────────────────────────────────────────────

def test_each_source_runs_once_a_day_and_not_before_six(conn, monkeypatch):
    monkeypatch.setenv("THEIRSTACK_API_KEY", "k")
    calls = []
    fetchers = {n: _fake(_jobs(2, n), seen=calls) for n in paidpool.SOURCES}
    get = lambda: _NoClose(conn)
    early = datetime(2026, 11, 9, 2, 0, tzinfo=timezone.utc)      # 04:00 Israel
    assert paidpool.run_daily(get, early, fetchers) == {}
    out = paidpool.run_daily(get, NOW, fetchers)
    assert out["theirstack"]["status"] == "ok" and out["hirebase"]["status"] == "no_key"
    assert len(calls) == 1
    paidpool.run_daily(get, NOW, fetchers)                        # same day: nothing again
    assert len(calls) == 1
    # a key added later the same day starts that source on the next tick
    monkeypatch.setenv("HIREBASE_API_KEY", "k")
    paidpool.run_daily(get, NOW, fetchers)
    assert len(calls) == 2


def test_the_status_block_for_health(conn, monkeypatch):
    monkeypatch.setenv("THEIRSTACK_API_KEY", "secret-value")
    paidpool.run_source(conn, "theirstack", NOW, {"theirstack": _fake(_jobs(2))})
    st = paidpool.status(conn, NOW)
    assert st["theirstack"]["key"] is True and st["theirstack"]["month_used"] == 2
    assert st["theirstack"]["month_cap"] == 180 and st["theirstack"]["free_allowance"] == 200
    assert st["theirstack"]["cycle"] == "2026-10-28 to 2026-11-28"
    assert st["fantastic"]["month_cap"] == 450 and st["fantastic"]["free_allowance"] == 500
    assert "secret-value" not in json.dumps(st)


# ── each provider's payload, as documented ────────────────────────────────

def _stub_http(monkeypatch, payload, seen):
    def fake(method, url, headers=None, body=None, timeout=None):
        seen.append({"method": method, "url": url, "headers": headers, "body": body})
        return payload
    monkeypatch.setattr(paidpool, "_http", fake)


def test_theirstack_request_and_parse(monkeypatch):
    monkeypatch.setenv("THEIRSTACK_API_KEY", "tk")
    seen = []
    _stub_http(monkeypatch, {"data": [{"id": 7, "job_title": "Head of Product", "company": "Acme",
                                       "location": "Tel Aviv", "final_url": "https://acme.example/7",
                                       "date_posted": "2026-11-08"}]}, seen)
    out = paidpool._fetch_theirstack(["Head of Product"], 8)
    b = seen[0]["body"]
    assert b["limit"] == 8 and b["job_country_code_or"] == ["IL"] and b["posted_at_max_age_days"] == 3
    assert seen[0]["headers"]["Authorization"] == "Bearer tk"
    assert out[0]["url"] == "https://acme.example/7" and out[0]["provider_job_id"] == "7"


def test_hirebase_request_and_parse(monkeypatch):
    monkeypatch.setenv("HIREBASE_API_KEY", "hk")
    seen = []
    _stub_http(monkeypatch, {"jobs": [{"_id": "abc", "job_title": "Director of Product",
                                       "company_name": "Beta Ltd", "application_link": "https://beta.example/apply",
                                       "locations": [{"city": "Herzliya", "country": "Israel"}],
                                       "date_posted": "2026-11-07"}]}, seen)
    out = paidpool._fetch_hirebase(["Director of Product"], 20)
    b = seen[0]["body"]
    assert b["geo_locations"] == [{"country": "Israel"}] and b["limit"] == 20 and b["days_ago"] == 3
    assert seen[0]["headers"]["x-api-key"] == "hk"
    assert out[0] == {"provider_job_id": "abc", "title": "Director of Product", "company": "Beta Ltd",
                      "location": "Herzliya, Israel", "url": "https://beta.example/apply",
                      "description": "", "posted_at": "2026-11-07", "employment_type": ""}


def test_fantastic_request_and_parse(monkeypatch):
    monkeypatch.setenv("FANTASTIC_JOBS_API_KEY", "fk")
    seen = []
    _stub_http(monkeypatch, [{"id": 991, "title": "VP Product", "organization": "Gamma",
                              "url": "https://boards.greenhouse.io/gamma/1",
                              "locations_derived": ["Tel Aviv-Yafo, Israel"], "date_posted": "2026-11-09T05:00:00"}], seen)
    out = paidpool._fetch_fantastic(["VP Product", "Head of Product"], 15)
    u = seen[0]["url"]
    assert u.startswith("https://data.fantastic.jobs/v1/active-ats?")
    assert "time_frame=24h" in u and "location=Israel" in u and "limit=15" in u
    assert "%22Head+of+Product%22" in u                           # phrase-quoted, OR-joined
    assert seen[0]["headers"]["Authorization"] == "Bearer fk"
    assert out[0]["company"] == "Gamma" and out[0]["posted_at"] == "2026-11-09"


@pytest.mark.parametrize("fields, want", [
    # both present (until 2027-02-22): the new field wins
    ({"locations_normalized": ["Herzliya, Tel Aviv, Israel"],
      "locations_derived": ["Herzliya, Tel-Aviv District, Israel"]}, "Herzliya, Tel Aviv, Israel"),
    # after the removal: the city must not silently become plain "Israel"
    ({"locations_normalized": ["Haifa, Haifa, Israel"]}, "Haifa, Haifa, Israel"),
    ({"locations_normalized": None, "locations_derived": ["Tel Aviv-Yafo, Israel"]}, "Tel Aviv-Yafo, Israel"),
    ({"locations_normalized": None}, "Israel"),
])
def test_fantastic_reads_the_normalized_location(monkeypatch, fields, want):
    monkeypatch.setenv("FANTASTIC_JOBS_API_KEY", "fk")
    _stub_http(monkeypatch, [dict({"id": 1, "title": "VP Product", "url": "https://x.example/1"}, **fields)], [])
    assert paidpool._fetch_fantastic(["VP Product"], 5)[0]["location"] == want


def test_fantastic_key_alias_is_accepted(monkeypatch):
    monkeypatch.delenv("FANTASTIC_JOBS_API_KEY", raising=False)
    monkeypatch.setenv("FANTASTIC_API_KEY", "alias")
    assert paidpool.api_key("fantastic") == "alias"


def test_apify_ethosia_request_and_parse(monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "ak")
    seen = []
    _stub_http(monkeypatch, [{"stableJobId": "s1", "title": "Product Lead", "companyName": "Delta",
                              "location": "Tel Aviv", "url": "https://ethosia.co.il/job/1",
                              "applyUrl": "https://delta.example/careers/1", "postedDate": "2026-11-08"}], seen)
    out = paidpool._fetch_apify([], 30)
    assert "getascraper~ethosia-scraper/run-sync-get-dataset-items" in seen[0]["url"]
    assert "maxItems=30" in seen[0]["url"] and seen[0]["body"]["maxItems"] == 30
    assert seen[0]["headers"]["Authorization"] == "Bearer ak"
    assert out[0]["url"] == "https://delta.example/careers/1"     # the company's own page first


def test_pool_jobs_carry_their_real_source_name(conn, monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "k")
    paidpool.run_source(conn, "apify", NOW, {"apify": _fake(_jobs(1, "e"))})
    assert paidpool.jobs_for_search(conn, NOW)[0]["source"] == "ethosia"


def test_off_by_default_nothing_is_called_whatever_keys_are_set(conn, monkeypatch):
    for n in ("THEIRSTACK_API_KEY", "HIREBASE_API_KEY", "FANTASTIC_JOBS_API_KEY", "APIFY_TOKEN"):
        monkeypatch.setenv(n, "k")
    calls = []
    fetchers = {n: _fake(_jobs(2, n), seen=calls) for n in paidpool.SOURCES}
    monkeypatch.delenv("JH_PAID_POOL_SOURCES")
    assert paidpool.run_daily(lambda: _NoClose(conn), NOW, fetchers) == {} and calls == []
    assert paidpool.status(conn, NOW)["hirebase"]["enabled"] is False
    monkeypatch.setenv("JH_PAID_POOL_SOURCES", "hirebase, nonsense")      # one at a time
    out = paidpool.run_daily(lambda: _NoClose(conn), NOW, fetchers)
    assert list(out) == ["hirebase"] and len(calls) == 1


# ── which titles the pool asks (2026-11-09) ──────────────────────────────
# The first live TheirStack request (its own request log) carried the two shared
# titles, then ten more in ALPHABETICAL order cut at "G": ties were broken by
# name, so every title from H to Z was never asked. The owner: fold and rotate - but
# "the senior titles are important", never fold them away.

def _add_users(conn, titles_by_user):
    for i, titles in enumerate(titles_by_user, start=10):
        conn.execute("INSERT INTO users (id, name, email, password_hash, salt, created_date, role, plan) "
                     "VALUES (?,?,?,'h','s','2026-11-01','user','beta')", (i, "u%d" % i, "u%d@x.test" % i))
        conn.execute("INSERT INTO user_profiles (user_id, job_titles) VALUES (?, ?)", (i, json.dumps(titles)))
    conn.commit()


def test_a_non_senior_variant_folds_into_the_shorter_title_but_a_senior_one_never_does():
    c = {t.lower(): (1, t) for t in ("Product Manager", "AI Product Manager", "Senior Product Manager",
                                      "Head of Product", "Director of Product Management",
                                      "Software Engineer", "Backend Software Engineer", "Lead Software Engineer")}
    kept = {v[1] for v in paidpool._collapse(c).values()}
    assert "AI Product Manager" not in kept and "Backend Software Engineer" not in kept
    for senior in ("Senior Product Manager", "Head of Product", "Director of Product Management",
                   "Lead Software Engineer"):
        assert senior in kept
    # the folded title's users count toward the title that covers it
    assert paidpool._collapse(c)["product manager"][0] == 2


def test_every_title_is_asked_within_a_few_days_not_only_a_to_g(conn):
    many = ["Zookeeper Liaison", "Yield Analyst", "Xray Technician", "Warehouse Planner", "VP Product",
            "UX Researcher", "Technical Writer", "Software Engineer", "Recruiter", "Quality Engineer",
            "Product Manager", "Operations Analyst", "Nurse Coordinator", "Marketing Analyst"]
    _add_users(conn, [[t] for t in many])
    plan = paidpool.title_plan(conn, NOW)
    # + Head of Product, Director of Product (the Beta fixture user); the Free
    # user's "Data Analyst" is not asked - Free plans don't see paid sources
    assert len(plan["titles"]) == paidpool.MAX_TITLES and plan["total"] == len(many) + 2
    seen = set()
    for d in range(6):
        seen |= set(paidpool.pool_titles(conn, NOW + timedelta(days=d)))
    assert seen >= set(many) | {"Head of Product", "Director of Product"}
    assert "Data Analyst" not in seen
    assert "Zookeeper Liaison" in seen                              # the old cut never reached Z


def test_senior_titles_get_the_slots_first_but_others_still_rotate(conn):
    seniors = ["Senior %s Manager" % x for x in "ABCDEFGHIJKLMNOP"]   # 16 senior titles
    _add_users(conn, [[t] for t in seniors] + [["Plain Analyst"], ["Plain Designer"]])
    plan = paidpool.title_plan(conn, NOW)
    picked = plan["titles"]
    assert len(picked) == paidpool.MAX_TITLES
    n_senior = sum(1 for t in picked if paidpool._seniority(paidpool._words(t)))
    n_other = len(picked) - n_senior
    # 18 senior incl. the fixture's Head/Director; 2 non-senior (the Free user's
    # "Data Analyst" is not asked): both get a slot, the other 10 go to senior titles
    assert n_other == 2 and n_senior == 10


def test_the_run_reports_title_counts_not_titles(conn, monkeypatch):
    monkeypatch.setenv("THEIRSTACK_API_KEY", "k")
    res = paidpool.run_source(conn, "theirstack", NOW, {"theirstack": _fake(_jobs(1))})
    assert "titles asked 2 of 2 (2 after folding, 2 senior)" in res["detail"]
    assert "Head of Product" not in res["detail"]


# ── the admin key check and re-run (2026-11-23) ─────────────────────────────

def test_check_key_asks_apify_who_am_i_and_spends_nothing(conn, monkeypatch):
    monkeypatch.setenv(paidpool.SOURCES["apify"]["keys"][0], "apify_api_new")
    seen = []

    def fake_http(method, url, headers=None, body=None, timeout=None):
        seen.append((method, url, headers))
        return {"data": {"username": "eran", "plan": {"id": "FREE"}}}
    monkeypatch.setattr(paidpool, "_http", fake_http)
    out = paidpool.check_key("apify")
    assert out["ok"] is True and "eran" in out["detail"]
    assert seen == [("GET", "https://api.apify.com/v2/users/me", {"Authorization": "Bearer apify_api_new"})]
    assert paidpool.spent(conn, "apify", NOW) == 0


def test_check_key_reports_a_refused_token(conn, monkeypatch):
    monkeypatch.setenv(paidpool.SOURCES["apify"]["keys"][0], "apify_api_old")

    def refused(*a, **k):
        raise paidpool.SourceError("HTTP 401 user-or-token-not-found", code=401)
    monkeypatch.setattr(paidpool, "_http", refused)
    out = paidpool.check_key("apify")
    assert out["ok"] is False and "401" in out["detail"]


def test_check_key_without_a_key_or_for_an_unknown_source(conn):
    assert paidpool.check_key("apify") == {"ok": False, "detail": "no API key set"}
    assert paidpool.check_key("nope")["ok"] is False


def test_rerun_today_replaces_a_failed_run(conn, monkeypatch):
    monkeypatch.setenv(paidpool.SOURCES["apify"]["keys"][0], "apify_api_new")
    day = paidpool._day(NOW)
    paidpool._record_run(conn, "apify", day, "error", 0, "HTTP 401")
    out = paidpool.rerun_today(lambda: _NoClose(conn), "apify", NOW, {"apify": _fake(_jobs(3))})
    assert out["status"] == "ok" and out["fetched"] == 3
    row = conn.execute("SELECT status, fetched FROM paid_pool_runs WHERE provider='apify' AND day=?",
                       (day,)).fetchone()
    assert (row[0], row[1]) == ("ok", 3)


def test_rerun_today_never_runs_a_source_that_is_switched_off(conn, monkeypatch):
    monkeypatch.setenv("JH_PAID_POOL_SOURCES", "hirebase")
    monkeypatch.setenv(paidpool.SOURCES["apify"]["keys"][0], "k")
    calls = []
    out = paidpool.rerun_today(lambda: _NoClose(conn), "apify", NOW, {"apify": _fake(_jobs(1), seen=calls)})
    assert out["status"] == "off" and calls == []


# ── wider title coverage: several requests a day (2026-12-09) ───────────────
# One request of 12 titles reached 12 of 330 users' titles a day, while 39% of
# active users got fewer than 7 new matches a day and every free allowance was
# mostly unused.

def _many_titles(conn, n):
    titles = ["Role %03d" % i for i in range(n)]
    _add_users(conn, [[t] for t in titles])
    return titles


def _no_sleep(_s):
    pass


def test_groups_cover_every_title_once_and_the_first_group_is_todays_single_request(conn):
    _many_titles(conn, 40)
    for d in range(3):
        plan = paidpool.title_plan(conn, NOW + timedelta(days=d))
        flat = [t for g in plan["groups"] for t in g]
        assert plan["groups"][0] == plan["titles"]
        assert sorted(flat) == sorted(set(flat)) and len(flat) == plan["after_collapse"]
        assert all(len(g) <= paidpool.MAX_TITLES for g in plan["groups"])


def test_a_source_short_of_matches_asks_every_group(conn, monkeypatch):
    """Hirebase-like: each group returns one job, far under the budget."""
    monkeypatch.setenv("HIREBASE_API_KEY", "k")
    _many_titles(conn, 40)                                     # 42 titles -> 4 groups
    seen = []

    def one_each(titles, limit):
        seen.append((list(titles), limit))
        return _jobs(1, prefix="g%d-" % len(seen))
    res = paidpool.run_source(conn, "hirebase", NOW, {"hirebase": one_each}, sleep=_no_sleep)
    assert res["status"] == "ok" and len(seen) == 4 and res["fetched"] == 4 and res["added"] == 4
    assert sorted(t for g, _ in seen for t in g) == sorted(set(t for g, _ in seen for t in g))
    assert "titles asked 42 of 42" in res["detail"] and "4 request(s)" in res["detail"]
    assert paidpool.spent(conn, "hirebase", NOW) == 4          # billed = returned, as before


def test_a_source_that_fills_every_request_never_passes_the_days_budget(conn, monkeypatch):
    """TheirStack-like: every request returns all it may. The day's budget is
    spread over groups and never exceeded; the ledger equals what came back."""
    monkeypatch.setenv("THEIRSTACK_API_KEY", "k")
    _many_titles(conn, 60)
    budget = paidpool.budget_today(conn, "theirstack", NOW)
    seen = []

    def full(titles, limit):
        seen.append(limit)
        return _jobs(limit, prefix="f%d-" % len(seen))
    res = paidpool.run_source(conn, "theirstack", NOW, {"theirstack": full}, sleep=_no_sleep)
    assert res["fetched"] == budget == sum(seen) and len(seen) > 1
    assert paidpool.spent(conn, "theirstack", NOW) == budget <= paidpool.cap("theirstack")


def test_an_error_on_a_later_request_keeps_what_came_before_and_gives_a_4xx_back(conn, monkeypatch):
    monkeypatch.setenv("HIREBASE_API_KEY", "k")
    _many_titles(conn, 40)
    calls = []

    def second_fails(titles, limit):
        calls.append(limit)
        if len(calls) == 2:
            raise paidpool.SourceError("HTTP 429 too many requests", code=429)
        return _jobs(2, prefix="e%d-" % len(calls))
    res = paidpool.run_source(conn, "hirebase", NOW, {"hirebase": second_fails}, sleep=_no_sleep)
    assert res["status"] == "ok" and res["fetched"] == 2 and len(calls) == 2
    assert "stopped after an error on request 2" in res["detail"]
    assert paidpool.spent(conn, "hirebase", NOW) == 2          # the refused request was given back


def test_an_error_on_the_first_request_is_still_the_days_error(conn, monkeypatch):
    monkeypatch.setenv("HIREBASE_API_KEY", "k")
    _many_titles(conn, 40)
    res = paidpool.run_source(conn, "hirebase", NOW,
                              {"hirebase": _fake(exc=paidpool.SourceError("HTTP 401", code=401))},
                              sleep=_no_sleep)
    assert res["status"] == "error" and paidpool.spent(conn, "hirebase", NOW) == 0


def test_apify_is_still_one_request(conn, monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "k")
    _many_titles(conn, 40)
    seen = []
    paidpool.run_source(conn, "apify", NOW, {"apify": _fake(_jobs(3), seen=seen)}, sleep=_no_sleep)
    assert len(seen) == 1


def test_the_request_and_time_limits(conn, monkeypatch):
    monkeypatch.setenv("HIREBASE_API_KEY", "k")
    _many_titles(conn, 100)                                    # 102 titles -> 9 groups
    monkeypatch.setenv("JH_POOL_MAX_REQUESTS", "3")
    seen = []
    paidpool.run_source(conn, "hirebase", NOW, {"hirebase": _fake([], seen=seen)}, sleep=_no_sleep)
    assert len(seen) == 3
    monkeypatch.delenv("JH_POOL_MAX_REQUESTS")
    seen.clear()
    ticks = iter([0, 50, 130, 200, 300, 400, 500, 600, 700])     # start, then before requests 2, 3, ...
    res = paidpool.run_source(conn, "hirebase", NOW + timedelta(days=1), {"hirebase": _fake([], seen=seen)},
                              sleep=_no_sleep, clock=lambda: next(ticks))
    assert len(seen) == 2 and "time limit" in res["detail"]
