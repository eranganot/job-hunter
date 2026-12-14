"""Railway and Meta ads read live (owner, 2026-12-13: "real and live, not only
the monthly cost"). Network replaced by stand-ins shaped like each API's answer."""
import json
from datetime import datetime, timezone

import pytest

import costreport
import livecosts

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


class _Resp:
    def __init__(self, payload):
        self._b = json.dumps(payload).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    livecosts.clear_cache()
    for k in ("RAILWAY_COST_PROJECT_TOKEN", "RAILWAY_COST_API_TOKEN", "RAILWAY_PROJECT_ID", "META_ADS_TOKEN",
              "META_AD_ACCOUNT_ID", "JH_FX_ILS_PER_USD", "JH_HOSTING_USD_MONTH", "RESEND_API_KEY",
              "JH_POSTHOG_KEY", "JH_SENTRY_DSN", "RESIDENTIAL_PROXY_URL"):
        monkeypatch.delenv(k, raising=False)
    for key, _l, _r in costreport.SERVICES:
        monkeypatch.delenv("JH_COST_%s_USD_MONTH" % key.upper(), raising=False)
    yield
    livecosts.clear_cache()


def _route(monkeypatch, railway=None, meta=None, seen=None, boi=None):
    def fake(req, timeout=None):
        url = req.full_url
        if seen is not None:
            seen.append(req)
        if "backboard.railway.com" in url:
            return _Resp(railway)
        if "graph.facebook.com" in url:
            return _Resp(meta)
        if "boi.org.il" in url:
            if boi is None:
                raise livecosts.urllib.error.URLError("unreachable")
            cur = url.rsplit("key=", 1)[1]
            return _Resp({"key": cur, "currentExchangeRate": boi[cur], "lastUpdate": "2026-12-11T12:00:00Z"})
        raise AssertionError(url)
    monkeypatch.setattr(livecosts.urllib.request, "urlopen", fake)


RAILWAY_ANSWER = {"data": {"usage": [
    {"measurement": "CPU_USAGE", "value": 21600.0},        # half a vCPU-month  -> $10
    {"measurement": "MEMORY_USAGE_GB", "value": 43200.0},  # 1 GB-month         -> $10
    {"measurement": "NETWORK_TX_GB", "value": 20.0},       # 20 GB              -> $1
    {"measurement": "DISK_USAGE_GB", "value": 43200.0},    # 1 GB-month         -> $0.15
]}}


def test_railway_cost_is_the_project_usage_at_railways_prices(monkeypatch):
    monkeypatch.setenv("RAILWAY_COST_PROJECT_TOKEN", "pt")
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "proj-1")
    seen = []
    _route(monkeypatch, railway=RAILWAY_ANSWER, seen=seen)
    assert livecosts.railway_usd(datetime(2026, 12, 1, tzinfo=timezone.utc), NOW) == 21.15
    req = seen[0]
    assert req.get_header("Project-access-token") == "pt" and not req.get_header("Authorization")
    body = json.loads(req.data)
    assert body["variables"]["projectId"] == "proj-1"
    assert body["variables"]["startDate"] == "2026-12-01T00:00:00Z"
    # cached: a second read inside the hour makes no call
    livecosts.railway_usd(datetime(2026, 12, 1, tzinfo=timezone.utc), NOW)
    assert len(seen) == 1


def test_a_railway_refusal_is_said_and_the_typed_figure_is_used(monkeypatch):
    monkeypatch.setenv("RAILWAY_COST_PROJECT_TOKEN", "pt")
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "proj-1")
    monkeypatch.setenv("JH_COST_RAILWAY_USD_MONTH", "18")
    _route(monkeypatch, railway={"errors": [{"message": "Not Authorized"}]})
    svc = {x["key"]: x for x in costreport.services(30, since_day="2026-11-14", until=NOW)}
    r = svc["railway"]
    assert r["live"] is False and r["usd"] == 18.0 and "Not Authorized" in r["note"]


def test_meta_spend_is_read_per_day_and_converted_at_the_bank_of_israel_rate(monkeypatch):
    monkeypatch.setenv("META_ADS_TOKEN", "mt")
    monkeypatch.setenv("META_AD_ACCOUNT_ID", "act_123")
    monkeypatch.setenv("JH_FX_ILS_PER_USD", "9.9")        # the live rate wins over a typed one
    seen = []
    _route(monkeypatch, meta={"data": [
        {"date_start": "2026-12-12", "date_stop": "2026-12-12", "spend": "66.00", "account_currency": "ILS"},
        {"date_start": "2026-12-13", "date_stop": "2026-12-13", "spend": "33.00", "account_currency": "ILS"},
    ]}, seen=seen, boi={"USD": 3.3})
    got = livecosts.meta_spend_by_day("2026-12-12", "2026-12-13")
    assert got["days"] == {"2026-12-12": 20.0, "2026-12-13": 10.0} and got["currency"] == "ILS"
    assert "Bank of Israel rate 3.3000" in got["fx"] and "2026-12-11" in got["fx"]
    assert "/act_123/insights?" in seen[0].full_url and "access_token=mt" in seen[0].full_url
    assert any("boi.org.il/PublicApi/GetExchangeRate?key=USD" in r.full_url for r in seen)


def test_another_currency_goes_through_shekels(monkeypatch):
    _route(monkeypatch, boi={"USD": 3.3, "EUR": 3.63})
    per, how = livecosts.usd_per_unit("EUR")
    assert round(per, 4) == 1.1 and "Bank of Israel" in how


def test_bank_of_israel_unreachable_uses_a_typed_rate_and_says_so(monkeypatch):
    monkeypatch.setenv("JH_FX_ILS_PER_USD", "3.3")
    _route(monkeypatch, boi=None)
    per, how = livecosts.usd_per_unit("ILS")
    assert round(per * 33, 2) == 10.0 and "not reachable" in how


def test_meta_in_shekels_with_no_rate_at_all_is_not_guessed(monkeypatch):
    monkeypatch.setenv("META_ADS_TOKEN", "mt")
    monkeypatch.setenv("META_AD_ACCOUNT_ID", "123")
    _route(monkeypatch, meta={"data": [{"date_start": "2026-12-13", "spend": "33", "account_currency": "ILS"}]},
           boi=None)
    assert livecosts.meta_spend_by_day("2026-12-13", "2026-12-13") is None
    assert "JH_FX_ILS_PER_USD" in livecosts.last_error("meta")


def test_the_report_uses_live_railway_and_meta(monkeypatch):
    monkeypatch.setenv("RAILWAY_COST_PROJECT_TOKEN", "pt")
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "proj-1")
    monkeypatch.setenv("META_ADS_TOKEN", "mt")
    monkeypatch.setenv("META_AD_ACCOUNT_ID", "123")
    monkeypatch.setenv("JH_COST_DOMAIN_USD_MONTH", "0.83")
    _route(monkeypatch, railway=RAILWAY_ANSWER, meta={"data": [
        {"date_start": "2026-12-13", "spend": "20.00", "account_currency": "USD"}]})
    svc = {x["key"]: x for x in costreport.services(30, since_day="2026-11-14", until=NOW)}
    assert svc["railway"]["live"] and svc["railway"]["usd"] == 21.15
    assert svc["ads"]["live"] and svc["ads"]["usd"] == 20.0
    assert svc["domain"]["live"] is False and svc["domain"]["usd"] == 0.83


def test_not_configured_means_no_call_and_the_monthly_figure(monkeypatch):
    monkeypatch.setenv("JH_COST_ADS_USD_MONTH", "600")
    _route(monkeypatch)   # any call would raise
    svc = {x["key"]: x for x in costreport.services(1, since_day="2026-12-13", until=NOW)}
    assert svc["ads"]["live"] is False and svc["ads"]["usd"] == 20.0
