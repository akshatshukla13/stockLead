import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "research"))
from study import COST, Event, Prices, average_range, back_within, bucket, dip_trade, first_mentions, matched, ordinary_dips, pop_trade  # noqa: E402

START = date(2024, 1, 1)


def series(closes, opens=None):
    days = [START + timedelta(days=i) for i in range(len(closes))]
    opens = opens or [closes[max(i - 1, 0)] for i in range(len(closes))]  # each day opens at the previous close
    return Prices(days, opens, [max(a, b) for a, b in zip(opens, closes)], [min(a, b) for a, b in zip(opens, closes)], closes)


FLAT = series([1000.0] * 100)


def test_a_panic_that_reverses_is_measured_from_the_next_open():
    stock = series([100.0] * 10 + [90.0, 92.0, 95.0, 100.0] + [100.0] * 86)
    trade = dip_trade(Event("raid", "X", START + timedelta(days=10), ""), stock, FLAT)
    assert trade.signal == START + timedelta(days=10)
    assert trade.fall == pytest.approx(-0.10)
    assert trade.returns[1] == pytest.approx(92 / 90 - 1 - COST)  # bought at 90, the open after the fall
    assert trade.returns[3] == pytest.approx(100 / 90 - 1 - COST)
    assert trade.back_after == 3


def test_a_rebound_before_the_buying_price_is_not_counted_as_profit():
    closes = [100.0] * 10 + [90.0] + [100.0] * 89
    opens = [100.0] * 10 + [100.0, 100.0] + [100.0] * 88  # the next day already opens back at 100
    trade = dip_trade(Event("raid", "X", START + timedelta(days=10), ""), series(closes, opens), FLAT)
    assert trade.returns[5] == pytest.approx(-COST)


def test_market_wide_falls_are_not_blamed_on_the_news():
    both = [100.0] * 10 + [90.0] * 90
    index = series([c * 10 for c in both])
    assert dip_trade(Event("raid", "X", START + timedelta(days=10), ""), series(both), index) is None


def test_no_fall_means_no_dip_trade_but_good_news_is_always_bought():
    stock = series([100.0] * 100)
    event = Event("x", "X", START + timedelta(days=10), "")
    assert dip_trade(event, stock, FLAT) is None
    assert pop_trade(event, stock, FLAT).returns[20] == pytest.approx(-COST)


def test_never_recovering_is_recorded():
    stock = series([100.0] * 10 + [80.0] * 90)
    trade = dip_trade(Event("raid", "X", START + timedelta(days=10), ""), stock, FLAT)
    assert trade.back_after is None
    assert back_within([trade], 20, START + timedelta(days=99)) == 0
    assert back_within([trade], 20, START + timedelta(days=15)) is None  # too recent to judge


def test_repeat_stories_are_one_event():
    day = lambda n: Event("raid", "X", START + timedelta(days=n), "")
    assert [e.day for e in first_mentions([day(0), day(1), day(60), day(120), day(300)])] == [START, START + timedelta(days=300)]


def test_ordinary_dips_avoid_event_periods():
    stock = series([100.0] * 10 + [90.0] * 90)
    assert len(ordinary_dips("X", stock, FLAT, [])) == 1
    assert ordinary_dips("X", stock, FLAT, [START + timedelta(days=30)]) == []


def test_comparison_uses_falls_of_the_same_size():
    def trade(fall, value):
        t = dip_trade(Event("r", "X", START + timedelta(days=10), ""), series([100.0] * 10 + [100 * (1 + fall)] * 90), FLAT)
        t.returns = {5: value}
        return t

    ordinary = [trade(-0.04, 0.01), trade(-0.20, 0.09)]
    assert bucket(-0.04) == 0 and bucket(-0.20) == 3
    assert matched([trade(-0.20, 0)], ordinary, lambda t: t.returns[5]) == pytest.approx(0.09)


def test_average_range_contains_the_average():
    values = [(START + timedelta(days=30 * i), v) for i, v in enumerate([0.01, 0.03, -0.02, 0.05, 0.0, 0.02])]
    low, high = average_range(values)
    assert low < 0.015 < high


def test_a_waiting_order_is_filled_once_and_never_at_a_better_price_than_was_possible():
    from panic import fill

    days = [date(2024, 1, d) for d in (1, 2, 3, 4)]
    p = Prices(days, opens=[100, 99, 90, 95], highs=[100, 99, 92, 95], lows=[100, 98, 88, 95], closes=[100, 98, 91, 95])
    assert fill(p, 1, 1, -0.03) is None  # low of 98 never reached 97
    assert fill(p, 1, 2, -0.03) == (2, 90)  # opened below the order, so it filled at the opening price
    assert fill(p, 1, 2, -0.11) == (2, 89)
    assert fill(p, 0, 2, -0.03) is None  # no earlier price to measure from


def test_waiting_before_buying_counts_each_day_once():
    from later import after_waiting
    trades = [{"signal": "d1", "returns": {"20": -0.104, "60": -0.104}}, {"signal": "d1", "returns": {"20": -0.004, "60": 0.096}}, {"signal": "d2", "returns": {"20": 0.0}}]
    assert after_waiting(trades, 0, 20) == pytest.approx([-0.054, 0.0])
    assert after_waiting(trades, 20, 60) == pytest.approx([((0.9 / 0.9 - 1) + (1.1 - 1)) / 2 - COST])
