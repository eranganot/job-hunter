"""
zeropicks.py - why a search kept nothing (read-only diagnostics, 8 Dec 2026).

Launch week: 11 new users' first search found jobs, Gemini scored 2-18 of
them as matches, and every one was then dropped at the save step by the
relevance gate (ingestion/relevance.py: whole-title match AND location match).
Proven from the Railway logs: per search, jobs link-checked + skipped-fresh ==
`skipped_rejected_pattern`, exactly, for all 11 users. What the logs could not
say is WHICH half of the gate dropped them, or what the users' profiles look
like - the profile lives only in the database and no admin screen showed it.

This module adds the two missing readings, and changes nothing about matching:

  * gate_verdict() - the same decision as relevance.passes(), but it says
    which half failed ("title", "location" or "both").
  * Tally - counts the drops per search and keeps a few examples; app.py
    prints one log line per search and keeps the last tally per user.
  * report() - the admin readout: recent users who have no jobs at all,
    with their profile and the last gate tally.
"""
from __future__ import annotations

import json
import threading
import time

from ingestion.relevance import passes_location, passes_title

_LOCK = threading.Lock()
_LAST: dict = {}          # user_id -> the last search's tally (in memory; a restart clears it)
_SAMPLES = 6


def gate_verdict(job_title: str, job_location: str, titles, locations, keywords) -> str:
    """'' when the job passes the relevance gate, else which half failed.
    Must agree with relevance.passes() - tests/test_zeropicks.py holds it to that."""
    loc_ok = passes_location(job_location, locations)
    title_ok = passes_title(job_title, titles, keywords)
    if loc_ok and title_ok:
        return ""
    if not loc_ok and not title_ok:
        return "both"
    return "location" if not loc_ok else "title"


class Tally:
    def __init__(self):
        self.title = 0
        self.location = 0
        self.both = 0
        self.examples: list = []

    def add(self, verdict: str, job_title: str, job_location: str) -> None:
        if verdict == "title":
            self.title += 1
        elif verdict == "location":
            self.location += 1
        elif verdict == "both":
            self.both += 1
        else:
            return
        if len(self.examples) < _SAMPLES:
            self.examples.append({"why": verdict, "title": (job_title or "")[:90],
                                  "location": (job_location or "")[:60]})

    @property
    def dropped(self) -> int:
        return self.title + self.location + self.both

    def as_dict(self) -> dict:
        return {"dropped": self.dropped, "title": self.title, "location": self.location,
                "both": self.both, "examples": list(self.examples)}

    def log_line(self, user_id, kept: int) -> str:
        ex = "; ".join("%s: %s | %s" % (e["why"], e["title"], e["location"] or "-")
                       for e in self.examples[:3])
        return ("[search] relevance gate user %s kept %d, dropped %d (title %d, location %d, both %d)%s"
                % (user_id, kept, self.dropped, self.title, self.location, self.both,
                   (" e.g. " + ex) if ex else ""))


def remember(user_id, tally: Tally, kept: int) -> None:
    with _LOCK:
        _LAST[int(user_id)] = dict(tally.as_dict(), kept=int(kept), at=int(time.time()))


def last(user_id):
    with _LOCK:
        v = _LAST.get(int(user_id))
        return dict(v) if v else None


def _list(raw) -> list:
    try:
        v = json.loads(raw or "[]")
        return v if isinstance(v, list) else [str(v)]
    except (ValueError, TypeError):
        return [str(raw)] if raw else []


def report(conn, days: int = 14) -> dict:
    """Users who signed up in the last `days` days, finished setup, and have no
    jobs at all - with what they asked for. Read-only."""
    rows = conn.execute(
        "SELECT u.id, u.created_date, p.job_titles, p.locations, p.keywords, p.seniority, "
        "p.experience_years, p.job_types, p.cv_path, p.onboarding_complete "
        "FROM users u JOIN user_profiles p ON p.user_id = u.id "
        "WHERE u.created_date >= ? AND u.is_active = 1 "
        "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.user_id = u.id) "
        "ORDER BY u.id DESC",
        (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - days * 86400)),)
    ).fetchall()
    users = []
    for r in rows:
        users.append({
            "user_id": r["id"],
            "signed_up": r["created_date"],
            "setup_done": bool(r["onboarding_complete"]),
            "has_cv": bool(r["cv_path"]),
            "titles": _list(r["job_titles"]),
            "locations": _list(r["locations"]),
            "keywords": _list(r["keywords"])[:12],
            "seniority": r["seniority"] or "",
            "experience_years": r["experience_years"] or 0,
            "job_types": _list(r["job_types"]),
            "last_gate": last(r["id"]),
        })
    return {"days": days, "count": len(users), "users": users,
            "note": "last_gate is kept in memory since the last deploy; null = no search since then"}


# ── follow-up (8 Dec 2026, owner-approved): English profiles and re-runs ────
from ingestion.il_places import has_hebrew  # noqa: E402

STEP_ENGLISH = "english_profile"


def never_had_jobs(user_id, get_db=None) -> bool:
    """True when the user has never had a single job row (not even passed ones)."""
    import db as database
    conn = (get_db or database.get_db)()
    try:
        return conn.execute("SELECT 1 FROM jobs WHERE user_id=? LIMIT 1", (int(user_id),)).fetchone() is None
    finally:
        conn.close()


def hebrew_entries(titles, locations) -> dict:
    return {"titles": [t for t in titles if has_hebrew(t)],
            "locations": [l for l in locations if has_hebrew(l)]}


def compose_english(first: str, heb: dict, link: str) -> tuple:
    """(subject, body) from Noa asking for titles / places in English."""
    import lifecycle
    hi = "Hi %s," % first if first else "Hi,"
    what = []
    if heb["titles"]:
        what.append("job titles")
    if heb["locations"]:
        what.append("locations")
    what_s = " and ".join(what)
    listed = "\n".join("  %s" % x for x in heb["titles"] + heb["locations"])
    subject = "One quick fix so I can find you jobs"
    body = ("%s\n\nI owe you an apology: I wrote some of your %s in Hebrew, and job postings are "
            "matched in English, so I couldn't match them to anything:\n\n%s\n\n"
            "Could you write them in English? It takes a minute, in Settings → Preferences "
            "(for example \"B2B Sales Manager\" instead of \"מנהל מכירות B2B\", \"Jerusalem\" instead of \"ירושלים\"):\n\n%s\n\n"
            "As soon as you save, I'll search again and let you know what I find.\n\n%s"
            % (hi, what_s, listed, link, lifecycle.NOA_SIG))
    return subject, body


def english_profile_run(conn, send, base_url, is_test=lambda e: False, now=None) -> dict:
    """Users with Hebrew titles or locations, each emailed once (lifecycle_emails
    step english_profile). send=None is a dry run: lists who would get it."""
    import lifecycle
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    rows = conn.execute(
        "SELECT u.id, u.name, u.email, COALESCE(u.lifecycle_opt_out, 0), p.job_titles, p.locations "
        "FROM users u JOIN user_profiles p ON p.user_id = u.id "
        "WHERE COALESCE(u.is_active, 1)=1 AND LOWER(COALESCE(u.role,'user'))!='admin' "
        "AND u.delete_after IS NULL ORDER BY u.id").fetchall()
    out = {"dry_run": send is None, "would_send" if send is None else "sent": [], "skipped": [], "failed": []}
    key = "would_send" if send is None else "sent"
    link = base_url.rstrip("/") + "/app?view=prefs"
    for r in rows:
        uid, email = int(r[0]), r[2] or ""
        heb = hebrew_entries(_list(r[4]), _list(r[5]))
        if not (heb["titles"] or heb["locations"]) or not email or is_test(email):
            continue
        if conn.execute("SELECT 1 FROM lifecycle_emails WHERE user_id=? AND step=?", (uid, STEP_ENGLISH)).fetchone():
            out["skipped"].append({"user_id": uid, "why": "already emailed"})
            continue
        if r[3]:
            out["skipped"].append({"user_id": uid, "why": "opted out"})
            continue
        entry = {"user_id": uid, "titles": heb["titles"], "locations": heb["locations"]}
        if send is None:
            out[key].append(entry)
            continue
        first = (r[1] or "").strip().split()[0] if (r[1] or "").strip() else ""
        subject, body = compose_english(first, heb, link)
        unsub = lifecycle.unsubscribe_url(base_url, uid)
        variant = "sent"
        try:
            send(email, subject, body + lifecycle.footer("noa", unsub), unsub)
            out[key].append(entry)
        except Exception as exc:
            print("[zero-picks] english-profile email for user %s not sent: %s" % (uid, exc))
            out["failed"].append(uid)
            variant = "failed"
        conn.execute("INSERT INTO lifecycle_emails (user_id, step, variant, sent_at) VALUES (?,?,?,?)",
                     (uid, STEP_ENGLISH, variant, now.strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
    return out
