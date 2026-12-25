"""Two extra tests of buying into fear. Usage: python research/panic.py

1. A waiting order below yesterday's price, filled during the fall, for raids and for any fall.
2. Buying the morning after a share and the whole market fell together.

Every market day gets one vote. Otherwise a few days when hundreds of shares fell at once decide the answer.
"""

import statistics
import sys
from collections import defaultdict
from datetime import date

from collect import load_patterns
from stocklead.config import data_dir, load_config
from stocklead.db import Database
from stocklead.news_tags import NewsTagger
from study import COST, INDEX, SPLIT_DAY, average_range, clean, find_events, load_prices

FIRST = date(2019, 1, 1)


def show(name: str, trades: dict[date, list[float]]) -> str:
    votes = {day: statistics.fmean(values) for day, values in trades.items()}
    every = [v for values in trades.values() for v in values]
    if len(votes) < 5:
        return f"   {name:<18} too few"
    low, high = average_range(list(votes.items()), 400)
    parts = [[v for d, v in votes.items() if (d >= SPLIT_DAY) == late] for late in (False, True)]
    early, late = (f"{statistics.fmean(p) * 100:+.1f}%" if p else "-" for p in parts)
    return (f"   {name:<18} {len(every):>5} trades on {len(votes):>4} days: average {statistics.fmean(votes.values()) * 100:+.1f}% "
            f"(range {low * 100:+.1f}% to {high * 100:+.1f}%), middle {statistics.median(every) * 100:+.1f}%, wins {sum(v > 0 for v in every) / len(every):.0%}, earlier {early}, later {late}")


def fill(p, first: int, wait: int, level: float) -> tuple[int, float] | None:
    """The day and price at which an order set `level` below the close before `first` is filled within `wait` days.

    An opening price below the order fills at the opening price. A share stuck at its lower limit can still be bought.
    """
    if first < 1:
        return None
    order = p.closes[first - 1] * (1 + level)
    return next(((i, min(p.opens[i], order)) for i in range(first, min(first + wait, len(p.days))) if p.lows[i] <= order), None)


def waiting_orders(spots, prices: dict, level: float, wait: int = 1) -> list[str]:
    """`spots` are (symbol, day number) pairs. Each is bought at most once."""
    results = {0: defaultdict(list), 1: defaultdict(list), 5: defaultdict(list)}
    for symbol, first in spots:
        p = prices[symbol]
        if not (filled := fill(p, first, wait, level)):
            continue
        i, paid = filled
        for hold, days in results.items():
            if i + hold < len(p.days):
                days[p.days[i]].append(p.closes[i + hold] / paid - 1 - COST)
    return [show(name, days) for name, days in zip(("same-day close", "next close", "5 days"), results.values())]


def _stuck_high(p, i: int) -> bool:
    """At its upper limit all day, so nobody was selling."""
    return p.highs[i] == p.lows[i] > p.closes[i - 1]


def after_market_falls(prices: dict, index, share_fall: float, market_fall: float) -> list[str]:
    at = {day: i for i, day in enumerate(index.days)}
    plain, over = defaultdict(list), defaultdict(list)
    for p in prices.values():
        for i in range(1, len(p.days) - 5):
            day, k = p.days[i], at.get(p.days[i])
            if day < FIRST or not k or p.closes[i] / p.closes[i - 1] - 1 > share_fall or _stuck_high(p, i + 1):
                continue
            if index.closes[k] / index.closes[k - 1] - 1 > market_fall or p.days[i + 1] not in at or p.days[i + 5] not in at:
                continue
            gain = p.closes[i + 5] / p.opens[i + 1] - 1 - COST
            plain[day].append(gain)
            over[day].append(gain - (index.closes[at[p.days[i + 5]]] / index.opens[at[p.days[i + 1]]] - 1))
    return [show("5 days", plain), show("5 days over index", over)]


def main() -> int:
    config, db = load_config(), Database(data_dir() / "stocklead.db")
    large = db.large_companies()
    tagger = NewsTagger(config["news"]["tags"], db.securities(), large)
    db.close()
    everything = load_prices()
    index = everything.pop(INDEX)
    prices = {s: p for s, p in everything.items() if clean(p)}
    big = {s: p for s, p in prices.items() if s in large}
    raids = [(e.symbol, prices[e.symbol].at_or_after(e.day)) for e in find_events(load_patterns(), tagger.tag)
             if e.pattern == "raid" and e.symbol in prices]
    any_day = [(s, i) for s, p in big.items() for i in range(p.at_or_after(FIRST), len(p.days))]
    for level in (-0.03, -0.05, -0.08):
        print(f"Waiting order {-level:.0%} below yesterday's close, placed on raid news and kept for two days")
        print("\n".join(waiting_orders(raids, prices, level, wait=2)))
    for level in (-0.08, -0.12):
        print(f"Waiting order {-level:.0%} below yesterday's close, any Nifty 500 company, any reason")
        print("\n".join(waiting_orders(any_day, prices, level)))
    for name, group in (("all companies", prices), ("Nifty 500 companies", big)):
        print(f"Share fell 8%+ on a day the market fell 1.5%+, bought next morning, {name}")
        print("\n".join(after_market_falls(group, index, -0.08, -0.015)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
