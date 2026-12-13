"""
tests/test_gemini_model.py - which model we ask for, and which one Google ran.

On 2026-12-01 Google began redirecting gemini-2.5-flash to gemini-3.5-flash-lite.
The app kept asking for 2.5, the ledger kept writing 2.5, and the bill changed
model (and grounding price) for twelve days before anyone looked. So:

  * the model is pinned in one place, overridable without a deploy;
  * the ledger records what Google says it ran (modelVersion), not what we asked;
  * a swap is an ERROR (Sentry), once per pair, not silence;
  * the 2.5-era "thinkingBudget: 0" becomes 3.x's "thinkingLevel: minimal".
"""
import json

import pytest

import costreport
import gemini
from tests.test_gemini_budget import OK_PAYLOAD, _Resp, g  # noqa: F401  (fixture)


def _capture(monkeypatch, payload):
    sent = []

    def fake(req, timeout=None):
        sent.append({"url": req.full_url, "body": json.loads(req.data.decode())})
        return _Resp(payload)
    monkeypatch.setattr(gemini.urllib.request, "urlopen", fake)
    return sent


BODY = {"contents": [{"parts": [{"text": "x"}]}],
        "generationConfig": {"temperature": 0.1, "thinkingConfig": {"thinkingBudget": 0}}}


def test_the_pinned_model_is_3_5_flash_lite(g, monkeypatch):
    monkeypatch.delenv("JH_GEMINI_MODEL", raising=False)
    sent = _capture(monkeypatch, dict(OK_PAYLOAD, modelVersion="gemini-3.5-flash-lite"))
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t")
    assert sent[0]["url"].endswith("/gemini-3.5-flash-lite:generateContent")


def test_the_env_overrides_the_model_without_a_deploy(g, monkeypatch):
    monkeypatch.setenv("JH_GEMINI_MODEL", "gemini-3.5-flash")
    sent = _capture(monkeypatch, OK_PAYLOAD)
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t")
    assert sent[0]["url"].endswith("/gemini-3.5-flash:generateContent")


def test_no_thinking_is_sent_as_minimal_level_to_a_3x_model(g, monkeypatch):
    monkeypatch.delenv("JH_GEMINI_MODEL", raising=False)
    sent = _capture(monkeypatch, OK_PAYLOAD)
    # bytes bodies too: three call sites still pass pre-encoded JSON
    gemini.generate(json.dumps(BODY).encode(), purpose="t")
    tc = sent[0]["body"]["generationConfig"]["thinkingConfig"]
    assert tc == {"thinkingLevel": "minimal"}
    assert sent[0]["body"]["generationConfig"]["temperature"] == 0.1


def test_a_2_5_model_keeps_its_thinking_budget(g, monkeypatch):
    sent = _capture(monkeypatch, OK_PAYLOAD)
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t", model="gemini-2.5-flash")
    assert sent[0]["body"]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}


def test_the_ledger_records_the_model_google_ran(g, monkeypatch, caplog):
    _capture(monkeypatch, dict(OK_PAYLOAD, modelVersion="gemini-3.5-flash-lite"))
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t", model="gemini-2.5-flash")
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t", model="gemini-2.5-flash")
    assert [r[3] for r in g.rows] == ["gemini-3.5-flash-lite"] * 2
    swaps = [r for r in caplog.records if "asked for gemini-2.5-flash but Google ran" in r.getMessage()]
    assert len(swaps) == 1 and swaps[0].levelname == "ERROR"   # ERROR reaches Sentry
    assert g.usage()["served"] == {"gemini-2.5-flash -> gemini-3.5-flash-lite": 2}


def test_a_dated_version_of_the_same_model_is_not_a_swap(g, monkeypatch, caplog):
    monkeypatch.delenv("JH_GEMINI_MODEL", raising=False)
    _capture(monkeypatch, dict(OK_PAYLOAD, modelVersion="gemini-3.5-flash-lite-001"))
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t")
    assert not [r for r in caplog.records if "Google ran" in r.getMessage()]
    assert g.rows[0][3] == "gemini-3.5-flash-lite-001"


def test_no_model_version_falls_back_to_the_model_asked_for(g, monkeypatch):
    monkeypatch.delenv("JH_GEMINI_MODEL", raising=False)
    _capture(monkeypatch, OK_PAYLOAD)
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t")
    assert g.rows[0][3] == "gemini-3.5-flash-lite"


def test_3_5_flash_lite_is_priced_from_the_bill():
    (pin, pout), known = costreport._price("gemini-3.5-flash-lite-001")
    assert known and (pin, pout) == (0.30, 2.50)


def test_the_google_searches_gemini_ran_are_counted_in_the_ledger(g, monkeypatch):
    payload = dict(OK_PAYLOAD)
    payload["candidates"] = [{"content": {"parts": [{"text": "[]"}]},
                              "groundingMetadata": {"webSearchQueries": ["pm jobs tel aviv", "pm greenhouse"]}}]
    _capture(monkeypatch, payload)
    gemini.generate(json.loads(json.dumps(BODY)), purpose="web_search")
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t", model="gemini-2.5-flash")
    assert g.rows[0][10] == 2 and g.rows[1][10] == 2
    assert gemini.search_queries_in(OK_PAYLOAD) == 0


def test_health_says_how_many_grounded_calls_really_searched(g, monkeypatch):
    searched = dict(OK_PAYLOAD)
    searched["candidates"] = [{"content": {"parts": [{"text": "[]"}]},
                               "groundingMetadata": {"webSearchQueries": ["a", "b"]}}]
    body = dict(json.loads(json.dumps(BODY)), tools=[{"google_search": {}}])
    _capture(monkeypatch, searched)
    gemini.generate(json.loads(json.dumps(body)), purpose="web_search")
    _capture(monkeypatch, OK_PAYLOAD)                     # answered from memory
    gemini.generate(json.loads(json.dumps(body)), purpose="web_search")
    gemini.generate(json.loads(json.dumps(BODY)), purpose="t")   # no search offered
    assert g.usage()["grounding"] == {"calls": 2, "searched": 1, "queries": 2}
