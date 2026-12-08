"""Job descriptions for sources whose search lists carry only a title (2026-12-08).

A user reported that no job opened its description - "I only see headlines".
Her open jobs (12): LinkedIn 6 of 6 and board-comeet 3 of 3 had no description;
the card hides "About the role" when it is empty and repeats the title when the
title was stored in its place. Scoring and CV/cover-letter tailoring ran on the
title alone for the same jobs.

- LinkedIn: the guest search page lists title/company/location only. The job's
  own guest page (the one jobtype.py already reads for the employment type)
  carries the description; it is read here, and its employment type is kept
  so jobtype.fill_linkedin does not fetch the same page again.
- SmartRecruiters: the postings list has no text; one GET of the posting does.
- Comeet: the board data already has it (links.comeet_postings now keeps it);
  `backfill` reaches stored Comeet jobs through their board.

Bounded in number and time. A page that does not answer leaves the job as it was
- no worse than before. Never raises into the search.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor

import textclean

MIN_CHARS = 80              # shorter than this is a title or a stub, not a description
MAX_JOBS, BUDGET_S, WORKERS = 60, 40, 4

_LI_ID = re.compile(r"linkedin\.com/jobs/view/(?:[^/?#]*-)?(\d{6,})", re.I)
_SR_URL = re.compile(r"jobs\.smartrecruiters\.com/([^/?#]+)/(\d+)", re.I)
_LI_MARKUP = re.compile(r'<div[^>]+class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>', re.S | re.I)
_LI_SECTION = re.compile(r'<section[^>]+class="[^"]*(?:show-more-less-html|description__text)[^"]*"[^>]*>(.*?)</section>', re.S | re.I)


def missing(job: dict) -> bool:
    """True when the job has no real description: empty, the title, or a stub."""
    text = (job.get("full_description") or job.get("description") or "").strip()
    title = (job.get("job_title") or job.get("title") or "").strip()
    return len(text) < MIN_CHARS or text.lower() == title.lower()


def linkedin_description(page: str) -> str:
    for rx in (_LI_MARKUP, _LI_SECTION):
        m = rx.search(page or "")
        if m:
            text = textclean.html_to_text(m.group(1)).strip()
            text = re.sub(r"\s*\b(Show more|Show less)\b\s*$", "", text).strip()
            if len(text) >= MIN_CHARS:
                return text[:5000]
    return ""


def smartrecruiters_description(posting: dict) -> str:
    sections = ((posting or {}).get("jobAd") or {}).get("sections") or {}
    parts = []
    for key in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"):
        sec = sections.get(key) or {}
        body = textclean.html_to_text(sec.get("text") or "").strip()
        if body:
            title = (sec.get("title") or "").strip()
            parts.append("%s\n%s" % (title, body) if title else body)
    text = "\n\n".join(parts).strip()
    return text[:5000] if len(text) >= MIN_CHARS else ""


def comeet_description(position: dict) -> str:
    """From a Comeet position (board data or POSITION_DATA): custom_fields.details
    = [{name: "Description", value: "<p>..."}, {name: "Requirements", ...}]."""
    details = ((position or {}).get("custom_fields") or {}).get("details") or []
    parts = []
    for d in details if isinstance(details, list) else []:
        body = textclean.html_to_text((d or {}).get("value") or "").strip()
        if body:
            name = ((d or {}).get("name") or "").strip()
            parts.append("%s\n%s" % (name, body) if name else body)
    text = "\n\n".join(parts).strip()
    return text[:5000] if len(text) >= MIN_CHARS else ""


def _set(job: dict, text: str) -> None:
    job["full_description"] = text
    job["description"] = text[:300]


def _one(job, li_fetch, get_json):
    """(kind, filled) for one job. Network errors -> not filled."""
    url = job.get("url") or ""
    m = _LI_ID.search(url)
    if m:
        page = li_fetch("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/" + m.group(1))
        text = linkedin_description(page)
        if not job.get("employment_type"):
            import jobtype
            et = jobtype.linkedin_type(page)
            if et:
                job["employment_type"] = et
        if text:
            _set(job, text)
        return "linkedin", bool(text)
    m = _SR_URL.search(url)
    if m:
        text = smartrecruiters_description(
            get_json("https://api.smartrecruiters.com/v1/companies/%s/postings/%s" % (m.group(1), m.group(2))))
        if text:
            _set(job, text)
        return "smartrecruiters", bool(text)
    return None, False


def fill(jobs, li_fetch, get_json, skip_urls=(), budget_s: float = BUDGET_S,
         max_jobs: int = MAX_JOBS, workers: int = WORKERS) -> dict:
    """Fill descriptions in place on LinkedIn / SmartRecruiters jobs that have
    none. Returns {"asked": n, "filled": n, "failed": n, "by": {kind: filled}}."""
    skip = set(skip_urls or ())
    todo = [j for j in jobs
            if missing(j) and (j.get("url") or "") not in skip
            and (_LI_ID.search(j.get("url") or "") or _SR_URL.search(j.get("url") or ""))][:max_jobs]
    stats = {"asked": len(todo), "filled": 0, "failed": 0, "by": {}}
    if not todo:
        return stats
    end = time.monotonic() + budget_s

    def run(job):
        if time.monotonic() >= end:
            return None, False, None
        try:
            kind, ok = _one(job, li_fetch, get_json)
            return kind, ok, None
        except Exception as exc:     # usually a LinkedIn 429; one summary line below
            return None, False, getattr(exc, "code", None) or type(exc).__name__

    errors = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for kind, ok, err in ex.map(run, todo):
            if ok:
                stats["filled"] += 1
                stats["by"][kind] = stats["by"].get(kind, 0) + 1
            if err is not None:
                stats["failed"] += 1
                errors.append(str(err))
    if errors:
        print("[descfill] WARNING %d of %d pages gave no answer (%s); those jobs keep the title only"
              % (len(errors), len(todo), ", ".join(sorted(set(errors)))))
    return stats


# ── stored jobs (a one-time pass after deploy; harmless to repeat) ────────────

OPEN_STATUSES = ("new", "approved", "deferred")
BACKFILL_MAX = 400


def backfill(get_db, li_fetch, get_json, comeet_postings, budget_s: float = 300.0,
             max_jobs: int = BACKFILL_MAX) -> dict:
    """Fill the description of open stored jobs that have none. Jobs that already
    have one are never selected, so a second run only retries what failed."""
    conn = get_db()
    try:
        ph = ",".join("?" * len(OPEN_STATUSES))
        rows = conn.execute(
            "SELECT id, title, company, url, source, description, full_description FROM jobs "
            "WHERE status IN (%s) AND (url LIKE ? OR url LIKE ? OR source = ?) "
            "ORDER BY id DESC" % ph,
            OPEN_STATUSES + ("%linkedin.com/jobs/view/%", "%jobs.smartrecruiters.com/%", "board-comeet"),
        ).fetchall()
    finally:
        conn.close()
    jobs = [dict(r) for r in rows]
    jobs = [j for j in jobs if missing(j)][:max_jobs]
    for j in jobs:
        j["_orig"] = (j.get("description"), j.get("full_description"))

    # Comeet: one board read per company covers all its jobs.
    comeet = [j for j in jobs if j.get("source") == "board-comeet"]
    comeet_filled = 0
    if comeet:
        try:
            import boardsearch
            refs = {}
            for ats, ref, company in boardsearch.known_boards(get_db):
                if ats == "comeet":
                    refs.setdefault((company or "").strip().lower(), []).append(ref)
            by_url = {}
            for key in {(j.get("company") or "").strip().lower() for j in comeet}:
                for ref in refs.get(key, []):
                    for p in comeet_postings(ref):
                        if p.get("description"):
                            by_url[p["url"]] = p["description"]
            for j in comeet:
                text = by_url.get(j.get("url"))
                if text:
                    _set(j, text)
                    comeet_filled += 1
        except Exception as exc:
            print("[descfill] WARNING Comeet backfill failed: %s" % exc)

    others = [j for j in jobs if j.get("source") != "board-comeet"]
    stats = fill(others, li_fetch, get_json, budget_s=budget_s, max_jobs=max_jobs, workers=2)
    stats["asked"] += len(comeet)
    stats["filled"] += comeet_filled
    if comeet_filled:
        stats["by"]["comeet"] = comeet_filled

    changed = [j for j in jobs if (j.get("description"), j.get("full_description")) != j["_orig"]]
    if changed:
        conn = get_db()
        try:
            for j in changed:
                conn.execute("UPDATE jobs SET description=?, full_description=? WHERE id=?",
                             (j["description"], j["full_description"], j["id"]))
            conn.commit()
        finally:
            conn.close()
    print("[descfill] backfill: %d open job(s) without a description, %d filled %s"
          % (stats["asked"], stats["filled"], stats["by"]))
    return stats
