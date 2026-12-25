"""Market days, holidays and index moves. Uses Upstox's public pages, which need no account."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from urllib.parse import quote

import httpx

from stocklead.models import IST

UPSTOX = "https://api.upstox.com"
MARKET = "Nifty 500"
OPENS, CLOSES = time(9, 15), time(15, 30)


class Calendar:
    """Weekends and listed holidays are closed. Rare special sessions, such as Diwali evening, are not known here."""

    def __init__(self, holidays: set[date] = frozenset()):
        self._holidays = holidays

    def is_open_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self._holidays

    def in_session(self, now: datetime) -> bool:
        local = now.astimezone(IST)
        return self.is_open_day(local.date()) and OPENS <= local.time() < CLOSES

    def last_close(self, now: datetime) -> datetime:
        local = now.astimezone(IST)
        day = local.date() if local.time() >= CLOSES else local.date() - timedelta(days=1)
        while not self.is_open_day(day):
            day -= timedelta(days=1)
        return datetime.combine(day, CLOSES, IST)

    def next_open(self, now: datetime) -> datetime:
        local = now.astimezone(IST)
        day = local.date() if local.time() < OPENS else local.date() + timedelta(days=1)
        while not self.is_open_day(day):
            day += timedelta(days=1)
        return datetime.combine(day, OPENS, IST)

    def overnight(self, now: datetime) -> tuple[datetime, datetime]:
        """The last close and the open after it. During the session this stays on this morning's list."""
        start = self.last_close(now)
        return start, self.next_open(start)


async def fetch_holidays(client: httpx.AsyncClient) -> list[tuple[str, str]]:
    reply = await client.get(f"{UPSTOX}/v2/market/holidays")
    reply.raise_for_status()
    return [(h["date"], h["description"]) for h in reply.json()["data"]
            if h["holiday_type"] == "TRADING_HOLIDAY" and "NSE" in h["closed_exchanges"]]


async def fetch_index_days(client: httpx.AsyncClient, name: str, today: date, history: bool) -> list[tuple[str, str, float]]:
    """(index, day, close). `history` gives about 13 months up to yesterday; otherwise only today so far."""
    key = quote(f"NSE_INDEX|{name}", safe="")
    path = f"{key}/days/1/{today}/{today - timedelta(days=400)}" if history else f"intraday/{key}/days/1"
    reply = await client.get(f"{UPSTOX}/v3/historical-candle/{path}")
    reply.raise_for_status()
    return [(name, candle[0][:10], float(candle[4])) for candle in reply.json()["data"]["candles"]]


@dataclass(frozen=True)
class Minute:
    at: datetime
    open: float
    close: float
    volume: float


def share_key(isin: str) -> str:
    return f"NSE_EQ|{isin}"


def index_key(name: str) -> str:
    return f"NSE_INDEX|{name}"


async def _candles(client: httpx.AsyncClient, path: str) -> list[list]:
    reply = await client.get(f"{UPSTOX}/v3/historical-candle/{path}")
    reply.raise_for_status()
    return sorted(reply.json()["data"]["candles"])  # oldest first


async def fetch_minutes(client: httpx.AsyncClient, key: str, day: date, today: date) -> list[Minute]:
    """One day's prices, minute by minute. Today has its own address."""
    key = quote(key, safe="")
    candles = await _candles(client, f"intraday/{key}/minutes/1" if day == today else f"{key}/minutes/1/{day}/{day}")
    return [Minute(at, float(c[1]), float(c[4]), float(c[5])) for c in candles if (at := datetime.fromisoformat(c[0])).date() == day]


async def fetch_days(client: httpx.AsyncClient, key: str, first: date, last: date) -> list[tuple[str, float, float]]:
    """(day, close, shares traded), oldest first. Today is not in it until tomorrow."""
    return [(c[0][:10], float(c[4]), float(c[5])) for c in await _candles(client, f"{quote(key, safe='')}/days/1/{last}/{first}")]


def daily_moves(rows: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Turn (day, close) rows into (day, change from the close before)."""
    rows = sorted(rows)
    return [(day, close / before - 1) for (_, before), (day, close) in zip(rows, rows[1:]) if before]


def panic_days(index_days: dict[str, list[tuple[str, float]]], market_fall: float, sector_fall: float) -> list[dict]:
    """Days when the whole market, or one sector on a calmer day, fell hard. Newest first."""
    moves = {name: dict(daily_moves(rows)) for name, rows in index_days.items()}
    market = moves.pop(MARKET, {})
    found = []
    for day, change in market.items():
        sectors = sorted(((name, m[day]) for name, m in moves.items() if m.get(day, 0) <= -sector_fall), key=lambda s: s[1])
        if change <= -market_fall or sectors:
            found.append({"day": day, "market": change, "whole_market": change <= -market_fall, "sectors": sectors})
    return sorted(found, key=lambda f: f["day"], reverse=True)
