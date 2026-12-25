"""Turn the measured trades into tables that can be read without knowing statistics."""

import json
from collections import defaultdict
from datetime import date

from stocklead.config import data_dir
from study import (HOLDS, INDEX, SPLIT_DAY, back_within, clean, dip_trade, matched, ordinary_dips, pop_trade, summary)


def pct(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value * 100:+.{digits}f}%"


def share(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def build(settings: dict, events: list, prices: dict, save: bool = True) -> str:
    index = prices[INDEX]
    usable = {s: p for s, p in prices.items() if s != INDEX and clean(p)}
    last_day = index.days[-1]
    by_pattern, days_by_symbol = defaultdict(list), defaultdict(list)
    for event in events:
        days_by_symbol[event.symbol].append(event.day)
        if event.symbol in usable:
            by_pattern[event.pattern].append(event)
    ordinary = [t for s, p in usable.items() for t in ordinary_dips(s, p, index, days_by_symbol[s])]
    lines = [f"Study run on {date.today()}. Prices to {last_day}. {len(usable)} companies, {len(events)} events, "
             f"{len(ordinary)} ordinary falls for comparison.",
             "Returns are over the Nifty 500, after 0.4% costs, buying at the next day's open. Range = 90% range for the average.", ""]
    saved = {}

    lines += ["BAD NEWS: buying after a fall of 3% or more", ""]
    for pattern in (p for p in settings["patterns"] if p["side"] == "dip"):
        found = by_pattern[pattern["name"]]
        trades = [t for e in found if (t := dip_trade(e, usable[e.symbol], index))]
        saved[pattern["name"]] = trades
        lines.append(f"## {pattern['name']}: {len(found)} events, {len(trades)} fell 3%+ ({share(len(trades) / len(found) if found else None)})")
        if len(trades) < 5:
            lines += ["   too few to judge", ""]
            continue
        lines.append(f"   average fall {pct(sum(t.fall for t in trades) / len(trades))}, typical worst point in the next 20 days "
                     f"{pct(sorted(t.worst for t in trades)[len(trades) // 2])}, stuck at one price all next day: {sum(t.locked for t in trades)}")
        for days in (5, 20, 60):
            normal = matched(trades, [t for t in ordinary if (last_day - t.signal).days >= days * 1.6],
                             lambda t, d=days: float(t.back_after is not None and t.back_after <= d))
            lines.append(f"   back to old price within {days:>2} days: {share(back_within(trades, days, last_day)):>4}   ordinary falls: {share(normal)}")
        lines += _returns(trades, ordinary) + [""]

    lines += ["GOOD NEWS: buying the day after the story", ""]
    for pattern in (p for p in settings["patterns"] if p["side"] == "pop"):
        found = by_pattern[pattern["name"]]
        trades = [t for e in found if (t := pop_trade(e, usable[e.symbol], index))]
        saved[pattern["name"]] = trades
        lines.append(f"## {pattern['name']}: {len(trades)} events, average move on the news day {pct(sum(t.fall for t in trades) / len(trades) if trades else None)}")
        lines += _returns(trades, None) + [""]

    text = "\n".join(lines)
    if not save:
        return text
    folder = data_dir() / "research"
    (folder / "results.txt").write_text(text, encoding="utf-8")
    (folder / "trades.json").write_text(json.dumps({name: [
        {"symbol": t.symbol, "signal": str(t.signal), "fall": round(t.fall, 4), "back_after": t.back_after, "worst": round(t.worst, 4),
         "returns": {k: round(v, 4) for k, v in t.returns.items()}} for t in trades] for name, trades in saved.items()}, indent=1), encoding="utf-8")
    return text


def _returns(trades: list, ordinary: list | None) -> list[str]:
    lines = ["   hold   trades  average  middle   wins   range of average    earlier  later" + ("   ordinary falls" if ordinary else "")]
    for hold in HOLDS:
        whole = summary(trades, hold)
        if not whole:
            continue
        early = summary([t for t in trades if t.signal < SPLIT_DAY], hold)
        late = summary([t for t in trades if t.signal >= SPLIT_DAY], hold)
        normal = matched([t for t in trades if hold in t.returns], ordinary, lambda t: t.returns.get(hold)) if ordinary else None
        lines.append(f"   {hold:>2}d   {whole['n']:>5}   {pct(whole['mean']):>6}  {pct(whole['median']):>6}   {share(whole['wins']):>4}   "
                     f"{pct(whole['low']):>6} to {pct(whole['high']):>6}    {pct(early and early['mean']):>6}  {pct(late and late['mean']):>6}"
                     + (f"   {pct(normal):>6}" if ordinary else ""))
    return lines
