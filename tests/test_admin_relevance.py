"""
GET /api/admin/users/<id>/relevance (owner, 2026-12-17): a user said Noa's picks ignore
his titles and location. The endpoint shows the admin the user's saved preferences and
their latest jobs with source, scores and what the relevance gate says about each one.
"""
import json

from tests.test_routes import stack, users  # noqa: F401


def _uid(stack, email):
    c = stack["db"].get_db()
    try:
        return c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]
    finally:
        c.close()


def test_admin_sees_preferences_and_the_gate_verdict_of_each_job(stack, users):
    users["a"].post_json("/api/save-profile", {"job_titles": ["Growth Marketing Manager"],
                                               "locations": ["Herzliya"], "keywords": ["demand generation"]})
    uid = _uid(stack, "alice@example.test")
    c = stack["db"].get_db()
    try:
        for t, loc in (("Growth Marketing Manager", "Herzliya, Israel"),
                       ("Application Security Engineer", "Herzliya, Israel"),
                       ("Growth Marketing Manager", "London, UK")):
            c.execute("INSERT INTO jobs (user_id,title,company,location,url,status,match_score,source) "
                      "VALUES (?,?,?,?,?,?,?,?)", (uid, t, "Acme", loc, "https://example.test/" + t + loc,
                                                   "new", 60, "test"))
        c.commit()
    finally:
        c.close()
    st, _l, body = users["admin"].get(f"/api/admin/users/{uid}/relevance")
    assert st == 200, body
    d = json.loads(body)
    assert d["titles_used"] == ["Growth Marketing Manager"] and d["locations_used"] == ["Herzliya"]
    verdicts = {(j["title"], j["location"]): j["gate_today"] for j in d["jobs"]}
    assert verdicts[("Growth Marketing Manager", "Herzliya, Israel")] == "pass"
    assert verdicts[("Application Security Engineer", "Herzliya, Israel")] == "title"
    assert verdicts[("Growth Marketing Manager", "London, UK")] == "location"


def test_only_an_admin_may_read_it(stack, users):
    uid = _uid(stack, "alice@example.test")
    assert users["b"].get(f"/api/admin/users/{uid}/relevance")[0] == 403
    assert users["admin"].get("/api/admin/users/999999/relevance")[0] == 404
