import asyncio
from datetime import date, timedelta
from urllib.parse import unquote

import httpx
import pytest

from helpers import PATTERNS, filing, ist, setup_names, story
from stocklead.dashboard import Dashboard
from stocklead.db import Database
from stocklead.market import MARKET, Calendar
from stocklead.models import clock, to_text
from stocklead.paper import Paper, luck, outcomes, tally, verdict
from stocklead.review import Reviewer

ORDER = "Subject: Receipt of work order worth Rs. 500 crore Dear Sir, details."
WON = "Bagging/Receiving of orders/contracts"
MONDAY = ist(28, 0)
EVENING = ist(28, 18)


class Prices:
    """A stand-in for Upstox. `share` and `index` give a price for each minute after the open."""

    def __init__(self, share=lambda m: 100.0, index=lambda m: 1000.0, volume=1_000_000, silent=range(0), days=None, minutes=375):
        self.share, self.index, self.volume, self.silent, self.days, self.asked = share, index, volume, silent, days or {}, []
        self.minutes = minutes

    def __call__(self, request):
        path = unquote(request.url.path)
        self.asked.append(path)
        price = self.index if "NSE_INDEX" in path else self.share
        if "minutes" in path:
            opens = MONDAY + timedelta(hours=9, minutes=15)
            rows = [[(opens + timedelta(minutes=m)).isoformat(), price(m), price(m), price(m), price(m), 0 if m in self.silent or "NSE_INDEX" in path else 50, 0] for m in range(self.minutes)]
        else:
            last, first = (date.fromisoformat(d) for d in path.split("/")[-2:])
            rows = [[f"{d}T00:00:00+05:30", 0, 0, 0, self.days.get(str(d), 100.0), self.volume, 0] for i in range((last - first).days + 1) if (d := last - timedelta(days=i)).weekday() < 5 and str(d) != "2026-12-25"]
        return httpx.Response(200, json={"data": {"candles": rows[::-1]}})


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "stocklead.db")
    yield database
    database.close()


@pytest.fixture
def paper(config, db):
    setup_names(db)
    db.save_holidays([("2026-12-25", "Christmas")])
    db.log_poll("nse", ist(24, 20), True, 200, 5, 5, 1)
    return Paper(db, config, Reviewer(db, config, PATTERNS))


def save_list(paper, made_at=ist(28, 8, 30)):
    start, end = Calendar({date(2026, 12, 25)}).overnight(made_at)
    paper.db.save_overnight(date(2026, 12, 28), made_at, paper.reviewer.overnight(start, end, made_at, set()))


def refresh(paper, prices, now=EVENING):
    asyncio.run(paper.refresh(httpx.AsyncClient(transport=httpx.MockTransport(prices)), now))
    return paper.db.paper_trades()


# --- choosing the trades ---------------------------------------------------------------
def test_the_saved_list_decides_and_later_news_cannot_join(paper, config, db):
    filing(db, config, "KEC", WON, ist(24, 18), text=ORDER)
    filing(db, config, "CSBBANK", "Updates", ist(24, 17), text="Subject: Cyber Incident Dear Sir, the Bank detected unauthorised transactions.")
    save_list(paper)
    filing(db, config, "BONDADA", WON, ist(28, 8, 45), text=ORDER)  # after the list was saved
    assert paper.plan_lists() == 2 and paper.plan_lists() == 0
    assert Paper(db, config, paper.reviewer).plan_lists() == 0  # a restart adds nothing twice
    later, bought = db.paper_trades()
    assert (bought["kind"], bought["symbol"], bought["buy_from"], bought["amount"]) == ("open", "KEC", to_text(ist(28, 9, 15)), 5e9)
    assert (later["kind"], later["symbol"], later["buy_from"]) == ("later", "CSBBANK", to_text(ist(25, 9, 15, month=1, year=2027)))
    assert all(t["news_at"] <= t["decided_at"] < t["buy_from"] for t in (later, bought))


def test_a_list_made_after_the_open_is_not_used(paper, config, db):
    filing(db, config, "KEC", WON, ist(24, 18), text=ORDER)
    save_list(paper, ist(28, 9, 20))
    assert paper.plan_lists() == 0


def test_news_during_market_hours_is_bought_in_the_next_minute_and_once(paper, config, db):
    filing(db, config, "KEC", WON, ist(28, 11, 35), text=ORDER)
    now = ist(28, 11, 37) + timedelta(seconds=20)
    assert paper.note_news(now) == 1
    filing(db, config, "KEC", WON, ist(28, 11, 39), text=ORDER)
    assert paper.note_news(ist(28, 11, 40)) == 0
    trade, = db.paper_trades()
    assert (trade["kind"], trade["decided_at"], trade["buy_from"]) == ("news", to_text(now), to_text(ist(28, 11, 38)))


@pytest.mark.parametrize("why, at, text, now", [
    ("the market is closed", ist(24, 18), ORDER, ist(24, 18, 5)),
    ("too late to sell the same day", ist(28, 15, 5), ORDER, ist(28, 15, 6)),
    ("the news came overnight", ist(24, 18), ORDER, ist(28, 9, 20)),
    ("the order is small", ist(28, 11), ORDER.replace("500", "5"), ist(28, 11, 2)),
    ("the news is an hour old", ist(28, 11), ORDER, ist(28, 12, 5)),
])
def test_news_that_is_not_bought(paper, config, db, why, at, text, now):
    filing(db, config, "KEC", WON, at, text=text)
    assert paper.note_news(now) == 0, why


def test_bad_news_stops_a_purchase(paper, config, db):
    filing(db, config, "KEC", WON, ist(28, 11), text=ORDER)
    story(db, config, "KEC International shares crash after ED raid", ist(28, 10))
    assert paper.note_news(ist(28, 11, 2)) == 0


# --- prices --------------------------------------------------------------------------
def planned(paper, config, db, symbol="KEC"):
    filing(db, config, symbol, WON, ist(24, 18), text=ORDER)
    save_list(paper)


def test_a_day_is_worked_out_from_real_minutes(paper, config, db):
    planned(paper, config, db)
    trade, = refresh(paper, Prices(share=lambda m: 100 + m / 100, index=lambda m: 1000 - m / 100))
    found = outcomes(trade, 0.004)
    assert [trade["result"]["buys"][d]["price"] for d in ("0", "15", "60")] == [100, 100.15, 100.6]
    assert found[0, 1]["before_costs"] == pytest.approx(0.0374) and found[0, 1]["own"] == pytest.approx(0.0334) and found[0, 1]["index"] == pytest.approx(-0.00374)
    assert found[0, 1]["beat"] == pytest.approx(0.0334 + 0.00374) and found[0, 1]["final"] and not trade["done"]  # days 3 and 5 are still to come


def test_during_the_day_the_result_is_only_so_far(paper, config, db):
    planned(paper, config, db)
    trade, = refresh(paper, Prices(minutes=25), ist(28, 9, 40))
    assert set(trade["result"]["buys"]) == {"0", "15"} and not outcomes(trade, 0.004)[0, 1]["final"]
    assert tally([trade], "open", 0.004)["trades"] == 0  # an unfinished trade is not counted
    trade, = refresh(paper, Prices(), EVENING)
    assert set(trade["result"]["buys"]) == {"0", "15", "60"} and tally([trade], "open", 0.004)["trades"] == 1


def test_a_share_that_already_jumped_is_skipped_at_that_time_only(paper, config, db):
    planned(paper, config, db)
    trade, = refresh(paper, Prices(share=lambda m: 106 if m < 60 else 103))
    buys = trade["result"]["buys"]
    assert buys["0"]["skip"] == buys["15"]["skip"] == "Already up 6.0%" and buys["60"]["price"] == 103 and buys["0"]["seen"] == 106
    assert tally([trade], "open", 0.004)["trades"] == 0


def test_nobody_traded_it(paper, config, db):
    planned(paper, config, db)
    trade, = refresh(paper, Prices(silent=range(0, 12)))
    assert trade["result"]["buys"]["0"]["skip"] == "Nobody traded the share at that time" and "price" in trade["result"]["buys"]["15"]


def test_a_thinly_traded_share_is_left_out_but_still_shown(paper, config, db):
    planned(paper, config, db)
    trade, = refresh(paper, Prices(volume=100_000))
    assert trade["result"]["left_out"].startswith("Too little trading: about ₹1.0 crore a day") and outcomes(trade, 0.004)
    assert tally([trade], "open", 0.004)["trades"] == 0


def test_the_size_check_warns_the_evening_before(paper, config, db, tmp_path):
    filing(db, config, "KEC", WON, ist(24, 18), text=ORDER)
    refresh(paper, Prices(volume=100_000), ist(24, 21))
    page = Dashboard(tmp_path, config, PATTERNS, clock=lambda: ist(24, 21))
    try:
        coming = page.paper({})
        assert [(c["symbol"], c["thin"]) for c in coming["coming"]] == [("KEC", 1e7)] and coming["trades"] == [] and coming["next_open"] == to_text(ist(28, 9, 15))
        assert [e["thin"] for e in page.overnight({})["sections"]["good"]] == [1e7]
    finally:
        page.close()


def test_selling_on_day_three_and_five(paper, config, db):
    planned(paper, config, db)
    refresh(paper, Prices())
    db.save_index_days([(MARKET, "2026-12-30", 1010), (MARKET, "2027-01-01", 990)])
    prices = Prices(days={"2026-12-30": 110.0, "2027-01-01": 90.0})
    trade, = refresh(paper, prices, ist(30, 18))
    assert "3" not in trade["result"]["sells"]  # the closing price of a day is only known the next day
    trade, = refresh(paper, prices, ist(4, 18, month=1, year=2027))
    found = outcomes(trade, 0.004)
    assert found[0, 3]["before_costs"] == pytest.approx(0.10) and found[0, 5]["index"] == pytest.approx(-0.01) and trade["done"]


def test_missed_prices_are_fetched_on_a_later_day(paper, config, db):
    planned(paper, config, db)
    prices = Prices()
    trade, = refresh(paper, prices, ist(29, 10))
    assert outcomes(trade, 0.004)[0, 1]["final"] and any(p.endswith("minutes/1/2026-12-28/2026-12-28") for p in prices.asked)


def test_without_an_answer_nothing_is_invented(paper, config, db):
    planned(paper, config, db)
    trade, = refresh(paper, lambda request: httpx.Response(503))
    assert trade["result"] == {} and not trade["done"]


# --- the results -----------------------------------------------------------------------
def trade(day, beat, kind="open", practice=0, left_out=None):
    buy, sell = {"at": "1", "price": 100.0, "index": 100.0}, {"at": "2", "price": 100 * (1 + beat + 0.004), "index": 100.0}
    return {"kind": kind, "day": day, "practice": practice, "result": {"buys": {d: buy for d in ("0", "15", "60")}, "sells": {"1": sell}, "closed": True} | ({"left_out": left_out} if left_out else {})}


def test_only_fair_trades_are_counted():
    result = tally([trade("a", 0.02), trade("a", -0.01), trade("b", 0.5, practice=1), trade("b", 0.5, left_out="thin"), trade("b", 0.5, kind="news")], "open", 0.004)
    assert (result["trades"], result["days"], result["won"], result["verdict"]) == (2, 1, 1, "early") and result["beat"] == pytest.approx(0.005)
    assert result["grid"][0]["cells"][0] == {"n": 2, "beat": pytest.approx(0.005)} and result["grid"][0]["cells"][1] == {"n": 0, "beat": None}


@pytest.mark.parametrize("beats, days, expected", [
    ([0.01, -0.02] * 50, 25, "stop"), ([0.01, 0.012] * 50, 25, "promising"), ([0.05, -0.049] * 50, 10, "early"), ([0.01] * 99, 25, "early"),
    ([-0.001] * 95 + [0.5] * 5, 25, "luck"),  # only five lucky trades
])
def test_the_stop_rule(beats, days, expected):
    assert tally([trade(str(i % days), b) for i, b in enumerate(beats)], "open", 0.004)["verdict"] == expected


def test_luck_counts_days_not_shares():
    one_each = [(str(i), {"beat": 0.01 * (-1) ** i}) for i in range(20)]
    same_day = [(str(i), {"beat": 0.01 * (-1) ** i}) for i in range(20) for _ in range(10)]
    assert luck(same_day) == pytest.approx(luck(one_each)) and luck(one_each[:4]) is None
    assert verdict({"trades": 100, "days": 19, "beat": 1, "luck": 0, "without_best": 1}) == "early"


def test_paper_trades_are_not_in_the_versions(paper, config, db, tmp_path):
    db.log_poll("nse", ist(24, 20, 59), True, 200, 5, 5, 1)
    page = Dashboard(tmp_path, config, PATTERNS, clock=lambda: ist(24, 21))
    try:
        version = page.start_update({})["version"]
        assert "paper" not in page.version({"id": version})["pages"]
    finally:
        page.close()


def test_times_are_said_with_am_and_pm():
    assert [clock(ist(24, h, 5)) for h in (0, 9, 12, 15)] == ["12:05 am", "9:05 am", "12:05 pm", "3:05 pm"]
