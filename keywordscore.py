"""Keyword scoring: what scores jobs when Gemini cannot (no key, an error, or
prepaid credits used up - gemini.BillingExhausted pauses it for hours).

16 Dec 2026 (Hezi, user 133): Gemini's credits ran out in the morning and every
search in the pause was scored here. A job scored 30+ from keywords in its
description plus a location match alone, with no title match, so a QA lead's
daily picks were Backend, Full Stack, Tax and Program Manager roles, each "Matched
by title and skills". Now a job needs a title match before it is kept at all:
without the AI, the title is the only real evidence the role is the user's.
"""

KEEP_AT = 30          # lowest score kept (unchanged)
TITLE_POINTS = 50
KEYWORD_POINTS = 5    # per keyword found in the description, up to KEYWORD_CAP
KEYWORD_CAP = 70
LOCATION_POINTS = 10
MAX_SCORE = 95


def score(title_ok: bool, description: str, location: str, keywords, locations):
    """The job's keyword score, or None when it is not kept (no title match, or
    under KEEP_AT)."""
    if not title_ok:
        return None
    desc = (description or "").lower()
    loc = (location or "").lower()
    total = TITLE_POINTS
    for kw in keywords or []:
        if kw and kw.lower() in desc:
            total += KEYWORD_POINTS
        if total >= KEYWORD_CAP:
            break
    for place in locations or []:
        if place and (place.lower() in loc or "remote" in loc or "israel" in loc):
            total += LOCATION_POINTS
            break
    if total < KEEP_AT:
        return None
    return min(total, MAX_SCORE)
