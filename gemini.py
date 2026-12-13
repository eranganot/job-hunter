"""
gemini.py - the only place in this app that talks to the Gemini API.

Why this module exists
----------------------
Before it, ten separate call sites built their own URL and called urlopen
themselves: four in ai_analysis.py, five in app.py, one in apply_engine.py.
Three of them went through app._gemini_generate and got retry/backoff on 429;
the other seven did not, which is the mechanism behind the two logged incidents
where "Gemini 429s degraded prod scoring" - a single un-retried 429 dropped
scoring to the weak keyword heuristic and nothing said so.

Ten doors also means a spend ceiling can only be enforced ten times, and the
eleventh call site someone adds next month silently bypasses it. So: one door.

What it enforces
----------------
  * GLOBAL daily ceiling - the runaway-loop guard. A bug that spins Gemini
    calls in a tight loop is the failure mode that actually costs money
    overnight; a finite ceiling stops it even when nobody is watching.
  * PER-USER daily ceiling - the abuse guard. Matters the moment signups are
    public: one account cannot spend everyone else's budget.

Both are counted in CALLS and in TOKENS (Gemini returns usageMetadata on every
generateContent response). Tokens are the real unit of cost, calls are the unit
that is always available - if a response arrives without usageMetadata the call
is still counted, so the guard degrades to call-counting rather than to nothing.

Defaults are deliberately generous. Nothing here has ever been measured on this
app, and a ceiling invented from nothing that throttles nine real users is a
worse outcome than no ceiling at all. The defaults are set well above anything
normal use can reach and comfortably below what a runaway loop does in an hour;
once a week of real rows exists in llm_usage, tighten them with JH_LLM_* env
vars - no deploy needed.

Breach behaviour is the CALLER's decision, which is why this raises a typed
BudgetExceeded rather than returning a sentinel: job scoring should fall back
to the keyword heuristic it already has, while a cover letter should fail
loudly rather than hand the user something it did not generate.

Scope, stated because it will matter later: the running totals are per-process
memory, re-synced from the database every _SYNC_EVERY seconds. The app runs as
one instance, so today the totals are exact. Run two and each undercounts by
up to the other's activity within a sync window - at which point this wants
Redis, the same conclusion ratelimit.py reaches for the same reason.
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# Route this module's print() calls through the logging module: timestamps,
# levels, the module name, and the request id of the request in flight.
import log as _log
print = _log.make_print(__name__)  # noqa: A001 - see log.py


API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
# The model is named here and nowhere else (2026-12-13). It used to be
# "gemini-2.5-flash", which Google started redirecting to gemini-3.5-flash-lite
# on 2026-12-01 without a word to this app: the bill changed model, the ledger
# kept saying 2.5, and the 3.x per-search-query grounding price arrived with it.
# Owner's choice: 3.5 Flash-Lite, pinned. JH_GEMINI_MODEL overrides it (Railway
# env, no deploy) - for a rollback or a measured comparison, not a habit.
PINNED_MODEL = "gemini-3.5-flash-lite"


def default_model() -> str:
    return (os.environ.get("JH_GEMINI_MODEL") or "").strip() or PINNED_MODEL


DEFAULT_MODEL = PINNED_MODEL   # kept for importers; generate() reads default_model()

_LOCK = threading.RLock()
_DAY = ""                      # UTC day the counters below describe
_GLOBAL = {"calls": 0, "tokens": 0}
_PER_USER: dict[int, dict] = {}   # user_id -> {"calls": n, "tokens": n}
_LAST_SYNC = 0.0
_SYNC_EVERY = 30               # seconds; see the multi-instance note above
_ALERTED: set = set()          # (day, scope) already alerted on, so one breach
                               # does not send one notification per blocked call

_SERVED: dict = {}             # (asked, served) -> calls today: what Google
                               # actually ran, from each response's modelVersion
_SERVED_WARNED: set = set()    # (asked, served) pairs already reported
_GROUNDED = {"calls": 0, "searched": 0, "queries": 0}   # today: calls sent with the
                               # google_search tool, how many ran >= 1 Google query
_PENDING: list = []            # rows the ledger could not write yet
_MAX_PENDING = 500

# Injected by app.py at import time so this module never imports app or db
# directly (both import paths that would close a circle).
_ledger_writer = None
_alert_sender = None


_CURRENT = threading.local()


class bind_user:
    """Attribute every Gemini call on THIS thread to a user, as a context manager.

    ai_analysis.py takes user_id as an explicit argument, which is the clearer
    shape and the one to prefer. apply_engine.py cannot: its LLM calls sit three
    levels down from the run inside a helper (_claude) that eight call sites
    share, and threading an id through all of them would be churn for no reading
    benefit. So the apply run binds once and the helper stays as it is.

    Thread-local, not global, so two users' runs cannot be attributed to each
    other. It does NOT cross into threads the bound code spawns - a spawned
    thread records against no user, which undercounts that user rather than
    charging the wrong one. An explicit user_id argument always wins over the
    binding.
    """

    def __init__(self, user_id):
        self.user_id = user_id
        self._prev = None

    def __enter__(self):
        self._prev = getattr(_CURRENT, "user_id", None)
        _CURRENT.user_id = self.user_id
        return self

    def __exit__(self, *exc):
        _CURRENT.user_id = self._prev
        return False


def current_user():
    return getattr(_CURRENT, "user_id", None)


class BudgetExceeded(RuntimeError):
    """Raised INSTEAD of calling Gemini, when a ceiling is already spent.

    Carries the scope that tripped so callers and logs can say which one.
    """

    def __init__(self, scope: str, used: int, limit: int, unit: str):
        self.scope, self.used, self.limit, self.unit = scope, used, limit, unit
        super().__init__(
            "Gemini %s daily ceiling reached: %s %s used of %s"
            % (scope, used, unit, limit)
        )


class BillingExhausted(BudgetExceeded):
    """Gemini is refusing calls for billing (see the billing section below).
    A BudgetExceeded, so every caller that already falls back on a spent
    budget - scoring to keywords, cover letters failing loudly - does the
    same here."""

    def __init__(self, message: str, paused_until: float = 0.0):
        self.scope, self.used, self.limit, self.unit = "billing", 0, 0, "billing"
        self.paused_until = paused_until
        RuntimeError.__init__(self, message)


# ── limits ────────────────────────────────────────────────────────────────────

def _limit(name: str, default: int) -> int:
    try:
        return int(os.environ.get("JH_LLM_%s" % name, default))
    except (TypeError, ValueError):
        return default


def limits() -> dict:
    """Current ceilings. 0 means unlimited, so a limit can be switched off
    without a code change if one of them turns out to be wrong in production."""
    return {
        # JH-5 (2026-11-05): defaults = production's measured settings (4,000 /
        # 300; peak day 242 calls). They were 50,000 / 1,500, which is what an
        # environment WITHOUT the variables - staging - actually ran with.
        "global_calls":   _limit("GLOBAL_CALLS", 4000),
        "global_tokens":  _limit("GLOBAL_TOKENS", 0),
        "user_calls":     _limit("USER_CALLS", 300),
        "user_tokens":    _limit("USER_TOKENS", 0),
        "enforce":        _limit("ENFORCE", 1),
    }


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ── counters ──────────────────────────────────────────────────────────────────

def set_ledger_writer(fn):
    """fn(day, user_id, purpose, model, calls, prompt_tokens, output_tokens,
    total_tokens, ok, error) -> None. Set by app.py."""
    global _ledger_writer
    _ledger_writer = fn


def set_alert_sender(fn):
    """fn(message) -> None. Set by app.py; used once per day per breached scope."""
    global _alert_sender
    _alert_sender = fn


def set_sync_source(fn):
    """fn(day) -> {"global": {...}, "users": {uid: {...}}}. Set by app.py so a
    restart does not hand the day a fresh, empty budget."""
    global _sync_source
    _sync_source = fn


def set_history_source(fn):
    """fn(days) -> [{"day","calls","tokens","users"}, ...]. Set by app.py.

    Same reason as the other three: this module must never import app or db,
    so the ledger reaches it only through a callback.
    """
    global _history_source
    _history_source = fn


_sync_source = None
_history_source = None


def _roll_day_locked(day: str):
    global _DAY, _GLOBAL, _PER_USER, _LAST_SYNC
    _DAY = day
    _GLOBAL = {"calls": 0, "tokens": 0}
    _PER_USER = {}
    _LAST_SYNC = 0.0
    _SERVED.clear()
    _GROUNDED.update({"calls": 0, "searched": 0, "queries": 0})


def _sync_locked(day: str, force: bool = False):
    """Re-seed the in-memory counters from the ledger.

    Without this a restart hands the current day a clean budget, which is
    exactly the wrong behaviour when the thing that restarted the process was
    the runaway loop the ceiling is meant to stop.
    """
    global _LAST_SYNC
    now = time.time()
    if not force and now - _LAST_SYNC < _SYNC_EVERY:
        return
    _LAST_SYNC = now
    if _sync_source is None:
        return
    try:
        data = _sync_source(day) or {}
    except Exception as e:                       # ledger unavailable: keep going
        print("[gemini] usage sync failed (non-fatal): %s" % e)
        return
    g = data.get("global") or {}
    _GLOBAL["calls"] = max(_GLOBAL["calls"], int(g.get("calls") or 0))
    _GLOBAL["tokens"] = max(_GLOBAL["tokens"], int(g.get("tokens") or 0))
    for uid, row in (data.get("users") or {}).items():
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue
        cur = _PER_USER.setdefault(uid, {"calls": 0, "tokens": 0})
        cur["calls"] = max(cur["calls"], int(row.get("calls") or 0))
        cur["tokens"] = max(cur["tokens"], int(row.get("tokens") or 0))


def usage(user_id: int | None = None) -> dict:
    """Today's totals. Cheap; safe to call from a health endpoint."""
    day = _today()
    with _LOCK:
        if day != _DAY:
            _roll_day_locked(day)
        _sync_locked(day)
        out = {"day": day, "global": dict(_GLOBAL), "limits": limits(), "billing": billing_status(),
               "model": default_model(),
               # What Google ran today, by what we asked for: {"asked -> served": calls}.
               # Equal names on both sides is the normal case; anything else is a
               # silent swap like the 2026-12-01 redirect.
               "served": {"%s -> %s" % k: v for k, v in sorted(_SERVED.items())},
               # Calls that offered Google Search and how many used it: a model
               # that answers grounded prompts from memory runs 0 queries (and
               # its links are invented) - visible here, not only on the bill.
               "grounding": dict(_GROUNDED)}
        if user_id is not None:
            out["user"] = dict(_PER_USER.get(int(user_id), {"calls": 0, "tokens": 0}))
        return out


def history(days: int = 14) -> list:
    """Per-day global totals for the last `days` days, newest first.

    The ceiling shipped generous on purpose (nothing here had ever been
    measured), and STATUS has carried "set it from the real number" as an open
    item ever since. `usage()` only reports TODAY, so the real number was never
    visible from outside the box - which is why the item kept being restated
    instead of closed. This is the evidence, in the one place already checked
    on every deploy.

    Read-only, aggregate and cheap: one grouped scan of an indexed column.
    """
    if _history_source is None:
        return []
    try:
        return list(_history_source(int(days)) or [])
    except Exception as exc:
        # Never take health down for a statistic - but never swallow it either.
        # On 2026-09-20 one smoke run got {"error": "list index out of range"}
        # back from here and every later read was clean; the exception had
        # been reduced to its message, so there was no traceback anywhere to
        # say which line raised it. The traceback now goes to the log.
        import traceback
        print("[gemini] history read failed (non-fatal): %r\n%s"
              % (exc, traceback.format_exc()))
        return [{"error": ("%s: %s" % (type(exc).__name__, exc))[:160]}]


def _alert_locked(scope: str, message: str):
    key = (_DAY, scope)
    if key in _ALERTED:
        return
    _ALERTED.add(key)
    if _alert_sender is None:
        print("[gemini] BREACH (no alert channel): %s" % message)
        return
    try:
        _alert_sender(message)
    except Exception as e:
        print("[gemini] breach alert failed (non-fatal): %s" % e)


# ── Billing exhausted: pause instead of failing every call ───────────────────
#
# 2026-10-25: the Gemini project's prepaid credits ran out. Google answered
# every call with HTTP 402 RESOURCE_EXHAUSTED ("Your prepayment credits are
# depleted"), and each failure became its own Sentry event (53 from one link
# report). Credits return only when someone pays, so retrying is pointless: the
# first billing refusal PAUSES Gemini for JH_LLM_BILLING_PAUSE_MIN minutes
# (default 180). While paused, generate() raises BillingExhausted without
# touching the network, which callers already handle as a spent budget
# (scoring falls back to keywords, cover letters fail loudly). The admin is
# alerted once per day. The first call after the pause tries again, so paid-up
# credits resume service on their own.

GEMINI_PAUSED_MARKER = "[gemini-paused]"   # errors.py drops log events carrying it
_BILLING = {"paused_until": 0.0, "since": "", "last_error": "", "skipped": 0, "trips": 0}


def _billing_pause_minutes() -> int:
    try:
        return max(1, int(os.environ.get("JH_LLM_BILLING_PAUSE_MIN", "180")))
    except ValueError:
        return 180


def is_billing_error(code: int, body: str) -> bool:
    """402, or RESOURCE_EXHAUSTED that talks about money rather than rate."""
    low = (body or "").lower()
    if code == 402:
        return True
    return "resource_exhausted" in low and any(w in low for w in ("prepay", "billing", "credits"))


def billing_status() -> dict:
    with _LOCK:
        until = _BILLING["paused_until"]
        paused = time.time() < until
        return {
            "paused": paused,
            "paused_until": (datetime.fromtimestamp(until, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                             if until else None),
            "since": _BILLING["since"] or None,
            "last_error": _BILLING["last_error"] or None,
            "skipped_calls": _BILLING["skipped"],
            "trips": _BILLING["trips"],
        }


def _trip_billing_pause(error: str) -> float:
    minutes = _billing_pause_minutes()
    with _LOCK:
        until = time.time() + minutes * 60
        _BILLING["paused_until"] = until
        _BILLING["since"] = _BILLING["since"] or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        _BILLING["last_error"] = (error or "")[:300]
        _BILLING["trips"] += 1
        _alert_locked(
            "billing",
            "\U000026A0 Job-Hunter: Gemini refused a call for BILLING (%s). AI scoring, search, CV "
            "analysis and cover letters are degraded. Gemini is paused for %d min and retried after; "
            "top up the project in Google AI Studio to restore it."
            % ((error or "")[:120], minutes),
        )
    return until


# ── the plan's daily AI cap (Phase 5b) ───────────────────────────────────────
#
# plans.py gives each plan "AI calls per day" (Free 30, Premium 300, Expert 600,
# admin none). The per-user env ceiling (JH_LLM_USER_CALLS) stays as a safety
# net; the stricter of the two applies. Reaching the PLAN cap is expected
# behaviour, not a cost incident, so it blocks without alerting the admin - the
# env ceilings still alert. app.py installs the resolver; it is cached per user
# for a few minutes so a scoring run is not a database query per call.

_PLAN_CAP_RESOLVER = None
_PLAN_CAP_CACHE: dict = {}
_PLAN_CAP_TTL_S = 300


def set_plan_cap_resolver(fn):
    """fn(user_id) -> int | None (None = no plan cap)."""
    global _PLAN_CAP_RESOLVER
    _PLAN_CAP_RESOLVER = fn
    _PLAN_CAP_CACHE.clear()


def _plan_cap(user_id):
    if _PLAN_CAP_RESOLVER is None or user_id is None:
        return None
    hit = _PLAN_CAP_CACHE.get(user_id)
    if hit and time.monotonic() - hit[0] < _PLAN_CAP_TTL_S:
        return hit[1]
    try:
        cap = _PLAN_CAP_RESOLVER(user_id)
    except Exception as e:
        print("[gemini] WARNING plan cap lookup failed for user %s: %s" % (user_id, e))
        return None
    _PLAN_CAP_CACHE[user_id] = (time.monotonic(), cap)
    return cap


def check(user_id: int | None = None, cost: int = 1):
    """Raise BudgetExceeded if this call would cross a ceiling.

    Alerting happens whether or not enforcement is on: knowing the ceiling was
    crossed is the point, blocking is the consequence.
    """
    lim = limits()
    day = _today()
    with _LOCK:
        if day != _DAY:
            _roll_day_locked(day)
        _sync_locked(day)
        breaches = []
        if lim["global_calls"] and _GLOBAL["calls"] + cost > lim["global_calls"]:
            breaches.append(("global", _GLOBAL["calls"], lim["global_calls"], "calls"))
        if lim["global_tokens"] and _GLOBAL["tokens"] >= lim["global_tokens"]:
            breaches.append(("global", _GLOBAL["tokens"], lim["global_tokens"], "tokens"))
        if user_id is not None:
            u = _PER_USER.get(int(user_id), {"calls": 0, "tokens": 0})
            if lim["user_calls"] and u["calls"] + cost > lim["user_calls"]:
                breaches.append(("user:%s" % user_id, u["calls"], lim["user_calls"], "calls"))
            if lim["user_tokens"] and u["tokens"] >= lim["user_tokens"]:
                breaches.append(("user:%s" % user_id, u["tokens"], lim["user_tokens"], "tokens"))
        if not breaches:
            cap = _plan_cap(user_id)
            if cap is not None and user_id is not None:
                u = _PER_USER.get(int(user_id), {"calls": 0, "tokens": 0})
                if u["calls"] + cost > cap:
                    raise BudgetExceeded("plan:%s" % user_id, u["calls"], cap, "calls")
            return
        scope, used, limit, unit = breaches[0]
        _alert_locked(
            scope,
            "\U000026A0 Job-Hunter: Gemini %s daily ceiling reached - %s %s of %s used "
            "(%s). Calls are %s."
            % (scope, used, unit, limit, day,
               "BLOCKED" if lim["enforce"] else "still going through (JH_LLM_ENFORCE=0)"),
        )
        if lim["enforce"]:
            raise BudgetExceeded(scope, used, limit, unit)


def _record(user_id, purpose, model, prompt_tokens, output_tokens, total_tokens,
            ok=True, error="", latency_s=0.0, search_queries=0):
    try:  # PostHog LLM analytics: metadata only (analytics.ai_generation), never raises
        import analytics
        analytics.ai_generation(user_id, purpose, model, prompt_tokens, output_tokens, latency_s,
                                ok=ok, error=error, total_tokens=total_tokens)
    except Exception as exc:
        print("[gemini] WARNING analytics hook failed (non-fatal): %s" % exc)
    day = _today()
    with _LOCK:
        if day != _DAY:
            _roll_day_locked(day)
        _GLOBAL["calls"] += 1
        _GLOBAL["tokens"] += int(total_tokens or 0)
        if user_id is not None:
            cur = _PER_USER.setdefault(int(user_id), {"calls": 0, "tokens": 0})
            cur["calls"] += 1
            cur["tokens"] += int(total_tokens or 0)
    row = (day, user_id, purpose, model, 1, int(prompt_tokens or 0),
           int(output_tokens or 0), int(total_tokens or 0), 1 if ok else 0,
           (error or "")[:300], int(search_queries or 0))
    _flush(row)


def _flush(row=None):
    """Write to the ledger, holding rows back if the database is unavailable.

    A failed ledger write must never fail a Gemini call that already succeeded -
    the user's work is done and the row is only accounting. But dropping it
    silently would make the ceiling drift below the truth, so rows queue and go
    in on the next successful write.
    """
    with _LOCK:
        if row is not None:
            _PENDING.append(row)
            if len(_PENDING) > _MAX_PENDING:
                del _PENDING[: len(_PENDING) - _MAX_PENDING]
        if _ledger_writer is None or not _PENDING:
            return
        batch, del_count = list(_PENDING), len(_PENDING)
    try:
        for r in batch:
            _ledger_writer(*r)
    except Exception as e:
        print("[gemini] ledger write failed (queued, non-fatal): %s" % e)
        return
    with _LOCK:
        del _PENDING[:del_count]


def _usage_from(result: dict) -> tuple:
    """Pull token counts out of a generateContent response.

    Defensive on purpose: the guard must keep working if the field is renamed
    or absent, degrading to call-counting rather than to a crash.
    """
    meta = (result or {}).get("usageMetadata") or {}
    p = meta.get("promptTokenCount") or 0
    o = meta.get("candidatesTokenCount") or 0
    t = meta.get("totalTokenCount") or 0
    if not t:
        # Some responses count thinking separately; fall back to the sum.
        t = int(p or 0) + int(o or 0) + int(meta.get("thoughtsTokenCount") or 0)
    return int(p or 0), int(o or 0), int(t or 0)


def _offers_search(body) -> bool:
    tools = body.get("tools") if isinstance(body, dict) else None
    return any(isinstance(t, dict) and ("google_search" in t or "googleSearch" in t) for t in (tools or []))


def search_queries_in(result: dict) -> int:
    """Google Search queries Gemini ran for this response (grounding).

    Gemini 3.x bills grounding per QUERY ($14 / 1,000 past 5,000 free a month),
    and one grounded prompt can run several; the response lists them in
    groundingMetadata.webSearchQueries. Before 2026-12-13 nothing counted them,
    and they were ~70% of the bill.
    """
    n = 0
    for cand in (result or {}).get("candidates") or []:
        gm = (cand or {}).get("groundingMetadata") or {}
        n += len(gm.get("webSearchQueries") or [])
    return n


def _served_model(result: dict, asked: str) -> str:
    """The model Google says it ran (`modelVersion`), else the one we asked for.

    Recorded in the ledger instead of the requested name, so cost is priced on
    what was billed. A mismatch is logged as an ERROR once per pair per process,
    which reaches Sentry: the 2026-12-01 redirect changed the bill for twelve
    days before anyone looked.
    """
    served = str((result or {}).get("modelVersion") or "").strip() or asked
    norm = served.split("/")[-1]
    key = (asked, norm)
    with _LOCK:
        _SERVED[key] = _SERVED.get(key, 0) + 1
        first = key not in _SERVED_WARNED
        _SERVED_WARNED.add(key)
    if first and not (norm == asked or norm.startswith(asked + "-")):
        print("[gemini] ERROR asked for %s but Google ran %s - the model was swapped; "
              "cost and quality now follow %s" % (asked, norm, norm))
    return norm


def thinking_for(model: str, body: dict) -> dict:
    """Translate the 2.5-era thinkingBudget to a 3.x thinkingLevel.

    Every call site sends generationConfig.thinkingConfig = {thinkingBudget: 0}
    ("no thinking", which 2.5 Flash honoured). Gemini 3 models are controlled by
    thinkingLevel; their "no thinking" is "minimal" (3.5 Flash-Lite's default).
    Done here, once, so the ten call sites keep their bodies.
    """
    if not str(model).startswith("gemini-3"):
        return body
    gc = body.get("generationConfig") if isinstance(body, dict) else None
    tc = gc.get("thinkingConfig") if isinstance(gc, dict) else None
    if not isinstance(tc, dict) or "thinkingBudget" not in tc:
        return body
    budget = tc.pop("thinkingBudget")
    if "thinkingLevel" not in tc:
        tc["thinkingLevel"] = "minimal" if not budget else ("low" if int(budget) <= 2048 else "high")
    return body


def api_key(explicit: str = "") -> str:
    return (explicit
            or os.environ.get("GEMINI_API_KEY", "")
            or os.environ.get("GEMINI_KEY", ""))


def generate(body, *, purpose: str, user_id: int | None = None,
             key: str = "", model: str | None = None,
             timeout: int = 90, retries: int = 4) -> dict:
    """POST one generateContent request. The ONLY way this app calls Gemini.

    `body` is the request dict (or pre-encoded bytes, for the call sites that
    already built one) - each caller keeps its own prompt shape and its own
    response parsing; only the metered middle is shared.

    Retries 429/500/503 with exponential backoff, honouring Retry-After. This
    was app._gemini_generate, which only three of the ten call sites used.
    """
    model = model or default_model()
    if user_id is None:
        user_id = current_user()
    # Staging tests (C12): answer locally, still metered by the ceilings.
    import fakeai
    if fakeai.enabled():
        check(user_id=user_id)
        result = fakeai.respond(purpose, body)
        p, o, t = _usage_from(result)
        _record(user_id, purpose, model + "-fake", p, o, t, ok=True)
        return result
    k = api_key(key)
    if not k:
        raise ValueError("GEMINI_API_KEY not configured.")
    with _LOCK:
        _until = _BILLING["paused_until"]
        if time.time() < _until:
            _BILLING["skipped"] += 1
    if time.time() < _until:
        raise BillingExhausted(
            "%s Gemini billing exhausted - call skipped until %s UTC"
            % (GEMINI_PAUSED_MARKER, datetime.fromtimestamp(_until, timezone.utc).strftime("%H:%M")),
            _until)
    check(user_id=user_id)

    if isinstance(body, (bytes, bytearray)):
        try:
            body = json.loads(bytes(body).decode("utf-8"))
        except ValueError:
            pass                      # not JSON: send as given
    if isinstance(body, (bytes, bytearray)):
        data = bytes(body)
    else:
        data = json.dumps(thinking_for(model, body)).encode("utf-8")
    # JH-2: the key travels in the x-goog-api-key header, not ?key= - a URL
    # lands in exception messages and Sentry's http breadcrumbs.
    url = "%s/%s:generateContent" % (API_BASE, model)

    last = None
    _t0 = time.time()
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url, data=data, method="POST",
                headers={"Content-Type": "application/json", "x-goog-api-key": k})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            p, o, t = _usage_from(result)
            nq = search_queries_in(result)
            if _offers_search(body):
                with _LOCK:
                    _GROUNDED["calls"] += 1
                    _GROUNDED["searched"] += 1 if nq else 0
                    _GROUNDED["queries"] += nq
            _record(user_id, purpose, _served_model(result, model), p, o, t, ok=True,
                    latency_s=time.time() - _t0, search_queries=nq)
            return result
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 503) and attempt < retries:
                ra = e.headers.get("Retry-After") if e.headers else None
                delay = (float(ra) if (ra and str(ra).isdigit())
                         else min(2 ** attempt + random.random(), 30))
                print("[gemini] HTTP %s on %s - backoff retry %s/%s in %.1fs"
                      % (e.code, purpose, attempt + 1, retries, delay))
                time.sleep(delay)
                continue
            body_txt = ""
            try:
                body_txt = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            # A failed call still consumed quota at Google's end on some error
            # classes, and more importantly a loop of failures is exactly what
            # a ceiling should stop - so failures are recorded too.
            _record(user_id, purpose, model, 0, 0, 0, ok=False,
                    error="HTTP %s %s" % (e.code, body_txt), latency_s=time.time() - _t0)
            if is_billing_error(e.code, body_txt):
                _until = _trip_billing_pause("HTTP %s %s" % (e.code, body_txt))
                raise BillingExhausted(
                    "Gemini billing exhausted (HTTP %s) - pausing Gemini until %s UTC: %s"
                    % (e.code, datetime.fromtimestamp(_until, timezone.utc).strftime("%H:%M"), body_txt[:160]),
                    _until)
            raise RuntimeError("Gemini API error %s: %s" % (e.code, body_txt))
        except Exception as e:
            last = e
            if attempt < retries:
                time.sleep(min(2 ** attempt, 8))
                continue
            _record(user_id, purpose, model, 0, 0, 0, ok=False, error=str(e), latency_s=time.time() - _t0)
            raise
    raise last  # pragma: no cover


def generate_text(body, **kw) -> str:
    """generate(), then the first candidate's text. Most callers want this."""
    result = generate(body, **kw)
    return result["candidates"][0]["content"]["parts"][0]["text"]


def reset_for_tests():
    with _LOCK:
        _roll_day_locked("")
        _BILLING.update({"paused_until": 0.0, "since": "", "last_error": "", "skipped": 0, "trips": 0})
        _ALERTED.clear()
        _SERVED_WARNED.clear()
        del _PENDING[:]
