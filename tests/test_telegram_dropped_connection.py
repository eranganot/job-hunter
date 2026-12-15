"""
A dropped connection to Telegram (Sentry, 2026-12-15 15:20: "[telegram] ERROR webhook
update not handled: <urlopen error [Errno 104] Connection reset by peer>").

The connection to api.telegram.org was reset while Noa replied to a /start: the account
was connected (the reply comes after the save), but the confirmation never reached the
user and the log said only "not handled". Now: a dropped connection is retried once,
a refusal never is, notifications get the same retry, and a reply that still fails is
logged with what was already done.
"""
import io
import json
import urllib.error

import pytest

import telegrambot
from tests.test_telegram_bot import bot, _hook, _msg, _profile, _set, _connect_code  # noqa: F401
from tests.test_routes import stack, users  # noqa: F401


def _reset():
    return urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer"))


class _Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


@pytest.fixture
def net(monkeypatch):
    """urlopen that fails as scripted, then answers ok."""
    monkeypatch.setattr(telegrambot, "RETRY_PAUSE_SECONDS", 0)
    calls, script = [], []

    def fake(req, timeout=None):
        calls.append(req.full_url)
        if script:
            raise script.pop(0)
        return _Resp(json.dumps({"ok": True, "result": {"message_id": 1}}).encode())
    monkeypatch.setattr(telegrambot.urllib.request, "urlopen", fake)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:t")
    return calls, script


def test_a_dropped_connection_is_tried_once_more(net):
    calls, script = net
    script.append(_reset())
    telegrambot.send_message(555, "hello")
    assert len(calls) == 2


def test_twice_dropped_still_fails(net):
    calls, script = net
    script.extend([_reset(), _reset()])
    with pytest.raises(urllib.error.URLError):
        telegrambot.send_message(555, "hello")
    assert len(calls) == 2


def test_a_refusal_is_never_retried(net):
    calls, script = net
    script.append(urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b'{"ok":false}')))
    with pytest.raises(RuntimeError, match="HTTP 403"):
        telegrambot.send_message(555, "hello")
    assert len(calls) == 1


def test_notifications_get_the_same_retry(net):
    import app as app_module
    calls, script = net
    script.append(_reset())
    app_module.send_telegram("123:own", "555", "Your picks are ready")
    assert len(calls) == 2


def test_the_account_is_connected_even_when_the_reply_cannot_be_sent(stack, users, bot, monkeypatch):
    """The production case: the reply to /start <code> fails twice."""
    _set(stack["db"], "alice@example.test", telegram_chat_id="", telegram_token="", notification_channel="email")
    code = _connect_code(users["a"])
    def down(chat_id, text):
        raise _reset()
    monkeypatch.setattr(telegrambot, "send_message", down)
    status, _ = _hook(stack["port"], _msg(555, "/start " + code))
    assert status == 200
    assert _profile(stack["db"], "alice@example.test")[0] == "555"
    assert json.loads(users["a"].get("/api/telegram/status")[2])["connected"] is True


def test_the_result_names_what_was_done_before_the_reply_failed():
    def down(chat_id, text):
        raise _reset()
    class C:
        def execute(self, *a):
            class R:
                def fetchall(self): return []
                def fetchone(self): return None
            return R()
    out = telegrambot.handle_update(C(), _msg(9, "/stop"), lambda *a, **k: None, send=down)
    assert out.startswith("stopped 0 account(s) (reply not sent:")
