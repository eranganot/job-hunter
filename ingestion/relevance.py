"""
Relevance gate for externally-sourced jobs.

The Big-Tech endpoints (and some aggregators) are GLOBAL and do not honor the
user's location / title preferences server-side, so without a gate they flood the
candidate pool with worldwide, off-target roles — which then dilute the user's
preference-aligned results even after AI scoring.

This module applies a lightweight geography + title sanity check so external jobs
respect the user's settings BEFORE they reach the scorer. It is intentionally
permissive (it drops clearly-wrong geography/role, not borderline cases — the AI
scorer still makes the fine-grained call).

ON by default. Set INGEST_RELEVANCE_GATE=0 to disable and fall back to pure AI
scoring (the original "no pre-filter" behavior).
"""
from __future__ import annotations

import os

from .models import normalize_title
from .il_places import is_israeli_place, is_israeli_job_location, wanted_cities, job_cities

try:
    from rapidfuzz import fuzz as _f

    def _ratio(a: str, b: str) -> float:
        return float(_f.token_set_ratio(a, b))
except Exception:  # pragma: no cover
    from difflib import SequenceMatcher

    def _ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0


# Israeli locations we treat as "in Israel" so a user targeting Tel Aviv still
# matches a Herzliya / Ramat Gan / remote-Israel posting.
_IL_TOKENS = {
    "israel", "ישראל", "tel aviv", "tel-aviv", "telaviv", "tlv", "תל אביב",
    "herzliya", "herzeliya", "ramat gan", "petah tikva", "petach tikva",
    "haifa", "jerusalem", "netanya", "raanana", "ra'anana", "rehovot",
    "beer sheva", "be'er sheva", "yokneam", "caesarea", "kiryat", "or yehuda",
    "hod hasharon", "givatayim", "modiin", "modi'in", "ness ziona",
}

# Remote-ANYWHERE indicators (NOT "hybrid" — hybrid implies a physical office).
_REMOTE_ANYWHERE = ("remote", "anywhere", "work from home", "work-from-home", "wfh", "מרחוק")

# Work-mode words that must NOT be read as geography. Without this, a user who
# put "Hybrid" in their preferences would match a "Hybrid - London" posting.
_WORKMODE_WORDS = {"hybrid", "remote", "onsite", "on-site", "office", "wfh",
                   "anywhere", "flexible", "relocation", "fulltime", "parttime"}

# generic title words that should NOT count as a meaningful role-noun overlap
_GENERIC = {
    "senior", "junior", "lead", "head", "of", "the", "and", "vp", "director",
    "manager", "mgr", "sr", "jr", "staff", "principal", "chief", "officer",
    "specialist", "associate", "executive", "global", "team", "group", "ii",
    "iii", "i", "iv",
}


def gate_enabled() -> bool:
    return (os.environ.get("INGEST_RELEVANCE_GATE", "1").strip().lower()
            not in ("0", "false", "no", "off"))


def _strict_location() -> bool:
    """When ON (default), a blank/unknown job location is DROPPED for users who
    target a concrete place and did not opt into remote — blank-location postings
    (Indeed/SparkHire/Workday fallbacks) are the main source of wrong-geo leakage.
    Set INGEST_STRICT_LOCATION=0 to restore the old 'let the AI decide' behavior."""
    return (os.environ.get("INGEST_STRICT_LOCATION", "1").strip().lower()
            not in ("0", "false", "no", "off"))


def _user_is_israel(user_locations: list[str]) -> bool:
    for ul in user_locations:
        u = (ul or "").strip().lower()
        if not u:
            continue
        if "israel" in u or any(tok in u for tok in _IL_TOKENS):
            return True
        # Any Israeli city, town or region in English (8 Dec 2026: Dimona,
        # Ganei Tikva, Kibbutz Mishmar HaEmek... were not recognised, so those
        # users' every Israeli job failed this check).
        if is_israeli_place(u):
            return True
    return False


def _accepts_remote(user_locations: list[str]) -> bool:
    """True only if the user explicitly wants remote-anywhere (NOT 'hybrid')."""
    for ul in user_locations:
        u = (ul or "").lower()
        if any(t in u for t in _REMOTE_ANYWHERE):
            return True
    return False


def passes_location(location: str, user_locations: list[str],
                    accept_remote: "bool | None" = None) -> bool:
    if not user_locations:
        return True
    loc = (location or "").strip().lower()
    if accept_remote is None:
        accept_remote = _accepts_remote(user_locations)
    if not loc:
        # Unknown location. Blank-location postings are the main wrong-geo leak,
        # so when the user targets a concrete place and did NOT opt into remote,
        # drop them. INGEST_STRICT_LOCATION=0 restores the permissive behavior.
        if _strict_location() and not accept_remote:
            return False
        return True
    # Israel-aware geographic match (covers Tel Aviv / Herzliya / "..., Israel" / Hybrid-in-Israel)
    if _user_is_israel(user_locations) and (any(t in loc for t in _IL_TOKENS)
                                            or is_israeli_job_location(loc)):
        # City-only (owner, 2026-12-17): a user who named cities gets jobs in those
        # cities - "Tel Aviv" is not Herzliya or Haifa. A job naming no city is kept;
        # a user who wrote the country or a region keeps the broad match.
        wanted = wanted_cities(user_locations)
        if wanted is None:
            return True
        got = job_cities(location or "")
        return (not got) or bool(got & wanted)
    # user-listed PLACE tokens — work-mode words excluded so "hybrid" never
    # counts as a location (a "Hybrid - London" job must NOT match an IL user).
    toks: set[str] = set()
    for ul in user_locations:
        for w in (ul or "").lower().replace(",", " ").replace("-", " ").split():
            if len(w) >= 3 and w not in _WORKMODE_WORDS:
                toks.add(w)
    if any(w in loc for w in toks):
        return True
    # remote-anywhere only if the user actually opted into remote (not hybrid)
    if accept_remote and any(t in loc for t in _REMOTE_ANYWHERE):
        return True
    return False


# Words every title shares. token_set_ratio scores a title by its common
# tokens, so with these alone "Tax Manager" matched "QA Manager" (86) and
# "Senior Backend Engineer" matched "Senior QA Engineer" (91): for a user whose
# role is named by one short word the title gate let everything through
# (Hezi, 16 Dec 2026, when Gemini was out of credits and nothing else filtered).
_GENERIC_TITLE_WORDS = {
    "senior", "sr", "junior", "jr", "mid", "lead", "leader", "leading", "head", "of", "the",
    "and", "for", "in", "to", "a", "an", "manager", "mgr", "management", "engineer",
    "engineering", "director", "team", "group", "principal", "staff", "chief", "officer",
    "vp", "vice", "president", "developer", "programmer", "specialist", "associate", "assistant", "consultant",
    "expert", "executive", "coordinator", "i", "ii", "iii", "iv", "1", "2", "3",
    # broad enough that sharing them says nothing about the role
    "software", "technical", "tech", "technology", "digital", "global",
}


def _core_words(norm_title: str) -> set:
    return {w for w in norm_title.split() if w not in _GENERIC_TITLE_WORDS}


# Role words that name the same job. One group per role; a user word in a group
# matches any word of that group in the job title ("QA Manager" ~ "Test Manager").
_SAME_ROLE_WORDS = [
    {"qa", "sqa", "qe", "test", "testing", "tester", "quality", "verification", "validation"},
    {"devops", "sre", "reliability", "platform"},
    {"ux", "ui", "design", "designer"},
    {"hr", "people", "talent", "personnel"},
    {"bi", "intelligence", "analytics", "insights", "data"},
    {"ml", "ai", "mlops", "machine", "learning", "llm", "genai"},
    {"pm", "product"},
    {"frontend", "front"},
    {"backend", "back"},
    {"fullstack", "full"},
]


def _word_matches(core: str, words: set) -> bool:
    for group in _SAME_ROLE_WORDS:
        if core in group and words & group:
            return True
    for w in words:
        if w == core:
            return True
        if len(core) <= 3 and w.endswith(core) and len(w) <= len(core) + 1:
            return True                  # "sqa" for "qa"
        if len(core) >= 5 and len(w) >= 5 and w[:5] == core[:5]:
            return True                  # "automation" / "automated", "analytics" / "analytical"
    return False


def _shares_core(job_norm: str, user_titles) -> bool:
    """True when the job title carries a word that names the user's role - from any
    of their titles ("Data Engineer" for a Data Scientist + AI Engineer) - or has no
    role word of its own ("Senior Software Engineer" is a broader version of "AI
    Software Engineer"). False only when the job names a different role and shares
    nothing but generic words ("Tax Manager" for "QA Manager"). Replayed on 13,512 real
    jobs of 196 users (16 Dec 2026) before it shipped."""
    words = set(job_norm.split())
    if not _core_words(job_norm):
        return True
    cores = set()
    for t in user_titles:
        cores |= _core_words(normalize_title(t))
    if not cores:
        return True
    return any(_word_matches(c, words) for c in cores)


def passes_title(title: str, user_titles: list[str],
                 user_keywords: list[str], threshold: float = 80.0, strict: bool = False) -> bool:
    """strict=True also needs a role word (_shares_core). Only the keyword scoring
    used when Gemini is down asks for it: on a normal day Gemini scores "Tax Manager"
    low for a QA lead, and replaying strict on every search (13,512 jobs, 196 users,
    16 Dec 2026) dropped 30 jobs users had approved or applied to."""
    # No titles to match against → don't filter on title (let the AI scorer decide).
    if not user_titles:
        return True
    nt = normalize_title(title)
    if not nt:
        return True
    for t in user_titles:
        tg = normalize_title(t)
        if not tg:
            continue
        if tg in nt or nt in tg:         # substring (e.g. "product manager" ⊂ "senior product manager")
            return True
        if _ratio(nt, tg) >= threshold and (not strict or _shares_core(nt, user_titles)):
            return True                  # fuzzy whole-title (token-set ratio) + the word that makes it this role

    # No single-shared-word fallback: with a title like "Forward Deployment
    # Engineer" present, a lone shared word ("engineer", "lead") would let through
    # unrelated roles (e.g. "Partner Solutions Engineer" / "CX Solution Engineer").
    # Require a real WHOLE-title match. user_keywords is intentionally not used as
    # a title qualifier (broad terms like "AI" over-match); keywords still drive
    # the search queries and the AI scorer elsewhere.
    return False


def passes(job_title: str, job_location: str,
           user_titles: list[str], user_locations: list[str],
           user_keywords: list[str], accept_remote: "bool | None" = None) -> bool:
    """Both gates must pass for an external job to be kept. ``accept_remote`` is
    derived from the user's own preferences when left as None (so a user who
    listed 'hybrid' but not 'remote' does NOT get remote-anywhere jobs)."""
    return (passes_location(job_location, user_locations, accept_remote)
            and passes_title(job_title, user_titles, user_keywords))
