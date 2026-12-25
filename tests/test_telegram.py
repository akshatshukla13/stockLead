import asyncio
import json

import httpx
import pytest
from dotenv import dotenv_values

from helpers import ist
from stocklead.alerts import Alerts, at_night
from stocklead.telegram_setup import RUNNING, SetupError, connect

TOKEN = "1234567890:AAEabcdefghijklmnopqrstuvwxyz_-12345"
ME = {"id": 42, "type": "private"}


class Telegram:
    """A stand-in for Telegram. `inbox` holds what people send to the bot, one list per time it is asked."""

    def __init__(self, inbox=(), known=True):
        self.inbox, self.known, self.sent, self.addresses = list(inbox), known, [], []

    def __call__(self, request):
        self.addresses.append(str(request.url))
        method, values = request.url.path.rsplit("/", 1)[-1], json.loads(request.content)
        if not self.known:
            return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        if method == "getUpdates":
            batch = self.inbox.pop(0) if self.inbox else []
            return httpx.Response(200, json={"ok": True, "result": [{"update_id": i, "message": {"text": text, "chat": chat}} for i, (text, chat) in enumerate(batch)]})
        if method == "sendMessage":
            self.sent.append(values)
        return httpx.Response(200, json={"ok": True, "result": {"username": "my_lead_bot"}})


def run(telegram, env, typed=TOKEN, said=None):
    connect(httpx.Client(transport=httpx.MockTransport(telegram)), env, ask=lambda question: typed, say=(said if said is not None else []).append, code="482100")


def test_setup_saves_the_chat_that_sent_the_code(tmp_path):
    env, said = tmp_path / ".env", []
    env.write_text("OTHER=kept\n", encoding="utf-8")
    stranger, group = {"id": 7, "type": "private"}, {"id": -9, "type": "group"}
    telegram = Telegram([[("/start", ME), ("hello", stranger)], [("482100", group), ("482100", ME)]])
    run(telegram, env, typed=f"  {TOKEN} \n", said=said)
    assert dotenv_values(env) == {"OTHER": "kept", "TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "42"}
    assert telegram.sent[0]["chat_id"] == 42 and "https://t.me/my_lead_bot" in " ".join(said) and TOKEN not in " ".join(said)


@pytest.mark.parametrize("typed, known, words", [("hello", True, "does not look like a token"), (TOKEN, False, "does not know this token")])
def test_a_wrong_token_saves_nothing(tmp_path, typed, known, words):
    with pytest.raises(SetupError, match=words):
        run(Telegram(known=known), tmp_path / ".env", typed=typed)
    assert not (tmp_path / ".env").exists()


def test_without_the_code_nothing_is_saved(tmp_path, monkeypatch):
    monkeypatch.setattr("stocklead.telegram_setup.WAIT_SECONDS", 0.05)
    with pytest.raises(SetupError, match="did not arrive"):
        run(Telegram([[("123456", ME)]]), tmp_path / ".env")
    assert not (tmp_path / ".env").exists()


def test_setup_tells_the_recorder_to_wait_and_survives_its_last_look(tmp_path, monkeypatch):
    monkeypatch.setattr("stocklead.telegram_setup.time.sleep", lambda seconds: None)
    telegram, seen = Telegram([[("482100", ME)]]), []

    def busy_once(request):
        if request.url.path.endswith("getUpdates"):
            seen.append((tmp_path / RUNNING).exists())
            if len(seen) == 1:
                return httpx.Response(409, json={"ok": False, "description": "Conflict"})
        return telegram(request)

    run(busy_once, tmp_path / ".env")
    assert seen == [True, True, True] and not (tmp_path / RUNNING).exists() and dotenv_values(tmp_path / ".env")["TELEGRAM_CHAT_ID"] == "42"


def test_errors_never_show_the_token(tmp_path):
    def broken(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(SetupError) as error:
        run(broken, tmp_path / ".env")
    assert TOKEN not in str(error.value) and error.value.__cause__ is None


def test_alerts_start_as_soon_as_the_setup_is_done(tmp_path):
    telegram, secrets = Telegram(), {}
    alerts = Alerts(httpx.AsyncClient(transport=httpx.MockTransport(telegram)), lambda: secrets)

    async def both():
        before = await alerts.send("one")
        secrets.update(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
        return before, await alerts.send("Potential buy now: KEC\nhttps://example.test")

    assert asyncio.run(both()) == (False, True)
    assert telegram.sent[0]["text"] == "Potential buy now: KEC\nhttps://example.test" and telegram.sent[0]["chat_id"] == "42"


def test_messages_are_silent_at_night():
    assert [at_night(ist(24, hour)) for hour in (6, 7, 21, 22)] == [True, False, False, True]
