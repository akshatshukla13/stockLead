import asyncio
import itertools
import json
import os
import time

import httpx
import pytest

from helpers import PATTERNS, filing, ist, setup_names, story
from stocklead.alerts import Alerts
from stocklead.db import Database
from stocklead.history import asked_at
from stocklead.phone import LONGEST, Phone, _fit, _percent, _short, understand
from stocklead.telegram_setup import RUNNING, setup_running

NOW, TOKEN, ME = ist(24, 21), "1234567890:SECRETSECRET", 42


class Telegram:
    """A stand-in for Telegram. `inbox` holds one list of (text, chat id) for each time it is asked; then it stops the test."""

    def __init__(self, *inbox):
        self.inbox, self.sent, self.asked, self.ids = list(inbox), [], [], itertools.count(101)

    async def __call__(self, request):
        method, values = request.url.path.rsplit("/", 1)[-1], json.loads(request.content)
        if method == "getUpdates":
            self.asked.append(values["offset"])
            if not self.inbox:
                raise asyncio.CancelledError
            batch = self.inbox.pop(0)
            if isinstance(batch, int):
                return httpx.Response(batch, json={"ok": False})
            result = [{"update_id": next(self.ids), "message": {"text": text, "chat": {"id": chat, "type": "private"}}} for text, chat in batch]
            return httpx.Response(200, json={"ok": True, "result": result})
        if method == "sendMessage":
            self.sent.append(values)
        return httpx.Response(200, json={"ok": True, "result": True})

    @property
    def texts(self):
        return [m["text"] for m in self.sent]


@pytest.fixture
def phone(config, tmp_path):
    db = Database(tmp_path / "stocklead.db")
    setup_names(db)
    db.log_poll("nse", ist(24, 20, 59), True, 200, 5, 5, 1)
    db.save_holidays([("2026-12-25", "Christmas")])
    db.save_index_days([("Nifty 500", "2026-12-23", 100), ("Nifty 500", "2026-12-24", 98)])
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), text="Subject: Cyber Incident Dear Sir, we wish to inform you that the Bank detected unauthorised transactions.")
    story(db, config, "Adani group shares fall after SEBI order", ist(24, 18))
    story(db, config, "<b>Infosys</b> & partner win AI contract", ist(24, 19), source="mint")
    made = Phone(tmp_path, config, PATTERNS, None, None, now=lambda: NOW)
    made.db = db
    yield made
    made.close()
    db.close()


def talk(phone, telegram):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(telegram)) as client:
            phone.alerts = Alerts(client, lambda: {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": str(ME)})
            try:
                await phone.listen_forever()
            except asyncio.CancelledError:
                await asyncio.gather(*phone.checks)

    asyncio.run(run())
    return telegram.texts


@pytest.mark.parametrize("text, meaning", [
    ("/list", ("list", "")), ("List!", ("list", "")), ("/news@StockLeadBot TCS", ("news", "TCS")), ("news about Adani", ("news", "Adani")),
    ("tata motors", ("news", "tata motors")), ("/start", ("help", "")), ("/sell everything", ("help", "")), ("refresh", ("update", ""))])
def test_commands_and_plain_words(text, meaning):
    assert understand(text) == meaning


def test_only_my_own_chat_gets_an_answer(phone):
    telegram = Telegram([("/status", 7), ("/help", ME), ("/help", ME)], [("CSBBANK", ME)])
    first, second = talk(phone, telegram)
    assert "What you can ask" in first and "Cyber Incident" in second and "Don't buy now, buy later" in second.replace("&#x27;", "'")
    assert {m["chat_id"] for m in telegram.sent} == {str(ME)}
    assert telegram.asked == [0, 104, 105]  # each message is read once


def test_every_answer_works(phone):
    phone.pages.add_share({"symbol": "CSBBANK"})
    answers = {name: getattr(phone, f"say_{name}")() for name in ("list", "news", "shares", "paper", "market", "status", "help")}
    assert "Mon 28 Dec, 9:15 am" in answers["list"] and "CSB Bank</" not in answers["list"] and "CSB Bank: <a href=" in answers["list"] and "cyberattack, confirmed" in answers["list"]
    assert "Bad news" in answers["shares"] and "−2.0%" in answers["market"] and "No finished trades yet" in answers["paper"]
    assert "The recorder is running" in answers["status"] and "All sources are working" in answers["status"]


def test_a_source_that_refused_is_not_called_working(phone):
    phone.db.log_poll("google_raids", ist(24, 20, 58), False, 429, 0, 0, 1, "HTTP 429")
    assert "No answer at the last try: google raids" in phone.say_status() and "All sources" not in phone.say_status()


def test_news_by_symbol_group_event_and_name(phone):
    assert "CSB Bank (CSBBANK)" in phone.say_news("csbbank") and "Adani group shares fall" in phone.say_news("adani") and "Cyber Incident" in phone.say_news("cyberattacks")
    assert "contract" in phone.say_news("infosys") and "contract" in phone.say_news("AI contract") and "No news about fosys" in phone.say_news("fosys")


def test_headlines_cannot_change_the_message(phone):
    assert "&lt;b&gt;Infosys&lt;/b&gt; &amp; partner" in phone.say_news("INFY")
    assert "&lt;i&gt;" in phone.say_news("<i>x")


def test_update_checks_every_source_and_says_what_came(phone, monkeypatch):
    steps = iter([{"done": False}, {"done": True, "sources": 19, "waiting": [], "failed": ["google_raids"], "changes": {"new_list": False, "buy": ["KEC International Limited"], "later": [], "no_longer_buy": [], "filings": 1, "news": 2}}])
    monkeypatch.setattr("stocklead.phone.asyncio.sleep", lambda seconds, real=asyncio.sleep: real(0))
    read = phone._page
    phone._page = lambda name, method="GET", **query: next(steps) if (name, method) == ("update", "GET") else read(name, method, **query)
    texts = talk(phone, Telegram([("/update", ME)], [("update", ME), ("/help", ME)]))
    started, done, again = texts[0], *(next(t for t in texts if words in t) for words in ("Updated at", "Try again"))
    assert len(texts) == 4
    assert asked_at(phone.home) == NOW and len(phone.pages.history.list()) == 1
    assert "Checking every source" in started and "1 filing and 2 news stories" in done and "New potential buys: KEC International." in done and "1 of 19 sources: google raids" in done
    assert "Try again in 60 seconds" in again


def test_one_broken_answer_does_not_stop_the_next(phone, caplog):
    phone.say_market = lambda about: 1 / 0
    broken, fine = talk(phone, Telegram([("/market", ME), ("/help", ME)]))
    assert "went wrong" in broken and "What you can ask" in fine and TOKEN not in caplog.text


def test_when_telegram_refuses_it_waits_and_logs_once(phone, monkeypatch, caplog):
    waited = []

    async def sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr("stocklead.phone.asyncio.sleep", sleep)
    assert len(talk(phone, Telegram(409, 401, [("/help", ME)]))) == 1
    assert waited == [30, 30] and caplog.text.count("cannot read Telegram messages") == 1 and TOKEN not in caplog.text


def test_it_does_not_read_messages_while_the_setup_waits_for_the_code(phone, monkeypatch):
    (phone.home / RUNNING).touch()
    waited = []

    async def sleep(seconds):
        waited.append(seconds)
        (phone.home / RUNNING).unlink()

    monkeypatch.setattr("stocklead.phone.asyncio.sleep", sleep)
    telegram = Telegram()
    talk(phone, telegram)
    assert waited == [5] and telegram.asked == [0]


def test_a_setup_window_that_was_closed_is_forgotten(tmp_path):
    (tmp_path / RUNNING).touch()
    assert setup_running(tmp_path)
    os.utime(tmp_path / RUNNING, (time.time() - 400,) * 2)
    assert not setup_running(tmp_path)


def test_long_answers_are_cut_between_lines():
    text = _fit([f'<a href="https://x.test/{n}">{"word " * 20}</a>' for n in range(100)])
    assert text.count("<a ") == text.count("</a>") and text.endswith("The rest is on the dashboard.") and len(text) < LONGEST * 1.5


def test_wording():
    assert [_short(n) for n in ("RHI MAGNESITA INDIA LIMITED", "NTPC Limited", "Bank of India")] == ["Rhi Magnesita India", "NTPC", "Bank of India"]
    assert [_percent(n) for n in (-0.0001, 0.012, -0.02)] == ["0.0%", "+1.2%", "−2.0%"]
