import asyncio
from datetime import date, timedelta

import httpx
import pytest

from helpers import PATTERNS, filing, ist, setup_names, story
from stocklead.health import find_problems
from stocklead.market import MARKET, Calendar
from stocklead.shares import load_shares, save_shares
from stocklead.watch import Watch, stay_awake
from test_recorder import FakeAlerts, make

CYBER = "Subject: Cyber Incident Dear Sir, we wish to inform you that the Bank detected unauthorised transactions."


@pytest.fixture
def watch(db, config, tmp_path):
    setup_names(db)
    db.save_holidays([("2026-12-25", "Christmas")])
    return Watch(db, config, PATTERNS, FakeAlerts(), tmp_path)


def test_filing_not_in_the_news_alerts_once(db, config, watch):
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), text=CYBER)
    assert [asyncio.run(watch.send_alerts(ist(24, 17, minute))) for minute in (34, 35)] == [1, 0]
    assert watch.alerts.sent[0].startswith("Don't buy now, buy later: CSBBANK, CSB Bank Limited.") and "not in our news feeds yet" in watch.alerts.sent[0]
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 50), text=CYBER)  # a second filing about the same event
    assert asyncio.run(watch.send_alerts(ist(24, 17, 55))) == 0


def test_no_alert_when_reported_unread_old_or_routine(db, config, watch):
    story(db, config, "KEC International wins Rs 1,147 crore order", ist(24, 17))
    order = "Subject: Order Dear Sir, the Company has received orders worth Rs. 1,147 crore."
    filing(db, config, "KEC", "Bagging/Receiving of orders", ist(24, 17, 5), text=order)  # the news had it first
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 5), status="pending")  # not read yet, so wait
    filing(db, config, "BONDADA", "Bagging/Receiving of orders", ist(24, 12), text=order)  # too old to be news
    filing(db, config, "PACEDIGITK", "Bagging/Receiving of orders", ist(24, 17, 5), text=order, live=False)  # picked up after a restart
    filing(db, config, "MOTISONS", "Bagging/Receiving of orders", ist(24, 17, 5), text="Subject: Order Dear Sir, orders worth Rs. 5 crore.")
    assert watch.find_alerts(ist(24, 17, 10)) == []


def test_bad_news_about_my_share_alerts_from_news_too(db, config, watch, tmp_path):
    save_shares(tmp_path, ["AGIIL"])
    story(db, config, "AGI Infra shares crash after ED raid", ist(24, 17))
    story(db, config, "ED raid at AGI Infra offices", ist(24, 17, 1))
    story(db, config, "Motisons Jewellers shares crash after ED raid", ist(24, 17))  # not mine
    assert asyncio.run(watch.send_alerts(ist(24, 17, 2))) == 1
    assert watch.alerts.sent[0].startswith("Check it now: AGIIL") and "You own this: raid" in watch.alerts.sent[0]


def test_morning_list_is_saved_once_and_only_on_time(db, config, watch):
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), text=CYBER)
    times = [ist(24, 8, 29), ist(25, 8, 35), ist(27, 8, 35), ist(28, 8, 29), ist(28, 8, 31), ist(28, 8, 32), ist(28, 9, 15)]
    assert [asyncio.run(watch.save_morning_list(t)) for t in times] == [False, False, False, False, True, False, False]
    assert db.saved_overnight(date(2026, 12, 28))["sections"]["warnings"][0]["symbol"] == "CSBBANK"
    assert "Potential buys at market open: 0. Don't buy now, buy later: 1 (CSBBANK). Paper trades only." in watch.alerts.sent[0]


def test_market_history_once_a_day_and_todays_figures_until_after_close(db, config, watch):
    asked = []

    def handler(request):
        asked.append(request.url.path)
        if "holidays" in request.url.path:
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"data": {"candles": [["2026-12-24T00:00:00+05:30", 1, 1, 1, 100, 0, 0]]}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for moment in (ist(24, 8), ist(24, 11), ist(24, 15, 45), ist(24, 16), ist(25, 11)):
                before = len(asked)
                await watch.refresh_market(client, moment)
                yield_counts.append(len(asked) - before)

    yield_counts, names = [], len(config["market"]["sectors"]) + 1
    asyncio.run(run())
    assert yield_counts == [names + 1, names, names, 0, names + 1]  # Christmas: history only
    assert db.index_days()[MARKET] == [("2026-12-24", 100.0)] and date(2026, 12, 25) in db.holidays()  # known holidays are kept


def test_no_quiet_warning_on_a_holiday(config, db, tmp_path, feed):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(200, content=feed))
    asyncio.run(recorder.poll(recorder.sources[0]))
    friday = ist(25, 12)
    db.log_poll("nse", friday, True, 200, 0, 0, 1)
    ask = lambda calendar: list(find_problems(db, recorder.sources[:1], config["health"], friday, friday, calendar))  # noqa: E731
    assert ask(Calendar()) == ["quiet:nse"] and ask(Calendar({date(2026, 12, 25)})) == []


def test_filings_saved_by_an_older_version_get_read(config, db, tmp_path):
    setup_names(db)
    item = filing(db, config, "CSBBANK", "Resignation", ist(24, 12))
    db.conn.execute("DELETE FROM documents")
    assert db.queue_documents(ist(24, 12) - timedelta(days=1)) == 1 and db.queue_documents(ist(24, 0)) == 0
    assert db.next_document(ist(24, 13))["item_id"] == item


def test_shares_file_survives_damage(tmp_path):
    assert load_shares(tmp_path) == []
    save_shares(tmp_path, ["B", "A", "A"])
    assert load_shares(tmp_path) == ["A", "B"]
    (tmp_path / "my_shares.json").write_text("{broken")
    assert load_shares(tmp_path) == []


def test_keep_awake_can_be_turned_off():
    assert stay_awake(False) is False
