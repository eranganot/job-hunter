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
