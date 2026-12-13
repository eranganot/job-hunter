"""
livecosts.py - Railway and Meta ads cost read live from their APIs.

Owner, 2026-12-13: "The cost of railway should be real and live and not only
the monthly cost. Same for the meta ads." Both used to be a monthly number typed
into Railway (JH_COST_RAILWAY_USD_MONTH / JH_COST_ADS_USD_MONTH), spread evenly.

Railway
    The public GraphQL API's `usage` query - the same one Railway's own CLI uses
    for `railway usage` - returns the project's resource minutes for any date
    range (CPU vCPU-minutes, memory GB-minutes, egress GB, volume and backup
    GB-minutes). Dollars = those x Railway's prices, the CLI's own constants
    (railwayapp/cli src/commands/usage.rs, Dec 2026): $20 per vCPU-month,
    $10 per GB-month of memory, $0.05 per GB egress, $0.15 per GB-month of
    volume or backup, with a month of 43,200 minutes. The plan fee (Hobby /
    Pro) is not usage and is not counted here.
      RAILWAY_COST_PROJECT_TOKEN  a project token (Project settings -> Tokens),
                                  sent as Project-Access-Token; or
      RAILWAY_COST_API_TOKEN      a workspace / account token (Bearer) - reaches
                                  every project, so prefer the project token;
      RAILWAY_PROJECT_ID          set by Railway itself on every deploy.

Meta ads
    The Marketing API's ad-account insights, `spend` per day, with a system-user
    token that has ads_read only (it can read reports, not change ads).
      META_ADS_TOKEN, META_AD_ACCOUNT_ID (digits, with or without "act_").
    A non-dollar account (Job Hunter's is in shekels) is converted at the Bank
    of Israel's official representative rate, read live from its public API
    (boi.org.il/PublicApi/GetExchangeRate?key=USD, no key needed; owner:
    "use the real exchange rate and not a fixed one"), cached for an hour.
    Only if that cannot be read is JH_FX_<CUR>_PER_USD used, and without
    either the spend is reported as not converted - never guessed.

Every answer is cached for CACHE_S (an hour) so the Admin page and the
10-minute alert loop cost at most one call per range an hour. A failed call
returns None with the reason - the report then says so and falls back to the
typed-in monthly figure, never to 0.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

RAILWAY_API = "https://backboard.railway.com/graphql/v2"
BOI_RATE_API = "https://boi.org.il/PublicApi/GetExchangeRate?key=%s"
META_API = "https://graph.facebook.com/%s" % (os.environ.get("META_API_VERSION", "").strip() or "v25.0")
CACHE_S = 3600

MINUTES_IN_MONTH = 43_200.0
RAILWAY_PRICES = {                       # USD per unit of the measurement's value
    "CPU_USAGE": 20.0 / MINUTES_IN_MONTH,         # vCPU-minutes
    "MEMORY_USAGE_GB": 10.0 / MINUTES_IN_MONTH,   # GB-minutes
    "NETWORK_TX_GB": 0.05,                        # GB
    "DISK_USAGE_GB": 0.15 / MINUTES_IN_MONTH,     # GB-minutes
    "BACKUP_USAGE_GB": 0.15 / MINUTES_IN_MONTH,   # GB-minutes
}
_USAGE_QUERY = """
query JobHunterUsage($projectId: String!, $measurements: [MetricMeasurement!]!,
                     $startDate: DateTime!, $endDate: DateTime!) {
  usage(projectId: $projectId, measurements: $measurements, groupBy: [PROJECT_ID],
        startDate: $startDate, endDate: $endDate) {
    measurement
    value
  }
}
"""

_LOCK = threading.Lock()
_CACHE: dict = {}          # key -> (stored_at, value)
_LAST_ERROR: dict = {}     # "railway"/"meta" -> last failure text


def _cached(key, fetch):
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
    value = fetch()
    if value is not None:
        with _LOCK:
            _CACHE[key] = (now, value)
    return value


def clear_cache():
    with _LOCK:
        _CACHE.clear()
        _LAST_ERROR.clear()


def last_error(source):
    return _LAST_ERROR.get(source)


def _fail(source, msg):
    _LAST_ERROR[source] = msg[:300]
    print("[livecosts] WARNING %s cost not read: %s" % (source, msg[:300]))
    return None


def _http_json(req, timeout=20):
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed https hosts
        return json.loads(r.read().decode("utf-8"))


# ── Railway ──────────────────────────────────────────────────────────────────

def railway_configured(env=None) -> bool:
    env = os.environ if env is None else env
    return bool((env.get("RAILWAY_COST_PROJECT_TOKEN") or env.get("RAILWAY_COST_API_TOKEN") or "").strip()
                and (env.get("RAILWAY_PROJECT_ID") or "").strip())


def railway_usd(start: datetime, end: datetime, env=None):
    """Railway usage cost of this project between two UTC instants, or None."""
    env = os.environ if env is None else env
    if not railway_configured(env):
        return None
    ptok = (env.get("RAILWAY_COST_PROJECT_TOKEN") or "").strip()
    atok = (env.get("RAILWAY_COST_API_TOKEN") or "").strip()
    project = env.get("RAILWAY_PROJECT_ID").strip()
    s = start.astimezone(timezone.utc).replace(second=0, microsecond=0)
    e = end.astimezone(timezone.utc).replace(second=0, microsecond=0)

    def fetch():
        body = json.dumps({"query": _USAGE_QUERY, "variables": {
            "projectId": project, "measurements": list(RAILWAY_PRICES),
            "startDate": s.isoformat().replace("+00:00", "Z"),
            "endDate": e.isoformat().replace("+00:00", "Z")}}).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "job-hunter-costs"}
        if ptok:
            headers["Project-Access-Token"] = ptok
        else:
            headers["Authorization"] = "Bearer " + atok
        try:
            data = _http_json(urllib.request.Request(RAILWAY_API, data=body, headers=headers))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return _fail("railway", "%s: %s" % (type(exc).__name__, exc))
        if data.get("errors"):
            return _fail("railway", "; ".join(str(x.get("message")) for x in data["errors"]))
        usd = 0.0
        for row in ((data.get("data") or {}).get("usage") or []):
            usd += float(row.get("value") or 0.0) * RAILWAY_PRICES.get(row.get("measurement"), 0.0)
        _LAST_ERROR.pop("railway", None)
        return round(usd, 4)

    return _cached(("railway", s.isoformat(), e.isoformat()), fetch)


# ── Meta ads ─────────────────────────────────────────────────────────────────

def meta_configured(env=None) -> bool:
    env = os.environ if env is None else env
    return bool((env.get("META_ADS_TOKEN") or "").strip() and (env.get("META_AD_ACCOUNT_ID") or "").strip())


def _boi_ils_per(cur):
    """Shekels per 1 unit of `cur` at the Bank of Israel's representative rate,
    with the date it was published, or None."""
    if cur == "ILS":
        return 1.0, ""

    def fetch():
        try:
            data = _http_json(urllib.request.Request(BOI_RATE_API % urllib.parse.quote(cur),
                                                     headers={"Accept": "application/json",
                                                              "User-Agent": "job-hunter-costs"}))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return _fail("fx", "Bank of Israel %s rate: %s: %s" % (cur, type(exc).__name__, exc))
        rate = data.get("currentExchangeRate") if isinstance(data, dict) else None
        try:
            rate = float(rate) / float(data.get("unit") or 1)
        except (TypeError, ValueError):
            return _fail("fx", "Bank of Israel %s rate: no rate in the answer" % cur)
        if rate <= 0:
            return _fail("fx", "Bank of Israel %s rate: %s" % (cur, rate))
        return rate, str(data.get("lastUpdate") or "")[:10]

    return _cached(("boi", cur), fetch)


def usd_per_unit(currency, env=None):
    """(USD per 1 unit of `currency`, how it was obtained) or (None, why)."""
    env = os.environ if env is None else env
    cur = (currency or "USD").upper()
    if cur == "USD":
        return 1.0, ""
    a, b = _boi_ils_per(cur), _boi_ils_per("USD")
    if a and b:
        return a[0] / b[0], "Bank of Israel rate %.4f ₪/$%s" % (b[0], " of " + b[1] if b[1] else "")
    raw = (env.get("JH_FX_%s_PER_USD" % cur) or "").strip()
    try:
        rate = float(raw)
    except ValueError:
        rate = 0.0
    if rate > 0:
        return 1.0 / rate, "fixed JH_FX_%s_PER_USD=%s (Bank of Israel not reachable)" % (cur, raw)
    return None, "no %s rate: Bank of Israel not reachable and JH_FX_%s_PER_USD not set" % (cur, cur)


def meta_spend_by_day(since_day: str, until_day: str, env=None):
    """{"days": {YYYY-MM-DD: usd}, "currency", "native_total"} or None.

    Meta reports in the ad account's own time zone and currency."""
    env = os.environ if env is None else env
    if not meta_configured(env):
        return None
    acct = "".join(ch for ch in env.get("META_AD_ACCOUNT_ID", "") if ch.isdigit())
    token = env.get("META_ADS_TOKEN").strip()

    def fetch():
        q = urllib.parse.urlencode({
            "fields": "spend,account_currency", "time_increment": 1, "level": "account",
            "time_range": json.dumps({"since": since_day, "until": until_day}), "limit": 500,
            "access_token": token})
        try:
            data = _http_json(urllib.request.Request("%s/act_%s/insights?%s" % (META_API, acct, q)))
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("error", {}).get("message", "")
            except (ValueError, OSError):
                detail = ""
            return _fail("meta", "HTTP %s %s" % (exc.code, detail))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return _fail("meta", "%s: %s" % (type(exc).__name__, exc))
        rows = data.get("data") or []
        cur = (rows[0].get("account_currency") if rows else "") or "USD"
        per, how = usd_per_unit(cur, env)
        if per is None:
            return _fail("meta", "spend is in %s; %s" % (cur, how))
        native, days = 0.0, {}
        for r in rows:
            amt = float(r.get("spend") or 0.0)
            native += amt
            days[r.get("date_start")] = round(amt * per, 4)
        _LAST_ERROR.pop("meta", None)
        return {"days": days, "currency": cur, "native_total": round(native, 2), "fx": how}

    return _cached(("meta", since_day, until_day), fetch)


def meta_usd(since_day: str, until_day: str, env=None):
    got = meta_spend_by_day(since_day, until_day, env)
    return None if got is None else round(sum(got["days"].values()), 2)


def day_bounds(day: str):
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return start, min(start + timedelta(days=1), datetime.now(timezone.utc))
