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
import time
from concurrent.futures import ThreadPoolExecutor

MAX_JOBS, BUDGET_S, WORKERS = 40, 25, 4

_GH = re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([^/?#]+)/jobs/(\d+)", re.I)
_LEVER = re.compile(r"jobs\.(?:eu\.)?lever\.co/([^/?#]+)/([0-9a-f-]{36})", re.I)
_ASHBY = re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", re.I)
_SR = re.compile(r"jobs\.smartrecruiters\.com/([^/?#]+)/(\d+)", re.I)


def _greenhouse(get_json, board, jid):
    d = get_json("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s" % (board, jid)) or {}
    loc = ((d.get("location") or {}).get("name") or "").strip()
    offices = [o.get("name") for o in d.get("offices") or [] if o.get("name")]
    # "Spain" + office "Barcelona" -> "Barcelona, Spain"; an office already in the name is not repeated.
    extra = [o for o in offices if o.lower() not in loc.lower()]
    return ", ".join(extra[:1] + [loc]) if loc else ", ".join(offices[:2])


def _lever(get_json, co, pid):
    d = get_json("https://api.lever.co/v0/postings/%s/%s" % (co, pid)) or {}
    cats = d.get("categories") or {}
    locs = cats.get("allLocations") or ([cats.get("location")] if cats.get("location") else [])
    return "; ".join(l for l in locs if l)


def _ashby(get_json, org, pid):
    d = get_json("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=false" % org) or {}
    for j in d.get("jobs") or []:
        if str(j.get("id", "")).lower() == pid.lower():
            names = [j.get("location") or ""] + [s.get("location") for s in j.get("secondaryLocations") or []
                                                   if isinstance(s, dict)]
            return "; ".join(n for n in names if n)
    return ""


def _smartrecruiters(get_json, co, pid):
    d = get_json("https://api.smartrecruiters.com/v1/companies/%s/postings/%s" % (co, pid)) or {}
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


def verify(jobs: list, get_json, user_locations: list, budget_s: float = BUDGET_S,
           max_jobs: int = MAX_JOBS) -> tuple:
    """Replace the model's location with the posting's, drop jobs outside the
    user's area. Returns (kept_jobs, stats)."""
    from ingestion import relevance
    todo = [j for j in jobs if supported(j.get("url"))][:max_jobs]
    stats = {"asked": len(todo), "corrected": 0, "dropped": 0, "failed": 0}
    end = time.monotonic() + budget_s

    def run(job):
        if time.monotonic() >= end:
            return job, None, "time"
        try:
            return job, real_location(job.get("url"), get_json), None
        except Exception as exc:
            return job, None, getattr(exc, "code", None) or type(exc).__name__

    found = {}
    with ThreadPoolExecutor(max_workers=workers_for(len(todo))) as ex:
        for job, loc, err in ex.map(run, todo):
            if err is not None:
                stats["failed"] += 1
            elif loc:
                found[id(job)] = loc
    kept = []
    for j in jobs:
        loc = found.get(id(j))
        if loc is not None:
            if loc.strip().lower() != (j.get("location") or "").strip().lower():
                stats["corrected"] += 1
            j["location"] = loc
            if user_locations and not relevance.passes_location(loc, user_locations):
                stats["dropped"] += 1
                continue
        kept.append(j)
    if stats["failed"]:
        print("[webverify] WARNING %d of %d postings gave no answer; those keep the search's location"
              % (stats["failed"], stats["asked"]))
    return kept, stats


def workers_for(n: int) -> int:
    return max(1, min(WORKERS, n))
