"""Full product tracking (PostHog), 2026-12-01: route events, applications,
searches, logins, LLM cost metadata, /app's consent-gated browser analytics
and heatmaps."""
import json

import pytest

from tests.test_routes import Client, stack, users  # noqa: F401


@pytest.fixture
def sent(stack, monkeypatch):
    import analytics
    app = stack["app"]
    out = []
    monkeypatch.setattr(analytics, "KEY", "phc_test")
    monkeypatch.setattr(analytics, "capture",
                        lambda uid, ev, props=None, **kw: out.append((uid, ev, dict(props or {}), kw)))
    monkeypatch.setattr(app, "send_email", lambda *a, **k: None)
    app._ANALYTICS_SKIP.clear()
    import ratelimit
    ratelimit.reset_all()
    return out


def _names(out, wait_for=None):
    """Route events fire just after the reply is written, so give them a moment."""
    import time
    for _ in range(40):
        if wait_for is None or wait_for in [e[1] for e in out]:
            break
        time.sleep(0.025)
    if wait_for is None:
        time.sleep(0.1)
    return [e[1] for e in out]


def _uid(stack, email_like):
    db = stack["db"].get_db()
    try:
        return db.execute("SELECT id FROM users WHERE email LIKE ? ORDER BY id LIMIT 1", (email_like,)).fetchone()["id"]
    finally:
        db.close()


def test_a_successful_route_is_an_event_and_a_failed_one_is_not(stack, users, sent):
    st, _l, _b = users["a"].post_json("/api/blocklist", {"company": "Acme"})
    assert st == 200 and "company_blocked" in _names(sent, "company_blocked")
    sent.clear()
    st, _l, body = users["a"].post_json("/api/change-password", {"current": "wrong-one", "new": "x"})
    assert "password_changed" not in _names(sent)
    st, _l, _b = users["a"].get("/api/me/export")
    assert st == 200 and "data_exported" in _names(sent, "data_exported")
    assert "Acme" not in json.dumps(sent)                         # no free text leaves


def test_a_signed_out_call_sends_nothing(stack, sent):
    c = Client(stack["port"])
    c.post_json("/api/blocklist", {"company": "Acme"})
    assert sent == []


def test_marking_a_job_applied_is_job_applied_via_manual(stack, users, sent):
    st, _l, body = users["a"].get("/api/me")
    uid = json.loads(body)["id"]
    db = stack["db"].get_db()
    try:
        cur = db.execute("INSERT INTO jobs (user_id,title,company,url,status) VALUES (?,?,?,?,?)",
                         (uid, "PM", "Orbitly", "https://boards.greenhouse.io/orbitly/jobs/1", "approved"))
        db.commit()
        jid = cur.lastrowid or db.execute("SELECT MAX(id) AS m FROM jobs").fetchone()["m"]
    finally:
        db.close()
    sent.clear()
    st, _l, _b = users["a"].post_json("/api/jobs/%d/applied" % jid, {})
    assert st == 200
    (ev,) = [e for e in sent if e[1] == "job_applied"]
    assert ev[0] == uid and ev[2]["via"] == "manual" and ev[2]["ats"]
    assert "greenhouse.io" not in json.dumps(sent)                # never the URL
    assert "apply_attempted" not in _names(sent)                  # a person, not the engine


def test_set_stage_and_defer_are_tracked(stack, users, sent):
    st, _l, body = users["b"].get("/api/me")
    uid = json.loads(body)["id"]
    db = stack["db"].get_db()
    try:
        cur = db.execute("INSERT INTO jobs (user_id,title,company,url,status) VALUES (?,?,?,?,?)",
                         (uid, "PM", "Northwind", "https://x.test/j", "new"))
        db.commit()
        jid = cur.lastrowid or db.execute("SELECT MAX(id) AS m FROM jobs").fetchone()["m"]
    finally:
        db.close()
    users["b"].post_json("/api/jobs/%d/later" % jid, {})
    users["b"].post_json("/api/set-stage", {"id": jid, "stage": "interviewing"})
    names = _names(sent)
    assert "job_deferred" in names
    (st_ev,) = [e for e in sent if e[1] == "application_stage_set"]
    assert st_ev[2] == {"stage": "interviewing"}


def test_me_hands_the_app_its_analytics_settings_but_not_to_the_test_account(stack, users, sent):
    st, _l, body = users["a"].get("/api/me")
    me = json.loads(body)
    assert me["analytics"]["key"] == "phc_test" and me["analytics"]["distinct_id"] == "jh-user-%d" % me["id"]
    st, _l, body = users["admin"].get("/api/me")
    assert json.loads(body)["analytics"]["internal"] is True
    st, _l, body = users["admin"].post_json("/api/admin/test-account/reset", {})
    d = json.loads(body)
    c = Client(stack["port"])
    c.post_form("/login", {"email": d["email"], "password": d["password"]})
    st, _l, body = c.get("/api/me")
    assert st == 200 and json.loads(body)["analytics"] == {}


def test_logging_in_is_tracked(stack, sent):
    c = Client(stack["port"])
    c.post_form("/register", {"name": "Noam", "email": "noam-ph@example.test",
                              "password": "pw-long-enough-1", "password2": "pw-long-enough-1"})
    sent.clear()
    c2 = Client(stack["port"])
    st, _l, _b = c2.post_form("/login", {"email": "noam-ph@example.test", "password": "pw-long-enough-1"})
    assert st == 302
    (ev,) = [e for e in sent if e[1] == "user_logged_in"]
    assert ev[2] == {"method": "email"}


def test_every_gemini_call_is_llm_analytics_metadata_and_never_content(monkeypatch):
    import analytics, gemini
    got = []
    monkeypatch.setattr(analytics, "KEY", "phc_test")
    monkeypatch.setattr(analytics, "track", lambda uid, ev, props=None, **k: got.append((uid, ev, props)))
    monkeypatch.setattr(analytics, "_enqueue", lambda item: got.append((None, item["event"], item["properties"])))
    gemini._record(7, "cover_letter", "gemini-2.5-flash", 1000, 200, 1300, ok=True, latency_s=1.234)
    gemini._record(None, "score_batch", "gemini-2.5-flash", 0, 0, 0, ok=False, error="HTTP 503 busy", latency_s=3)
    (u1, e1, p1), (u2, e2, p2) = got
    assert (u1, e1) == (7, "$ai_generation") and e2 == "$ai_generation" and u2 is None
    assert p1["$ai_model"] == "gemini-2.5-flash" and p1["$ai_input_tokens"] == 1000 and p1["$ai_latency"] == 1.234
    assert p1["$ai_total_cost_usd"] > 0 and p1["feature"] == "cover_letter" and p1["$ai_is_error"] is False
    assert p2["$ai_is_error"] is True and p2["$ai_total_cost_usd"] == 0 and p2["$process_person_profile"] is False
    for p in (p1, p2):
        assert "$ai_input" not in p and "$ai_output_choices" not in p and "$ai_output" not in p


def test_the_landing_snippet_turns_on_heatmaps_and_stops_clicks_on_no_thanks(monkeypatch):
    import analytics
    monkeypatch.setattr(analytics, "KEY", "phc_test")
    js = analytics.browser_snippet("landing")
    assert "enable_heatmaps:true" in js and "capture_dead_clicks:true" in js
    assert "jhClicksOff" in js and "enable_heatmaps:false" in js
    assert 'if(jhOk())posthog.capture("section_viewed"' in js


def test_the_app_bundle_waits_for_consent_and_masks_text():
    import glob, os
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js = "".join(open(p, encoding="utf-8").read() for p in glob.glob(os.path.join(here, "web_bundle", "assets", "*.js")))
    for needle in ("on_reject", "mask_all_text", "enable_heatmaps", "disable_session_recording", "identified_only"):
        assert needle in js, needle


# ── Landing views (PostHog inbox report a058c715, 2026-12-01) ─────────────────
def test_landing_nav_tells_a_return_from_our_own_pages_from_an_arrival():
    import analytics
    nav = analytics.landing_nav
    assert nav("job-hunter.work", "job-hunter.work") == "internal"
    assert nav("www.job-hunter.work", "job-hunter.work") == "internal"
    assert nav("job-hunter.work", "web-production.up.railway.app", "https://job-hunter.work") == "internal"
    assert nav("m.facebook.com", "job-hunter.work") == "arrival"
    assert nav("", "job-hunter.work") == "arrival"
    assert nav("job-hunter.work.evil.test", "job-hunter.work") == "arrival"


def test_an_anonymous_view_carries_the_user_agent_and_address_and_our_scripts_are_not_visitors(monkeypatch):
    import analytics
    got = []
    monkeypatch.setattr(analytics, "KEY", "phc_test")
    monkeypatch.setattr(analytics, "_enqueue", got.append)
    ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"
    analytics.capture_anonymous("landing_viewed", {"noa": "a"}, ua, ip="203.0.113.7")
    (item,) = got
    p = item["properties"]
    assert p["$raw_user_agent"] == ua and p["$ip"] == "203.0.113.7" and p["$process_person_profile"] is False
    for script in ("job-hunter-smoke/1.0", "job-hunter-loadtest/1"):
        analytics.capture_anonymous("landing_viewed", {}, script, ip="1.2.3.4")
    assert len(got) == 1


def test_the_landing_route_marks_a_view_from_our_own_page_as_internal(stack, monkeypatch):
    import analytics, urllib.request
    out = []
    monkeypatch.setattr(analytics, "KEY", "phc_test")
    monkeypatch.setattr(analytics, "capture_anonymous",
                        lambda ev, props=None, user_agent="", **kw: out.append((dict(props or {}), kw)))

    def view(ref):
        h = {"User-Agent": "Mozilla/5.0", "Host": "job-hunter.work", "X-Real-IP": "198.51.100.4"}
        if ref:
            h["Referer"] = ref
        with urllib.request.urlopen(urllib.request.Request(
                "http://127.0.0.1:%d/" % stack["port"], headers=h)) as r:
            r.read()
    view("https://job-hunter.work/register")
    view("https://www.job-hunter.work/privacy")
    view("https://m.facebook.com/")
    view("")
    assert [p["nav"] for p, _kw in out] == ["internal", "internal", "arrival", "arrival"]
    assert all(kw.get("ip") == "198.51.100.4" for _p, kw in out)
