"""Paper trades: would we have gained or lost by buying on the news? No order is ever placed.

The rules were written before the first trade, in docs/paper-trading-plan.md. Do not change them once results come in.
"""

import json
import logging
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import httpx

from stocklead.actions import BUY, LATER
from stocklead.db import Database
from stocklead.market import CLOSES, MARKET, OPENS, Calendar, Minute, fetch_days, fetch_minutes, index_key, share_key
from stocklead.models import IST, from_text, to_text
from stocklead.review import Development, Reviewer

log = logging.getLogger("stocklead")
NEEDED_TRADES, NEEDED_DAYS = 100, 20
LAST_BUY = time(15, 0)  # later than this there is no time left to sell the same day
FIND_WITHIN = timedelta(minutes=5)  # a share that does not trade this soon could not have been bought
GIVE_UP = timedelta(days=10)


@dataclass(frozen=True)
class Plan:
    delays: tuple[int, ...]  # buying times, in minutes after the first one
    days: tuple[int, ...]    # selling times: the close of this trading day, where 1 is the day of buying


# The first delay with the first day is the main result. The others are for information.
PLANS = {"open": Plan((0, 15, 60), (1, 3, 5)), "news": Plan((0, 15, 60), (1, 3, 5)), "later": Plan((0,), (20,))}


class Paper:
    """The recorder's part: choose the trades before their prices exist, then fetch the prices."""

    def __init__(self, db: Database, config: dict, reviewer: Reviewer):
        self.db, self.reviewer, self.rules = db, reviewer, config["paper"]
        self.ready_at = time.fromisoformat(config["overnight"]["ready_at"])
        self._planned: set[str] = set()

    # --- choosing ------------------------------------------------------------
    def plan_lists(self) -> int:
        """Take every "potential buy" and "buy later" from the saved 8:30 lists, exactly as they were saved."""
        added = 0
        for day, made_at, content in self.db.overnight_since(10, self._planned):
            self._planned.add(day)
            opens = datetime.combine(date.fromisoformat(day), OPENS, IST)
            if made_at >= opens:
                continue  # a list made after the open could already know the result
            for entry in (e for section in content["sections"].values() for e in section):
                action = entry["action"] or {}
                kind = {BUY: "open", LATER: "later"}.get(action.get("do"))
                if not kind or not entry["symbol"] or kind == "open" and action["when"] != "open":
                    continue
                told = next(d for d in entry["developments"] if (d["action"] or {}).get("do") == action["do"])
                buy_from = opens if kind == "open" else datetime.combine(date.fromisoformat(action["again"]), OPENS, IST)
                added += self._add(kind, day, entry["symbol"], told, made_at, buy_from)
        return added

    def note_news(self, now: datetime) -> int:
        """Good news during market hours: buy it on paper from the next full minute."""
        local, calendar = now.astimezone(IST), self._calendar()
        if not calendar.in_session(now) or local.time() >= LAST_BUY:
            return 0
        listed, today = datetime.combine(local.date(), self.ready_at, IST), local.date().isoformat()
        taken = {t["symbol"] for t in self.db.paper_trades() if t["day"] == today and t["kind"] != "later"}
        recent, added = self.reviewer.recent(now), 0
        for view in recent:
            if view.kind != "filing" or view.at < listed or view.mark != "good" or view.routine or view.waiting or not view.symbols or view.symbols[0] in taken:
                continue
            told = self.reviewer.describe(Development([view]), [view], now, now)
            action = self.reviewer.confirm_buy(told["action"], view, recent, now)
            if action and action["do"] == BUY and action["when"] == "now":
                taken.add(view.symbols[0])
                added += self._add("news", today, view.symbols[0], told, now, (now + timedelta(minutes=1)).replace(second=0, microsecond=0))
        return added

    def _add(self, kind: str, day: str, symbol: str, told: dict, decided_at: datetime, buy_from: datetime, practice: bool = False) -> bool:
        security = next((s for s in self.db.securities() if s.symbol == symbol), None)
        if not security:
            return False
        result = {} if security.series == "EQ" else {"left_out": "Not a normal share: it is on the small-company or restricted list."}
        first = told["reports"][0]
        link = next((r["link"] for r in told["reports"] if r["title"] == told["title"]), first["link"])
        return self.db.add_paper_trade(kind=kind, day=day, symbol=symbol, name=security.name, isin=security.isin, news_at=first["at"], decided_at=to_text(decided_at), buy_from=to_text(buy_from),
                                       title=told["title"], link=link, label=told["label"], amount=told["amount"], practice=int(practice), result=json.dumps(result))

    # --- prices --------------------------------------------------------------
    async def refresh(self, client: httpx.AsyncClient, now: datetime) -> int:
        """Fetch what is missing for every unfinished trade. Prices missed today can be fetched on a later day."""
        self.plan_lists()
        calendar, today, changed = self._calendar(), now.astimezone(IST).date(), 0
        self._index_days = dict(self.db.index_days().get(MARKET, []))
        self._index_minutes: dict[date, list[Minute]] = {}
        for trade in self.db.paper_trades(unfinished=True):
            if from_text(trade["buy_from"]).astimezone(IST).date() > today:
                continue
            try:
                result, done = await self._work_out(client, trade, now, calendar)
            except (httpx.HTTPError, KeyError, ValueError) as error:
                log.warning("no prices for %s yet: %s", trade["symbol"], type(error).__name__)
                continue
            if done or result != trade["result"]:
                self.db.save_paper_result(trade["id"], result, done)
                changed += 1
        await self._check_sizes(client, now, calendar)
        return changed

    async def _work_out(self, client, trade: dict, now: datetime, calendar: Calendar) -> tuple[dict, bool]:
        plan, result, today = PLANS[trade["kind"]], json.loads(json.dumps(trade["result"])), now.astimezone(IST).date()
        buy_from, key = from_text(trade["buy_from"]).astimezone(IST), share_key(trade["isin"])
        if trade["kind"] == "later" and not calendar.is_open_day(buy_from.date()):
            buy_from = calendar.next_open(buy_from)  # a holiday that was not known when the date was set
            self.db.move_paper_trade(trade["id"], buy_from)
            if buy_from.date() > today:
                return result, False
        day = buy_from.date()
        if "before" not in result:
            rows = await fetch_days(client, key, day - timedelta(days=45), day - timedelta(days=1))
            previous = calendar.last_close(datetime.combine(day, OPENS, IST)).date().isoformat()
            if rows and (rows[-1][0] >= previous or today > day):
                result |= {"before": rows[-1][1], "traded": _traded(rows)}
                if result["traded"] < self.rules["least_traded_crore"] * 1e7:
                    result.setdefault("left_out", f"Too little trading: about ₹{result['traded'] / 1e7:.1f} crore a day. The rule is ₹{self.rules['least_traded_crore']} crore.")
        if "before" in result and not result.get("closed") and now >= buy_from:
            minutes = await fetch_minutes(client, key, day, today)
            if day not in self._index_minutes:
                self._index_minutes[day] = await fetch_minutes(client, index_key(MARKET), day, today)
            if minutes and self._index_minutes[day]:
                self._read_day(plan, result, buy_from, minutes, self._index_minutes[day], now)
        bought = any("price" in b for b in result.get("buys", {}).values())
        for number in (n for n in plan.days if n > 1 and bought and str(n) not in result.setdefault("sells", {})):
            sold_on = _trading_day(calendar, day, number)
            if sold_on < today and sold_on.isoformat() in self._index_days and (rows := await fetch_days(client, key, sold_on, sold_on)):
                result["sells"][str(number)] = {"at": to_text(datetime.combine(sold_on, CLOSES, IST)), "price": rows[0][1], "index": self._index_days[sold_on.isoformat()]}
        whole = bool(result.get("closed")) and (not bought or all(str(n) in result["sells"] for n in plan.days))
        return result, whole or today > _trading_day(calendar, day, plan.days[-1]) + GIVE_UP

    def _read_day(self, plan: Plan, result: dict, buy_from: datetime, minutes: list[Minute], index: list[Minute], now: datetime) -> None:
        """Buying prices, and the last price of the buying day (which is the selling price once the market has closed)."""
        closed = now >= datetime.combine(buy_from.date(), CLOSES, IST) + timedelta(minutes=5)
        buys = result.setdefault("buys", {})
        for delay in (d for d in plan.delays if str(d) not in buys):
            due = buy_from + timedelta(minutes=delay)
            if due.time() >= LAST_BUY:
                buys[str(delay)] = {"skip": "Too close to the market close"}
                continue
            found = next((m for m in minutes if due <= m.at < due + FIND_WITHIN and m.volume > 0), None)
            if found is None:
                if closed or now > due + 3 * FIND_WITHIN:
                    buys[str(delay)] = {"skip": "Nobody traded the share at that time"}
            elif (up := found.open / result["before"] - 1) > self.rules["skip_above_percent"] / 100:
                buys[str(delay)] = {"skip": f"Already up {up * 100:.1f}%", "at": to_text(found.at), "seen": found.open, "index": _index_at(index, found.at)}
            else:
                buys[str(delay)] = {"at": to_text(found.at), "price": found.open, "index": _index_at(index, found.at)}
        if 1 in plan.days:
            result.setdefault("sells", {})["1"] = {"at": to_text(minutes[-1].at), "price": minutes[-1].close, "index": index[-1].close if closed else _index_at(index, minutes[-1].at, end=True)}
        if closed and len(buys) == len(plan.delays):
            result["closed"] = True

    async def _check_sizes(self, client, now: datetime, calendar: Calendar) -> None:
        """How much the coming potential buys trade, so the page can say in advance which ones the rules leave out."""
        start, end = calendar.overnight(now)
        if now >= end:
            return
        today = now.astimezone(IST).date()
        for symbol, isin in coming(self.reviewer.overnight(start, end, now, set()), self.db):
            if self.db.share_size(symbol, today) is None and (rows := await fetch_days(client, share_key(isin), today - timedelta(days=45), today)):
                self.db.save_share_size(symbol, today, _traded(rows))

    def _calendar(self) -> Calendar:
        return Calendar(set(self.db.holidays()))


def coming(overnight: dict, db: Database) -> list[tuple[str, str]]:
    """(symbol, ISIN) of the shares that would be bought at the next open."""
    wanted = [e["symbol"] for section in overnight["sections"].values() for e in section if e["symbol"] and (e["action"] or {}).get("do") == BUY and e["action"]["when"] == "open"]
    isins = {s.symbol: s.isin for s in db.securities()} if wanted else {}
    return [(s, isins[s]) for s in wanted if s in isins]


def _traded(rows: list[tuple[str, float, float]]) -> float:
    return statistics.fmean(close * volume for _, close, volume in rows[-20:])


def _trading_day(calendar: Calendar, day: date, number: int) -> date:
    opens = datetime.combine(day, OPENS, IST)
    for _ in range(number - 1):
        opens = calendar.next_open(opens)
    return opens.date()


def _index_at(index: list[Minute], at: datetime, end: bool = False) -> float:
    found = next((m for m in reversed(index) if m.at <= at), index[0])
    return found.close if end else found.open


# --- results ----------------------------------------------------------------------
def outcomes(trade: dict, costs: float) -> dict[tuple[int, int], dict]:
    """{(buying delay, selling day): what it earned}. Only the pairs with both prices."""
    result, found = trade["result"], {}
    for delay, buy in result.get("buys", {}).items():
        for number, sell in result.get("sells", {}).items():
            if "price" in buy and sell["at"] >= buy["at"]:
                before_costs, index = sell["price"] / buy["price"] - 1, sell["index"] / buy["index"] - 1
                found[int(delay), int(number)] = {"before_costs": before_costs, "own": before_costs - costs, "index": index, "beat": before_costs - costs - index,
                                                  "final": number != "1" or bool(result.get("closed"))}
    return found


def tally(trades: list[dict], kind: str, costs: float) -> dict:
    """The result of one test. Trades that the rules left out, and practice trades, are not in it."""
    plan = PLANS[kind]
    counted = [(t, outcomes(t, costs)) for t in trades if t["kind"] == kind and not t["practice"] and not t["result"].get("left_out")]
    main = [(t["day"], found[0, plan.days[0]]) for t, found in counted if found.get((0, plan.days[0]), {}).get("final")]
    mean = lambda name: statistics.fmean(o[name] for _, o in main) if main else None  # noqa: E731
    beats = sorted(o["beat"] for _, o in main)
    fair = [found for _, found in counted if all((delay, plan.days[0]) in found for delay in plan.delays)]  # bought at every time, so the times can be compared
    grid = []
    for delay in plan.delays:
        cells = [[f[delay, n]["beat"] for f in fair if f.get((delay, n), {}).get("final")] for n in plan.days]
        grid.append({"delay": delay, "cells": [{"n": len(c), "beat": statistics.fmean(c) if c else None} for c in cells]})
    summary = {"trades": len(main), "days": len({day for day, _ in main}), "own": mean("own"), "before_costs": mean("before_costs"), "index": mean("index"), "beat": mean("beat"),
               "won": sum(b > 0 for b in beats), "luck": luck(main), "without_best": statistics.fmean(beats[:-5]) if len(beats) > 5 else None, "grid": grid, "sold_on": plan.days}
    return {**summary, "verdict": verdict(summary)}


def luck(main: list[tuple[str, dict]]) -> float | None:
    """How far the average could be off by chance. Shares bought on one day move together, so each day counts as one group."""
    days = defaultdict(list)
    for day, outcome in main:
        days[day].append(outcome["beat"])
    if len(days) < 5:
        return None
    average = statistics.fmean(b for beats in days.values() for b in beats)
    return (sum(sum(b - average for b in beats) ** 2 for beats in days.values()) * len(days) / (len(days) - 1)) ** 0.5 / len(main)


def verdict(summary: dict) -> str:
    """The stop rule from the plan."""
    if summary["trades"] < NEEDED_TRADES or summary["days"] < NEEDED_DAYS:
        return "early"
    if summary["beat"] <= 0:
        return "stop"
    return "promising" if summary["beat"] > 2 * summary["luck"] and summary["without_best"] > 0 else "luck"
