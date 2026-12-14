"""
costreport.py - what running Job Hunter costs, per active user (GTM row 10a).

The owner, 2026-11-16: "I would like to see the running cost per active user
till now". Two numbers will sit on Admin -> Today:
  * running cost per active user (this module) - what the product costs to run;
  * paid cost per activated user - ad spend, read from Meta once ads start.
Kept apart so a rise in one cannot hide in the other.

What is counted, and where each number comes from:
  * Gemini - every call is in the llm_usage ledger (prompt and total tokens).
    Priced here at Google's published paid-tier rates. Output is billed
    INCLUDING thinking tokens, so billable output = total - prompt, not the
    candidates count. A model missing from PRICES is priced as Flash and named
    in `unpriced`, so a model change shows up instead of costing $0.
  * Google Search grounding (2026-12-13) - Gemini 3.x bills every search query
    the model runs: GROUNDING_FREE_MONTH a month free (shared by the billing
    account), then GROUNDING_USD_PER_1K. The ledger counts queries per call
    (llm_usage.search_queries, from the response); priced per calendar month.
    It was ~70% of the bill in Dec 2026 and was not counted before.
  * Services billed by the month (SERVICES): Railway, Resend, the domain, ads,
    and PostHog / Sentry / the Bright Data proxy where configured. Not visible
    from inside the app, so each is a Railway variable JH_COST_<KEY>_USD_MONTH
    (Railway also reads the older JH_HOSTING_USD_MONTH); spread evenly over the
    window. A required one that is unset is named, the total says it is
    incomplete, and nothing is guessed. 0 is a real answer (a free plan).
  * Paid job sources - each runs on a free monthly allowance (paidpool.py), so
    $0 while every one stays inside it; a source past its allowance is named.

Per active user per day = the window's cost / active user-days (a person with
at least one decision on a day counts once for that day).

Active user = a person (the test account excluded, the admin included - his
searches are in the cost too) who approved or passed on at least one job in
the window. A user whose daily search ran but who never looked is a cost, not
an active user.
"""
import os
from datetime import datetime, timedelta, timezone

# USD per 1M tokens: (input, output incl. thinking). Google AI Studio paid
# tier list prices, checked 2026-11-16 (ai.google.dev/gemini-api/docs/pricing).
PRICES = {
    # Read off the owner's Google bill (Dec 2026, SKUs "gemini 3.5 flash lite
    # text" in/out): $0.30 / $2.50 - the same as 2.5 Flash.
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
}
FALLBACK = "gemini-3.5-flash-lite"

# Google Search grounding on Gemini 3.x (ai.google.dev pricing, and the owner's
# bill: 8,577 queries = $120.08 in Dec 2026).
GROUNDING_FREE_MONTH = 5000
GROUNDING_USD_PER_1K = 14.0

# (key, label, required?) - required(env) says whether the service is in use.
# Monthly USD from JH_COST_<KEY>_USD_MONTH.
SERVICES = (
    ("railway", "Railway (hosting, Postgres, volumes)", lambda env: True),
    ("resend", "Resend (email)", lambda env: bool(env.get("RESEND_API_KEY"))),
    ("domain", "Domain job-hunter.work (yearly / 12)", lambda env: True),
    ("posthog", "PostHog (analytics)", lambda env: bool(env.get("JH_POSTHOG_KEY"))),
    ("sentry", "Sentry (errors)", lambda env: bool(env.get("JH_SENTRY_DSN"))),
    ("proxy", "Bright Data proxy (apply engine)", lambda env: bool(env.get("RESIDENTIAL_PROXY_URL"))),
    ("ads", "Ads (Meta and other)", lambda env: True),
    ("other", "Anything else", lambda env: False),
)
DECISIONS = ("job_approved", "job_rejected", "bulk_approve", "bulk_reject")


def _price(model):
    m = str(model or "").strip().lower()
    for name in sorted(PRICES, key=len, reverse=True):      # "flash-lite" before "flash"
        if m == name or m.startswith(name + "-"):
            return PRICES[name], True
    return PRICES[FALLBACK], False


def gemini_usd(prompt_tokens, total_tokens, model=FALLBACK):
    (pin, pout), _known = _price(model)
    out = max(int(total_tokens or 0) - int(prompt_tokens or 0), 0)
    return int(prompt_tokens or 0) / 1e6 * pin + out / 1e6 * pout


def _month_env(*names):
    for name in names:
        raw = os.environ.get(name, "").strip()
        if not raw:
            continue
        try:
            v = float(raw)
        except ValueError:
            return None
        return v if v >= 0 else None
    return None


def hosting_month_usd():
    return _month_env("JH_COST_RAILWAY_USD_MONTH", "JH_HOSTING_USD_MONTH")


def service_month_usd(key):
    if key == "railway":
        return hosting_month_usd()
    return _month_env("JH_COST_%s_USD_MONTH" % key.upper())


def _live(key, env, since_day, until):
    """(usd, note) from the service's own API for the window, or (None, why)."""
    if since_day is None or until is None:
        return None, ""
    try:
        import livecosts
    except ImportError as exc:
        return None, str(exc)
    start = datetime.strptime(since_day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if key == "railway" and livecosts.railway_configured(env):
        usd = livecosts.railway_usd(start, until, env)
        return usd, "" if usd is not None else (livecosts.last_error("railway") or "no answer")
    if key == "ads" and livecosts.meta_configured(env):
        got = livecosts.meta_spend_by_day(since_day, until.strftime("%Y-%m-%d"), env)
        if got is None:
            return None, livecosts.last_error("meta") or "no answer"
        note = "" if got["currency"].upper() == "USD" else "%s %.2f at the %s" % (
            got["currency"], got["native_total"], got.get("fx") or "converted")
        return round(sum(got["days"].values()), 2), note
    return None, ""


def services(days, env=None, since_day=None, until=None):
    """Every service billed by the month, for the window.

    Railway and Meta ads are read live from their own APIs when configured
    (livecosts.py) - the real usage cost of the window. Otherwise, or when the
    API does not answer, the typed-in monthly figure spread over `days`.
    """
    env = os.environ if env is None else env
    out = []
    for key, label, required in SERVICES:
        month = service_month_usd(key)
        need = bool(required(env))
        live_usd, note = _live(key, env, since_day, until) if key in ("railway", "ads") else (None, "")
        if live_usd is not None:
            out.append({"key": key, "label": label, "set": True, "required": need, "live": True,
                        "month_usd": month, "usd": round(live_usd, 2), "note": note,
                        "env": "JH_COST_%s_USD_MONTH" % key.upper()})
            continue
        if month is None and not need:
            continue
        out.append({"key": key, "label": label, "set": month is not None, "required": need, "live": False,
                    "month_usd": month, "usd": round(month * days / 30.0, 2) if month is not None else None,
                    "note": ("live read failed (%s); monthly figure used" % note) if note else "",
                    "env": "JH_COST_%s_USD_MONTH" % key.upper()})
    return out


def grounding_by_day(conn, since_day, until_day=None):
    """{day: search queries}, or None when the ledger predates the column
    (migration 61) - checked first, because a failed SELECT would abort a
    Postgres transaction."""
    import migrations
    if not migrations._has_column(conn, "llm_usage", "search_queries"):
        return None
    rows = conn.execute(
        "SELECT day, COALESCE(SUM(search_queries),0) AS q FROM llm_usage WHERE day >= ? "
        "GROUP BY day ORDER BY day", (since_day,)).fetchall()
    return {r["day"]: int(r["q"]) for r in rows if not until_day or r["day"] <= until_day}


def grounding_usd(by_day, since_day, free=None, per_1k=None):
    """Price queries per calendar month: the first `free` of each month cost $0.

    by_day must start at the first of since_day's month, so the free allowance
    already used earlier that month is taken into account."""
    free = GROUNDING_FREE_MONTH if free is None else free
    per_1k = GROUNDING_USD_PER_1K if per_1k is None else per_1k
    usd, queries, month, cum = 0.0, 0, None, 0
    for day in sorted(by_day):
        if day[:7] != month:
            month, cum = day[:7], 0
        q = int(by_day[day] or 0)
        paid = max(0, cum + q - free) - max(0, cum - free)
        cum += q
        if day >= since_day:
            queries += q
            usd += paid * per_1k / 1000.0
    return round(usd, 2), queries


def report(conn, days=30, now=None, test_user_ids=(), paid_sources=None):
    now = now or datetime.now(timezone.utc)
    days = max(1, min(int(days or 30), 90))                 # the ledger keeps 90 days
    since_day = (now - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    since_ts = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    test_ids = {int(i) for i in test_user_ids if i is not None}

    gem = {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "usd": 0.0, "test_account_usd": 0.0,
           "first_day": None, "by_purpose": {}, "unpriced": []}
    rows = conn.execute(
        "SELECT model, purpose, user_id, MIN(day) AS first_day, COALESCE(SUM(calls),0) AS calls, "
        "COALESCE(SUM(prompt_tokens),0) AS p, COALESCE(SUM(total_tokens),0) AS t "
        "FROM llm_usage WHERE day >= ? GROUP BY model, purpose, user_id", (since_day,)).fetchall()
    for r in rows:
        usd = gemini_usd(r["p"], r["t"], r["model"])
        if not _price(r["model"])[1] and r["model"] not in gem["unpriced"]:
            gem["unpriced"].append(r["model"])
        gem["calls"] += int(r["calls"])
        gem["prompt_tokens"] += int(r["p"])
        gem["output_tokens"] += max(int(r["t"]) - int(r["p"]), 0)
        gem["usd"] += usd
        if r["user_id"] is not None and int(r["user_id"]) in test_ids:
            gem["test_account_usd"] += usd
        gem["by_purpose"][r["purpose"]] = gem["by_purpose"].get(r["purpose"], 0.0) + usd
        if r["first_day"] and (gem["first_day"] is None or r["first_day"] < gem["first_day"]):
            gem["first_day"] = r["first_day"]
    # Grounding: per calendar month, from the first of since_day's month.
    by_day = grounding_by_day(conn, since_day[:8] + "01")
    g_usd, g_q = grounding_usd(by_day or {}, since_day)
    counted = sorted(d for d, q in (by_day or {}).items() if q)
    gem["grounding"] = {"queries": g_q, "usd": g_usd, "counted_since": counted[0] if counted else None,
                        "free_month": GROUNDING_FREE_MONTH, "usd_per_1k": GROUNDING_USD_PER_1K}
    if g_usd:
        gem["by_purpose"]["web search (Google queries)"] = gem["by_purpose"].get(
            "web search (Google queries)", 0.0) + g_usd
    gem["tokens_usd"] = round(gem["usd"], 2)
    gem["usd"] += g_usd
    gem["by_purpose"] = [{"purpose": k, "usd": round(v, 2)}
                         for k, v in sorted(gem["by_purpose"].items(), key=lambda kv: -kv[1])][:6]
    gem["usd"] = round(gem["usd"], 2)
    gem["test_account_usd"] = round(gem["test_account_usd"], 2)

    svc = services(days, since_day=since_day, until=now)
    month = hosting_month_usd()
    hosting = {"set": month is not None, "month_usd": month,
               "usd": round(month * days / 30.0, 2) if month is not None else None}
    services_usd = round(sum(x["usd"] or 0.0 for x in svc), 2)
    missing = [x["label"] for x in svc if x["required"] and not x["set"]]

    over = [s.get("label") or k for k, s in (paid_sources or {}).items()
            if int(s.get("month_used") or 0) > int(s.get("free_allowance") or 0)]
    sources = {"usd": 0.0 if not over else None, "over_allowance": over}

    marks = ",".join("?" for _ in DECISIONS)
    act = conn.execute(
        "SELECT a.user_id, u.role FROM activity_log a JOIN users u ON u.id = a.user_id AND COALESCE(u.is_active, 1)=1 "
        "WHERE a.event_type IN (%s) AND a.created_date >= ? GROUP BY a.user_id, u.role" % marks,
        (*DECISIONS, since_ts)).fetchall()
    people = [r for r in act if int(r["user_id"]) not in test_ids]
    active = len(people)
    # Active user-days: each (person, day) with a decision. Cost per active user
    # per day = the window's cost / these (GTM row 12): what one engaged day costs.
    user_days = sum(1 for r in conn.execute(
        "SELECT a.user_id, SUBSTR(a.created_date,1,10) FROM activity_log a JOIN users u ON u.id = a.user_id "
        "AND COALESCE(u.is_active, 1)=1 WHERE a.event_type IN (%s) AND a.created_date >= ? "
        "GROUP BY a.user_id, SUBSTR(a.created_date,1,10)" % marks, (*DECISIONS, since_ts)).fetchall()
        if int(r[0]) not in test_ids)
    active_admins = sum(1 for r in people if str(r["role"] or "") == "admin")

    total = gem["usd"] + services_usd + (sources["usd"] or 0.0)
    return {
        "days": days, "since": since_day,
        "gemini": gem, "hosting": hosting, "paid_sources": sources,
        "services": svc, "services_usd": services_usd, "missing": missing,
        "total_usd": round(total, 2),
        "complete": not missing and sources["usd"] is not None,
        "active_users": active, "active_admins": active_admins,
        "per_active_user_usd": round(total / active, 2) if active else None,
        "active_user_days": user_days,
        "per_active_user_day_usd": round(total / user_days, 3) if user_days else None,
    }


def day_cost(conn, day, env=None):
    """What one UTC day cost, everything included: Gemini tokens at list price,
    the grounding queries past the month's free allowance, and 1/30 of every
    monthly service. {'usd', 'gemini_usd', 'grounding_usd', 'queries',
    'services_usd', 'missing'}."""
    gem = 0.0
    for r in conn.execute(
            "SELECT model, COALESCE(SUM(prompt_tokens),0) AS p, COALESCE(SUM(total_tokens),0) AS t "
            "FROM llm_usage WHERE day = ? GROUP BY model", (day,)).fetchall():
        gem += gemini_usd(r["p"], r["t"], r["model"])
    by_day = grounding_by_day(conn, day[:8] + "01", until_day=day) or {}
    g_usd, g_q = grounding_usd(by_day, day)
    import livecosts
    start, end = livecosts.day_bounds(day)
    svc = services(1, env, since_day=day, until=end)
    s_usd = round(sum(x["usd"] or 0.0 for x in svc), 2)
    return {"usd": round(gem + g_usd + s_usd, 2), "gemini_usd": round(gem, 2), "grounding_usd": g_usd,
            "queries": g_q, "services_usd": s_usd,
            "missing": [x["label"] for x in svc if x["required"] and not x["set"]]}
