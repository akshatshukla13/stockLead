from datetime import date

import pytest

from helpers import PATTERNS, filing, ist, setup_names, story
from stocklead.actions import decide, look_again, timing
from stocklead.dashboard import Dashboard
from stocklead.db import Database
from stocklead.market import Calendar
from stocklead.review import Reviewer

CALENDAR = Calendar({date(2026, 12, 25)})
FLOOR = 100e7


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "stocklead.db")  # the name the dashboard opens
    yield database
    database.close()


@pytest.mark.parametrize("section, event, standing, moved, amount, large, paperwork, action", [
    ("good", "order_win", "confirmed", None, 500e7, False, False, "buy"),
    ("good", "buyback", "confirmed", None, None, True, False, "buy"),
    ("good", "order_win", "rumour", None, 500e7, True, False, "wait"),
    ("good", "order_win", "confirmed", None, None, True, False, "wait"),  # value unknown
    ("good", "order_win", "confirmed", "rose", 500e7, True, False, "skip"),
    ("good", "order_win", "confirmed", None, 99e7, True, False, "skip"),
    ("good", "buyback", "confirmed", None, None, False, False, "skip"),
    ("good", "buyback", "confirmed", None, None, True, True, "skip"),
    ("good", "upgrade", None, None, None, True, False, "skip"),
    ("good", None, "unmatched", None, None, True, False, "wait"),
])
def test_only_confirmed_sizeable_fresh_good_news_is_a_potential_buy(section, event, standing, moved, amount, large, paperwork, action):
    assert decide(section, event, standing, moved, amount, large, FLOOR, paperwork)[0] == action


def test_bad_news_is_never_a_buy_however_it_looks():
    for section in ("warnings", "bad"):
        assert decide(section, "raid", "confirmed", "fell", 900e7, True, FLOOR)[0] == "later"
    assert decide("other", None, "confirmed", None, None, True, FLOOR) is None


@pytest.mark.parametrize("news, now, expected", [
    (ist(24, 18), ist(24, 21), "open"), (ist(24, 18), ist(28, 9, 14), "open"), (ist(24, 18), ist(28, 9, 15), "now"), (ist(24, 18), ist(28, 10, 16), "passed"),
    (ist(24, 11), ist(24, 11, 30), "now"), (ist(24, 11), ist(24, 12, 1), "passed"), (ist(24, 15, 10), ist(24, 15, 40), "passed"), (ist(24, 8), ist(24, 9), "open"),
])
def test_when_to_act(news, now, expected):
    assert timing(news, now, CALENDAR, 60)[0] == expected


def test_look_again_counts_trading_days():
    assert look_again(ist(24, 18), CALENDAR, 1) == date(2026, 12, 29)  # first open is Monday 28 December
    assert look_again(ist(24, 18), CALENDAR, 20) == date(2027, 1, 25)


def test_paperwork_for_old_news_is_not_a_potential_buy(db, config):
    setup_names(db)
    db.save_holidays([("2026-12-25", "Christmas")])
    filing(db, config, "INFY", "Buyback", ist(24, 17), text="Subject: Certified Copies of Board Resolutions of Buy Back of Equity Shares Dear Sir, enclosed.")
    filing(db, config, "NTPC", "Buyback", ist(24, 17), text="Subject: Board approves buyback of equity shares Dear Sir, details.")
    sections = Reviewer(db, config, PATTERNS).overnight(ist(24, 15, 30), ist(28, 9, 15), ist(24, 21), set())["sections"]
    assert {e["symbol"]: (e["action"]["do"], e["action"]["when"]) for e in sections["good"]} == {"INFY": ("skip", "open"), "NTPC": ("buy", "open")}


def test_bad_news_beats_a_big_order_from_the_same_company(db, config):
    setup_names(db)
    story(db, config, "AGI Infra shares crash after ED raid", ist(24, 16))
    filing(db, config, "AGIIL", "Bagging/Receiving of orders/contracts", ist(24, 17), text="Subject: Receipt of work order worth Rs. 500 crore Dear Sir, details.")
    sections = Reviewer(db, config, PATTERNS).overnight(ist(24, 15, 30), ist(28, 9, 15), ist(24, 21), set())["sections"]
    assert not sections["good"] and sections["warnings"][0]["action"]["do"] == "later" and sections["warnings"][0]["action"]["again"].startswith("2027-01")


ORDER = "Subject: Receipt of work order worth Rs. 500 crore Dear Sir, details."


def feed_and_list(db, config, tmp_path, now):
    db.save_holidays([("2026-12-25", "Christmas")])
    db.log_poll("nse", now, True, 200, 0, 0, 1)
    page = Dashboard(tmp_path, config, PATTERNS, clock=lambda: now)
    try:
        rows = [i["action"] for i in page.feed({"company": "KEC", "days": "3"})["items"] if i["mark"] == "good"]
        entries = [e["action"] for part in page.overnight({})["sections"].values() for e in part if e["symbol"] == "KEC"]
        return {(a["do"], a["when"]) for a in rows}, {a["do"] for a in entries}, {a["why"] for a in entries}
    finally:
        page.close()


@pytest.mark.parametrize("other, at, reason", [
    ("KEC International shares jump 9% on securing Rs 500 crore order", ist(24, 19), "price already rose"),
    ("KEC International shares crash after ED raid", ist(23, 12), "Recent bad news: raid"),
])
def test_the_feed_and_the_list_agree_that_it_is_no_longer_a_buy(db, config, tmp_path, other, at, reason):
    setup_names(db)
    filing(db, config, "KEC", "Bagging/Receiving of orders/contracts", ist(24, 18), text=ORDER)
    before = feed_and_list(db, config, tmp_path, ist(24, 21))
    assert before[:2] == ({("buy", "open")}, {"buy"})
    story(db, config, other, at)
    rows, entries, why = feed_and_list(db, config, tmp_path, ist(24, 21))
    assert ({do for do, _ in rows}, entries) == ({"skip"}, {"skip"}) and reason in why.pop()


def test_news_from_market_hours_is_too_late_for_the_next_open(db, config, tmp_path):
    setup_names(db)
    filing(db, config, "KEC", "Bagging/Receiving of orders/contracts", ist(24, 11), text=ORDER)
    story(db, config, "KEC International bags order worth Rs 500 crore", ist(24, 18))
    rows, entries, why = feed_and_list(db, config, tmp_path, ist(24, 21))
    assert entries == {"skip"} and "during market hours" in why.pop() and ("buy", "open") not in rows and len(rows) == 2
