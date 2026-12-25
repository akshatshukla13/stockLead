"""Measure what happened to share prices after each event type.

Rules that keep the test honest:
- A trade is only opened after the information existed: buy at the NEXT day's opening price.
- Returns are measured against the Nifty 500 over the same days, minus trading costs.
- Falls after bad news are compared with ordinary falls of the same size in the same shares.
- Results are split into an earlier and a later period. A pattern must hold in both.

Usage: python research/study.py prices [seconds]    (download daily prices for every company found)
       python research/study.py report    (print and save the results)
       python research/study.py shuffled  (same test on random dates; it must not show a profit)
"""

import json
import random
import re
import sqlite3
import statistics
import sys
import time
from bisect import bisect_left
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import quote

import httpx

from collect import cache_dir, load_patterns
from stocklead.config import data_dir, load_config
from stocklead.db import Database
from stocklead.models import IST
from stocklead.news_tags import NewsTagger

HOLDS = (1, 3, 5, 10, 20, 40, 60)
COST = 0.0040  # round trip: about 0.22% in taxes and charges, the rest for slippage
SPLIT_DAY = date(2024, 1, 1)
QUIET_DAYS = 90  # a second story on the same company and topic within this time is the same event
DIP = -0.03
BUCKETS = (-0.05, -0.08, -0.12)
INDEX = "NIFTY500"
PRICE_WORKERS = 4


@dataclass(frozen=True)
class Event:
    pattern: str
    symbol: str
    day: date
    title: str


@dataclass
class Prices:
    days: list[date]
    opens: list[float]
    highs: list[float]
    lows: list[float]
    closes: list[float]

    def at_or_after(self, day: date) -> int:
        return bisect_left(self.days, day)


@dataclass
class Trade:
    symbol: str
    signal: date
    fall: float  # abnormal move from the last close before the news to the signal day's close
    returns: dict[int, float]  # holding days -> return over the index, after costs
    back_after: int | None  # trading days until the old price was reached again
    worst: float  # lowest point within 20 days, from the buying price
    locked: bool  # the price never moved on the buying day: stuck at its lower or upper limit


# --- finding events -------------------------------------------------------
def find_events(settings: dict, tag) -> list[Event]:
    events = []
    for pattern in settings["patterns"]:
        must = [re.compile(p, re.I) for p in pattern["must"]]
        skip = [re.compile(p, re.I) for p in pattern["skip"] + pattern.get("skip_in_study", [])]
        found = []
        for file in cache_dir().glob(f"{pattern['name']}_*.json"):
            for story in json.loads(file.read_text(encoding="utf-8"))["stories"]:
                title = story["title"]
                if not all(p.search(title) for p in must) or any(p.search(title) for p in skip):
                    continue
                companies = [value for kind, value in tag(title) if kind == "company"]
                if len(companies) == 1:  # round-ups naming several companies are not one company's event
                    found.append(Event(pattern["name"], companies[0], datetime.fromisoformat(story["at"]).astimezone(IST).date(), title))
        events += first_mentions(found)
    return events


def first_mentions(events: list[Event]) -> list[Event]:
    kept, last = [], {}
    for event in sorted(events, key=lambda e: (e.day, e.title)):
        previous = last.get(event.symbol)
        if previous is None or (event.day - previous).days > QUIET_DAYS:
            kept.append(event)
        last[event.symbol] = event.day
    return kept


# --- measuring ------------------------------------------------------------
def measure(stock: Prices, index: Prices, before: int, signal: int, symbol: str) -> Trade | None:
    """Buy at the open after `signal`. `before` is the last day untouched by the news."""
    entry = signal + 1
    if before < 0 or entry >= len(stock.days):
        return None
    at = {day: i for i, day in enumerate(index.days)} if not hasattr(index, "_at") else index._at
    index._at = at
    if stock.days[before] not in at or stock.days[signal] not in at or stock.days[entry] not in at:
        return None
    old, paid, index_paid = stock.closes[before], stock.opens[entry], index.opens[at[stock.days[entry]]]
    fall = stock.closes[signal] / old - index.closes[at[stock.days[signal]]] / index.closes[at[stock.days[before]]]
    returns = {}
    for hold in HOLDS:
        out = entry + hold - 1
        if out < len(stock.days) and stock.days[out] in at:
            returns[hold] = stock.closes[out] / paid - index.closes[at[stock.days[out]]] / index_paid - COST
    ahead = range(entry, min(entry + 60, len(stock.days)))
    back = next((i - signal for i in ahead if stock.highs[i] >= old), None)
    worst = min(stock.lows[i] for i in ahead[:20]) / paid - 1
    return Trade(symbol, stock.days[signal], fall, returns, back, worst, stock.highs[entry] == stock.lows[entry])


def dip_trade(event: Event, stock: Prices, index: Prices) -> Trade | None:
    """The first close, up to two days after the story, that is 3% or more below the old price against the index."""
    first = stock.at_or_after(event.day)
    for signal in range(first, min(first + 3, len(stock.days))):
        if (stock.days[signal] - event.day).days > 7:
            return None
        trade = measure(stock, index, first - 1, signal, event.symbol)
        if trade and trade.fall <= DIP:
            return trade
    return None


def pop_trade(event: Event, stock: Prices, index: Prices) -> Trade | None:
    first = stock.at_or_after(event.day)
    if first >= len(stock.days) or (stock.days[first] - event.day).days > 7:
        return None
    return measure(stock, index, first - 1, first, event.symbol)


def ordinary_dips(symbol: str, stock: Prices, index: Prices, avoid: list[date]) -> list[Trade]:
    """Falls of 3% or more against the index with no recorded event within 60 days."""
    trades, skip_until = [], 0
    for i in range(1, len(stock.days) - 1):
        if i < skip_until or stock.days[i] < date(2019, 1, 1) or stock.closes[i] / stock.closes[i - 1] - 1 > -0.02:
            continue
        if any(abs((stock.days[i] - day).days) <= 60 for day in avoid):
            continue
        trade = measure(stock, index, i - 1, i, symbol)
        if trade and trade.fall <= DIP:
            trades.append(trade)
            skip_until = i + 10
    return trades


def bucket(fall: float) -> int:
    return sum(fall <= edge for edge in BUCKETS)


def clean(prices: Prices) -> bool:
    """Daily moves above 45% are almost always unadjusted corporate actions, not trading."""
    return all(abs(b / a - 1) < 0.45 for a, b in zip(prices.closes, prices.closes[1:]) if a)


# --- summarising ----------------------------------------------------------
def average_range(values: list[tuple[date, float]], rounds: int = 1000) -> tuple[float, float]:
    """90% range for the average, resampling whole months because events in one month move together."""
    months = defaultdict(list)
    for day, value in values:
        months[(day.year, day.month)].append(value)
    groups, rng, means = list(months.values()), random.Random(7), []
    for _ in range(rounds):
        picked = [v for group in rng.choices(groups, k=len(groups)) for v in group]
        means.append(sum(picked) / len(picked))
    means.sort()
    return means[int(rounds * 0.05)], means[int(rounds * 0.95)]


def summary(trades: list[Trade], hold: int) -> dict | None:
    values = [(t.signal, t.returns[hold]) for t in trades if hold in t.returns]
    if len(values) < 5:
        return None
    only = [v for _, v in values]
    low, high = average_range(values)
    return {"n": len(only), "mean": statistics.mean(only), "median": statistics.median(only),
            "wins": sum(v > 0 for v in only) / len(only), "low": low, "high": high}


def back_within(trades: list[Trade], days: int, last_day: date) -> float | None:
    """Share of trades that reached the old price again, ignoring trades too recent to judge."""
    old_enough = [t for t in trades if (last_day - t.signal).days >= days * 1.6]
    return sum(t.back_after is not None and t.back_after <= days for t in old_enough) / len(old_enough) if old_enough else None


def matched(trades: list[Trade], ordinary: list[Trade], value) -> float | None:
    """Average for ordinary falls, weighted to the same mix of fall sizes and periods as the event trades."""
    pools = defaultdict(list)
    for trade in ordinary:
        if (v := value(trade)) is not None:
            pools[_kind(trade)].append(v)
    wanted = [_kind(t) for t in trades]
    if not wanted or any(not pools[k] for k in wanted):
        return None
    averages = {k: statistics.fmean(pools[k]) for k in set(wanted)}
    return sum(averages[k] for k in wanted) / len(wanted)


def _kind(trade: Trade) -> tuple[int, bool]:
    return bucket(trade.fall), trade.signal >= SPLIT_DAY


# --- prices ---------------------------------------------------------------
def price_store() -> sqlite3.Connection:
    store = sqlite3.connect(data_dir() / "research" / "prices.db")
    store.execute("CREATE TABLE IF NOT EXISTS prices (symbol TEXT PRIMARY KEY, candles TEXT NOT NULL)")
    return store


def download_prices(wanted: dict[str, str], seconds: float) -> int:
    """Fetch daily candles from Upstox's public history. Returns how many are still missing."""
    store, stop = price_store(), time.monotonic() + seconds
    have = {row[0] for row in store.execute("SELECT symbol FROM prices")}
    todo = {symbol: key for symbol, key in wanted.items() if symbol not in have}
    done = 0
    with (httpx.Client(headers={"User-Agent": "stocklead-feed-reader/0.1"}, timeout=20) as client, ThreadPoolExecutor(PRICE_WORKERS) as pool):
        def fetch(item):
            symbol, key = item
            if time.monotonic() > stop:
                return symbol, None
            try:
                reply = client.get(f"https://api.upstox.com/v3/historical-candle/{quote(key, safe='')}/days/1/{date.today()}/2018-06-01")
                time.sleep(0.5)
                if reply.status_code in (400, 404):  # Upstox does not know this share
                    return symbol, []
                return symbol, reply.json()["data"]["candles"] if reply.status_code == 200 else None
            except httpx.HTTPError:
                return symbol, None

        for symbol, candles in pool.map(fetch, todo.items()):
            if candles is not None:
                store.execute("INSERT OR REPLACE INTO prices VALUES (?,?)", (symbol, json.dumps([c[:5] for c in reversed(candles)])))
                store.commit()
                done += 1
    return len(todo) - done


def load_prices() -> dict[str, Prices]:
    result = {}
    for symbol, text in price_store().execute("SELECT symbol, candles FROM prices"):
        rows = [c for c in json.loads(text) if c[1] and c[4]]
        if len(rows) > 60:
            result[symbol] = Prices([date.fromisoformat(c[0][:10]) for c in rows], *([c[i] for c in rows] for i in (1, 2, 3, 4)))
    return result


def main() -> int:
    config, settings = load_config(), load_patterns()
    db = Database(data_dir() / "stocklead.db")
    securities = db.securities()
    tagger = NewsTagger(config["news"]["tags"], securities, db.large_companies())
    db.close()
    events = find_events(settings, tagger.tag)
    if sys.argv[1:2] == ["prices"]:
        isins = {s.symbol: s.isin for s in securities}
        wanted = {INDEX: "NSE_INDEX|Nifty 500", **{e.symbol: f"NSE_EQ|{isins[e.symbol]}" for e in events}}
        left = download_prices(wanted, seconds=float(sys.argv[2]) if len(sys.argv) > 2 else 45)
        print(f"{len(events)} events, {len(wanted) - 1} companies, {left} price histories still to fetch")
        return 0
    from report import build

    prices = load_prices()
    if sys.argv[1:2] == ["shuffled"]:
        rng, days = random.Random(11), prices[INDEX].days
        first = bisect_left(days, date.fromisoformat(settings["first_day"]))
        events = [Event(e.pattern, e.symbol, rng.choice(days[first:-1]), e.title) for e in events]
        print(build(settings, events, prices, save=False))
        return 0
    print(build(settings, events, prices))
    return 0


if __name__ == "__main__":
    sys.exit(main())
