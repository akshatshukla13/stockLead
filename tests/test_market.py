import asyncio
from datetime import date

import httpx
import pytest

from helpers import ist
from stocklead.market import MARKET, Calendar, daily_moves, fetch_holidays, fetch_index_days, panic_days

CHRISTMAS = Calendar({date(2026, 12, 25)})


@pytest.mark.parametrize("now, start, end", [
    (ist(24, 20, 45), ist(24, 15, 30), ist(28, 9, 15)),  # Thursday evening before Christmas: the next open is Monday
    (ist(27, 11), ist(24, 15, 30), ist(28, 9, 15)),
    (ist(28, 8, 30), ist(24, 15, 30), ist(28, 9, 15)),
    (ist(28, 12), ist(24, 15, 30), ist(28, 9, 15)),  # during the session, stay on this morning's list
    (ist(28, 15, 30), ist(28, 15, 30), ist(29, 9, 15)),
])
def test_overnight_covers_weekends_and_holidays(now, start, end):
    assert CHRISTMAS.overnight(now) == (start, end)


def test_market_hours():
    assert CHRISTMAS.in_session(ist(24, 9, 15)) and not CHRISTMAS.in_session(ist(24, 15, 30))
    assert not CHRISTMAS.in_session(ist(25, 12)) and not CHRISTMAS.in_session(ist(26, 12))


def test_holiday_and_index_pages_are_read():
    def handler(request):
        if request.url.path.endswith("holidays"):
            return httpx.Response(200, json={"data": [
                {"date": "2026-12-25", "description": "Christmas", "holiday_type": "TRADING_HOLIDAY", "closed_exchanges": ["NSE", "BSE"]},
                {"date": "2026-11-08", "description": "Diwali", "holiday_type": "SPECIAL_TIMING", "closed_exchanges": []},
                {"date": "2026-01-01", "description": "New Year", "holiday_type": "TRADING_HOLIDAY", "closed_exchanges": ["MCX"]}]})
        assert "NSE_INDEX%7CNifty%20500" in str(request.url)
        return httpx.Response(200, json={"data": {"candles": [["2026-12-24T00:00:00+05:30", 1, 2, 0, 23664.1, 0, 0]]}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_holidays(client), await fetch_index_days(client, MARKET, date(2026, 12, 24), history=False)

    assert asyncio.run(run()) == ([("2026-12-25", "Christmas")], [(MARKET, "2026-12-24", 23664.1)])


def test_panic_days_tell_market_from_sector():
    days = {MARKET: [("d1", 100), ("d2", 98), ("d3", 98), ("d4", 98.1)], "Nifty IT": [("d1", 100), ("d2", 99), ("d3", 95), ("d4", 95)]}
    found = panic_days(days, 0.015, 0.03)
    assert [(f["day"], f["whole_market"], [name for name, _ in f["sectors"]]) for f in found] == [("d3", False, ["Nifty IT"]), ("d2", True, [])]
    assert daily_moves([("d1", 0), ("d2", 5)]) == []  # a zero price is bad data, not a rise
