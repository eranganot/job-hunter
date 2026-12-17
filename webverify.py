"""Web-search jobs: the real location, read from the posting (2026-12-13).

A user targeting Tel Aviv was shown "QA Engineer at Nuvolar - Tel Aviv, Israel";
Greenhouse says the job is in Spain (Barcelona). Root cause: a web-search job's
location is whatever Gemini wrote in its JSON answer, and the query it was given
asked for "<title> jobs in Tel Aviv" - nothing read the posting itself, and the
location gate every other source passes (ingestion.relevance) was never applied
to web-search results.

For a web-search job whose link is one posting on Greenhouse, Lever, Ashby or
SmartRecruiters, the ATS's own answer replaces the model's location, then the
user's location gate runs. A posting that cannot be read keeps the model's
location - no worse than before. Bounded in number and time; never raises.
"""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

MAX_JOBS, BUDGET_S, WORKERS = 40, 25, 4

_GH = re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([^/?#]+)/jobs/(\d+)", re.I)
_LEVER = re.compile(r"jobs\.(?:eu\.)?lever\.co/([^/?#]+)/([0-9a-f-]{36})", re.I)
_ASHBY = re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", re.I)
_SR = re.compile(r"jobs\.smartrecruiters\.com/([^/?#]+)/(\d+)", re.I)


def _greenhouse(get_json, board, jid):
    d = get_json("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s" % (board, jid))
    if d is None:
        raise LookupError("greenhouse posting gave no answer")
    loc = ((d.get("location") or {}).get("name") or "").strip()
    offices = [o.get("name") for o in d.get("offices") or [] if o.get("name")]
    # "Spain" + office "Barcelona" -> "Barcelona, Spain"; an office already in the name is not repeated.
    extra = [o for o in offices if o.lower() not in loc.lower()]
    return ", ".join(extra[:1] + [loc]) if loc else ", ".join(offices[:2])


def _lever(get_json, co, pid):
    d = get_json("https://api.lever.co/v0/postings/%s/%s" % (co, pid))
    if d is None:
        raise LookupError("lever posting gave no answer")
    cats = d.get("categories") or {}
    locs = cats.get("allLocations") or ([cats.get("location")] if cats.get("location") else [])
    return "; ".join(l for l in locs if l)


def _ashby(get_json, org, pid):
    d = get_json("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=false" % org)
    if d is None:
        raise LookupError("ashby board %s gave no answer" % org)
    for j in d.get("jobs") or []:
        if str(j.get("id", "")).lower() == pid.lower():
            names = [j.get("location") or ""] + [s.get("location") for s in j.get("secondaryLocations") or []
                                                   if isinstance(s, dict)]
            return "; ".join(n for n in names if n)
    return ""


def _smartrecruiters(get_json, co, pid):
    d = get_json("https://api.smartrecruiters.com/v1/companies/%s/postings/%s" % (co, pid))
    if d is None:
        raise LookupError("smartrecruiters posting gave no answer")
    loc = d.get("location") or {}
    if loc.get("remote") and not loc.get("city"):
        return "Remote, %s" % (loc.get("country") or "").upper()
    parts = [loc.get("city"), loc.get("region"), loc.get("country")]
    return ", ".join(p for p in parts if p)


def real_location(url: str, get_json) -> str:
    """The posting's own location, or '' when the link is not a supported posting."""
    for rx, fn in ((_GH, _greenhouse), (_LEVER, _lever), (_ASHBY, _ashby), (_SR, _smartrecruiters)):
        m = rx.search(url or "")
        if m:
            return fn(get_json, m.group(1), m.group(2))
    return ""


def supported(url: str) -> bool:
    return any(rx.search(url or "") for rx in (_GH, _LEVER, _ASHBY, _SR))


def _once(get_json):
    """One fetch per URL per run: an Ashby board is the whole company's job list, and
    ten jobs from one company used to download it ten times."""
    seen, lock = {}, threading.Lock()

    def get(url):
        with lock:
            if url in seen:
                return seen[url]
        val = get_json(url)
        with lock:
            seen[url] = val
        return val
    return get


def verify(jobs: list, get_json, user_locations: list, budget_s: float = BUDGET_S,
           max_jobs: int = MAX_JOBS) -> tuple:
    """Replace the model's location with the posting's, drop jobs outside the
    user's area. Returns (kept_jobs, stats).

    17 Dec 2026 (Eyal, Sensor Tower): a posting that gave no answer used to come back
    as "" - read as "not a supported link" - so the job kept the model's "Tel Aviv"
    (the posting says Warsaw), counted as neither failed nor corrected. Now a supported
    link we cannot read, or one no longer on the board, is dropped: without the
    posting, the model's location is a guess the search itself put there."""
    from ingestion import relevance
    get_json = _once(get_json)
    todo = [j for j in jobs if supported(j.get("url"))][:max_jobs]
    stats = {"asked": len(todo), "corrected": 0, "dropped": 0, "failed": 0, "closed": 0}
    end = time.monotonic() + budget_s

    def run(job):
        if time.monotonic() >= end:
            return job, None, "time"
        try:
            return job, real_location(job.get("url"), get_json), None
        except Exception as exc:
            return job, None, getattr(exc, "code", None) or type(exc).__name__

    found, unread = {}, set()
    with ThreadPoolExecutor(max_workers=workers_for(len(todo))) as ex:
        for job, loc, err in ex.map(run, todo):
            if err is not None:
                stats["failed"] += 1
                unread.add(id(job))
            elif loc:
                found[id(job)] = loc
            else:
                stats["closed"] += 1                 # the board answered; this posting is not on it
                unread.add(id(job))
    kept = []
    for j in jobs:
        if id(j) in unread:
            continue
        loc = found.get(id(j))
        if loc is not None:
            if loc.strip().lower() != (j.get("location") or "").strip().lower():
                stats["corrected"] += 1
            j["location"] = loc
            if user_locations and not relevance.passes_location(loc, user_locations):
                stats["dropped"] += 1
                continue
        kept.append(j)
    if stats["failed"] or stats["closed"]:
        print("[webverify] WARNING %d of %d postings gave no answer and %d are no longer listed; "
              "those jobs were dropped" % (stats["failed"], stats["asked"], stats["closed"]))
    return kept, stats


def recheck(get_db, get_json, budget_s: float = 300.0, limit: int = 400) -> dict:
    """One pass over open web-search jobs already in users' lists (stored before
    the check worked): write the posting's real location, and turn a job outside
    the user's area into a system pass. A posting that gives no answer is left
    alone - this pass only acts on what it read."""
    from ingestion import relevance
    import json as _json
    get_json = _once(get_json)
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT j.id, j.user_id, j.url, j.location, p.locations FROM jobs j "
            "JOIN user_profiles p ON p.user_id = j.user_id "
            "WHERE j.source = 'web_search' AND j.status IN ('new', 'approved', 'deferred', 'held') "
            "ORDER BY j.id DESC LIMIT ?", (limit,)).fetchall()
    finally:
        conn.close()
    rows = [dict(r) for r in rows if supported(r["url"])]
    st = {"checked": len(rows), "corrected": 0, "passed": 0, "unread": 0}
    end = time.monotonic() + budget_s

    def run(r):
        if time.monotonic() >= end:
            return r, None
        try:
            return r, real_location(r["url"], get_json) or None
        except Exception as exc:
            print("[webverify] recheck job %s: no answer (%s)" % (r["id"], type(exc).__name__))
            return r, None

    with ThreadPoolExecutor(max_workers=workers_for(len(rows))) as ex:
        results = list(ex.map(run, rows))
    conn = get_db()
    try:
        for r, loc in results:
            if not loc:
                st["unread"] += 1
                continue
            try:
                locs = _json.loads(r["locations"] or "[]")
            except ValueError:
                locs = []
            if loc.strip().lower() != (r["location"] or "").strip().lower():
                st["corrected"] += 1
                conn.execute("UPDATE jobs SET location=? WHERE id=?", (loc, r["id"]))
            if locs and not relevance.passes_location(loc, locs):
                st["passed"] += 1
                conn.execute(
                    "UPDATE jobs SET status='rejected', rejected_by='system', "
                    "notes=COALESCE(notes,'') || ? WHERE id=? AND status IN ('new','deferred','held')",
                    (" [webverify: posting is in %s]" % loc, r["id"]))
        conn.commit()
    finally:
        conn.close()
    print("[webverify] recheck: %(checked)d open web-search job(s), %(corrected)d location(s) corrected, "
          "%(passed)d outside the user's area passed, %(unread)d gave no answer" % st)
    return st


def workers_for(n: int) -> int:
    return max(1, min(WORKERS, n))
