"""tests/test_costreport.py - running cost per active user (owner, 2026-11-16)."""
import sqlite3
from datetime import datetime, timezone

import costreport

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)


def _db():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, role TEXT, is_active INTEGER DEFAULT 1)")
    c.execute("CREATE TABLE llm_usage (day TEXT, user_id INTEGER, purpose TEXT, model TEXT, calls INTEGER,"
              " prompt_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER)")
    c.execute("CREATE TABLE activity_log (user_id INTEGER, event_type TEXT, created_date TEXT)")
    c.executemany("INSERT INTO users (id, email, role) VALUES (?,?,?)", [(1, "owner@x", "admin"), (2, "a@x", "user"),
                                                       (3, "test-user@job-hunter.test", "user"), (4, "idle@x", "user")])
    return c


def test_output_is_billed_with_thinking_tokens():
    # 1M prompt + 1M output, of which the rest of total is thinking: billed as output.
    assert round(costreport.gemini_usd(1_000_000, 2_000_000, "gemini-2.5-flash"), 2) == 2.80
    assert round(costreport.gemini_usd(1_000_000, 2_000_000, "gemini-2.5-flash-lite"), 2) == 0.50


def _no_service_env(monkeypatch):
    for k in ("RESEND_API_KEY", "JH_POSTHOG_KEY", "JH_SENTRY_DSN", "RESIDENTIAL_PROXY_URL",
              "JH_HOSTING_USD_MONTH", "JH_COST_RAILWAY_USD_MONTH"):
        monkeypatch.delenv(k, raising=False)
    for key, _l, _r in costreport.SERVICES:
        monkeypatch.delenv("JH_COST_%s_USD_MONTH" % key.upper(), raising=False)


def test_per_active_user_counts_deciders_not_the_test_account(monkeypatch):
    _no_service_env(monkeypatch)
    monkeypatch.setenv("JH_HOSTING_USD_MONTH", "15")
    monkeypatch.setenv("JH_COST_DOMAIN_USD_MONTH", "0")
    monkeypatch.setenv("JH_COST_ADS_USD_MONTH", "0")
    c = _db()
    c.executemany("INSERT INTO llm_usage VALUES (?,?,?,?,?,?,?,?)", [
        ("2026-11-10", 2, "search_scoring", "gemini-2.5-flash", 10, 1_000_000, 0, 1_200_000),
        ("2026-11-12", 3, "search_scoring", "gemini-2.5-flash", 5, 1_000_000, 0, 1_000_000),
        ("2026-11-12", None, "check_job_status", "gemini-9-ultra", 1, 1_000_000, 0, 1_000_000),
        ("2026-09-01", 2, "search_scoring", "gemini-2.5-flash", 99, 9_000_000, 0, 9_000_000),  # outside 30 days
    ])
    c.executemany("INSERT INTO activity_log VALUES (?,?,?)", [
        (1, "job_approved", "2026-11-15 08:00:00"), (2, "job_rejected", "2026-11-14 08:00:00"),
        (2, "bulk_approve", "2026-11-14 09:00:00"), (3, "job_approved", "2026-11-15 08:00:00"),
        (4, "jobs_searched", "2026-11-15 08:00:00"),                                     # a search is not a decision
    ])
    r = costreport.report(c, 30, now=NOW, test_user_ids=[3],
                          paid_sources={"x": {"label": "X", "month_used": 10, "free_allowance": 200}})
    # 0.30 + 0.2*2.50 = 0.80; test 0.30; unknown model priced as Flash 0.30
    assert r["gemini"]["usd"] == 1.40 and r["gemini"]["test_account_usd"] == 0.30
    assert r["gemini"]["unpriced"] == ["gemini-9-ultra"]
    assert r["hosting"] == {"set": True, "month_usd": 15.0, "usd": 15.0}
    assert r["paid_sources"]["usd"] == 0.0 and r["complete"] is True
    assert r["active_users"] == 2 and r["active_admins"] == 1                   # owner + user 2
    assert r["total_usd"] == 16.40 and r["per_active_user_usd"] == 8.20
    # per active user per day (row 12): user 1 on the 15th, user 2 on the 14th (twice) = 2 user-days
    assert r["active_user_days"] == 2 and r["per_active_user_day_usd"] == 8.2


def test_unset_hosting_and_a_source_past_its_allowance_are_said_not_guessed(monkeypatch):
    _no_service_env(monkeypatch)
    r = costreport.report(_db(), 30, now=NOW,
                          paid_sources={"h": {"label": "Hirebase", "month_used": 501, "free_allowance": 500}})
    assert r["hosting"]["set"] is False and r["hosting"]["usd"] is None
    assert r["paid_sources"] == {"usd": None, "over_allowance": ["Hirebase"]}
    assert r["complete"] is False and r["per_active_user_usd"] is None        # nobody active: no division


# ── everything the app pays for (owner, 2026-12-13) ─────────────────────────

def _db_q():
    c = _db()
    c.execute("ALTER TABLE llm_usage ADD COLUMN search_queries INTEGER DEFAULT 0")
    return c


def test_google_searches_are_free_up_to_5000_a_month_then_14_per_1000():
    by_day = {"2026-12-01": 4000, "2026-12-02": 2000, "2026-12-03": 1000}
    # 6,000 by the 2nd: 1,000 paid on the 2nd; all 1,000 on the 3rd paid
    assert costreport.grounding_usd(by_day, "2026-12-01") == (28.0, 7000)
    # a window starting on the 3rd still knows the month's allowance is spent
    assert costreport.grounding_usd(by_day, "2026-12-03") == (14.0, 1000)
    # a new month starts free again
    assert costreport.grounding_usd({"2026-11-30": 9000, "2026-12-01": 100}, "2026-12-01") == (0.0, 100)


def test_the_report_counts_google_searches_and_every_monthly_service(monkeypatch):
    _no_service_env(monkeypatch)
    monkeypatch.setenv("RESEND_API_KEY", "x")
    monkeypatch.setenv("JH_SENTRY_DSN", "x")
    for k, v in (("RAILWAY", "18"), ("RESEND", "20"), ("DOMAIN", "1.5"), ("ADS", "0")):
        monkeypatch.setenv("JH_COST_%s_USD_MONTH" % k, v)
    c = _db_q()
    c.executemany("INSERT INTO llm_usage (day,user_id,purpose,model,calls,prompt_tokens,output_tokens,"
                  "total_tokens,search_queries) VALUES (?,?,?,?,?,?,?,?,?)", [
        ("2026-11-01", 2, "web_search", "gemini-3.5-flash-lite", 1, 0, 0, 0, 5000),   # free month used up
        ("2026-11-10", 2, "web_search", "gemini-3.5-flash-lite", 1, 0, 0, 0, 1000),   # 1,000 paid = $14
    ])
    r = costreport.report(c, 10, now=NOW)            # 7-16 Nov: the 1st's free 5,000 is before it
    gr = r["gemini"]["grounding"]
    assert gr["queries"] == 1000 and gr["usd"] == 14.0
    assert r["gemini"]["usd"] == 14.0
    keys = {x["key"]: x for x in r["services"]}
    assert set(keys) == {"railway", "resend", "domain", "sentry", "ads"}       # posthog/proxy not in use
    assert r["missing"] == ["Sentry (errors)"] and r["complete"] is False   # in use, no price set
    assert r["services_usd"] == 13.17                 # (18 + 20 + 1.5) * 10 / 30
    assert r["total_usd"] == 27.17


def test_a_ledger_without_the_query_column_still_reports(monkeypatch):
    _no_service_env(monkeypatch)
    r = costreport.report(_db(), 30, now=NOW)
    assert r["gemini"]["grounding"]["queries"] == 0


def test_one_day_cost_includes_tokens_queries_and_a_thirtieth_of_services(monkeypatch):
    _no_service_env(monkeypatch)
    monkeypatch.setenv("JH_COST_RAILWAY_USD_MONTH", "30")
    c = _db_q()
    c.executemany("INSERT INTO llm_usage (day,user_id,purpose,model,calls,prompt_tokens,output_tokens,"
                  "total_tokens,search_queries) VALUES (?,?,?,?,?,?,?,?,?)", [
        ("2026-12-01", 2, "web_search", "gemini-3.5-flash-lite", 1, 0, 0, 0, 5000),
        ("2026-12-02", 2, "search_scoring", "gemini-3.5-flash-lite", 1, 1_000_000, 0, 1_000_000, 0),
        ("2026-12-02", 2, "web_search", "gemini-3.5-flash-lite", 1, 0, 0, 0, 500),
    ])
    d = costreport.day_cost(c, "2026-12-02")
    assert d["gemini_usd"] == 0.30 and d["grounding_usd"] == 7.0 and d["queries"] == 500
    assert d["services_usd"] == 1.0 and d["usd"] == 8.30
    assert d["missing"] == ["Domain job-hunter.work (yearly / 12)", "Ads (Meta and other)"]
