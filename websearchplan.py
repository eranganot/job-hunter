"""
websearchplan.py - how much Google-grounded web search one user's search may run.

Why (2026-12-13): since Google moved our model to the Gemini 3.x family, every
Google Search query that Gemini runs is billed - $14 per 1,000 past 5,000 free
a month - and the supplemental web search ran up to 7 grounded prompts (each
several queries) on EVERY search, scheduled or "search now". That was ~70% of
a ₪150 day. Owner's decisions:
  * at most 3 searches per run (JH_WEB_SEARCH_QUERIES, default 3);
  * once a day per user: a second search the same day skips the web search
    (the job boards, paid pool and the rest still run);
  * shared between users only after a test shows it does not change what a
    user gets (a later step).

2026-12-16 - OFF by default (owner): "it does not give much value and only burns money
and tokens". JH_WEB_SEARCH_QUERIES now defaults to 0, so no grounded Gemini call runs;
set it (Railway) to 3 to bring the capped web search back. The rest of a search -
job boards, the paid pool, Track B and scoring - is unchanged.

Which 3 (when switched on): the first two title phrases plus the broad ATS-site query (the one
that finds direct apply links on Greenhouse / Lever / Comeet / Workday), or up
to three title phrases when there is no broad query.
"""
import os

FLAG = "web_search_day:%s"


def max_queries() -> int:
    try:
        return max(0, int((os.environ.get("JH_WEB_SEARCH_QUERIES") or "0").strip()))
    except ValueError:
        return 0


def plan(title_queries, broad_query=None, limit=None) -> list:
    """The searches to run, at most `limit` (default max_queries())."""
    limit = max_queries() if limit is None else limit
    titles = [q for q in (title_queries or []) if q]
    if limit <= 0:
        return []
    if broad_query and limit >= 2:
        return titles[:limit - 1] + [broad_query]
    return titles[:limit] or ([broad_query] if broad_query else [])


def ran_on(conn, user_id, day) -> bool:
    row = conn.execute("SELECT value FROM app_flags WHERE key=?", (FLAG % int(user_id),)).fetchone()
    return bool(row) and str(row[0]) == str(day)


def mark(conn, user_id, day) -> None:
    conn.execute("INSERT OR REPLACE INTO app_flags (key, value) VALUES (?, ?)", (FLAG % int(user_id), str(day)))
    conn.commit()
