"""Jobs the recorder runs on what it has saved: alerts, the 8:30 list, and market days."""

import asyncio
import ctypes
import logging
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

import httpx

from stocklead.actions import BUY, LATER, words
from stocklead.alerts import Alerts
from stocklead.db import Database
from stocklead.market import CLOSES, MARKET, OPENS, Calendar, fetch_holidays, fetch_index_days
from stocklead.models import IST
from stocklead.review import Development, Reviewer, View
from stocklead.shares import load_shares

log = logging.getLogger("stocklead")


class Watch:
    def __init__(self, db: Database, config: dict, patterns: list[dict], alerts: Alerts, home: Path):
        self.db, self.alerts, self.home = db, alerts, home
        self._max_age, self._market = timedelta(minutes=config["important"]["max_age_minutes"]), config["market"]
        self.ready_at = time.fromisoformat(config["overnight"]["ready_at"])
        self.reviewer = Reviewer(db, config, patterns)
        self.calendar = Calendar(set(db.holidays()))
        self._history_for = self._final_for = None

    # --- alerts ------------------------------------------------------------
    def find_alerts(self, now: datetime) -> list[tuple[str, View, str]]:
        """(kind, view, reason) for filings the news has not noticed, and bad news about the user's own shares."""
        oldest = now - self._max_age
        views = self.reviewer.views(now - timedelta(days=3), now + timedelta(minutes=10))
        stories = [v for v in views if v.kind == "news"]
        shares = set(load_shares(self.home))
        found = []
        for view in views:
            if view.at < oldest or view.waiting or view.routine:
                continue
            if shares & set(view.symbols) and view.mark == "bad":
                label = self.reviewer.patterns[view.event]["label"] if view.event else "bad news"
                found.append(("my_share", view, f"You own this: {label}"))
            # Older filings picked up after a restart are on the overnight list already, so they do not alert.
            elif view.live and (reason := self.reviewer.importance(view)) and not self.reviewer.reported(view, stories):
                found.append(("filing", view, reason))
        return found

    async def send_alerts(self, now: datetime) -> int:
        sent = 0
        for kind, view, reason in self.find_alerts(now):
            symbol = view.symbols[0]
            key = f"{kind}:{symbol}:{view.event or view.topic_group}:{view.at.astimezone(IST).date()}"
            if self.db.add_lead_alert(key, now, kind, view.id, symbol, view.title, reason):
                sent += 1
                told = self.reviewer.describe(Development([view]), [view] if view.kind == "filing" else [], now, now)["action"]
                action = words(self.reviewer.confirm_buy(told, view, self.reviewer.recent(now), now))
                first, source = ("Check it now", "") if kind == "my_share" else (action, " Company filing, not in our news feeds yet.")
                await self.alerts.send(f"{first}: {symbol}, {self.reviewer.names.get(symbol, view.company)}.\n{reason}. {view.title}.{source}\n{view.link}")
        return sent

    # --- the overnight list --------------------------------------------------
    async def save_morning_list(self, now: datetime) -> bool:
        """Between 8:30 and the open on a trading day, keep a copy of the list exactly as it stood."""
        local = now.astimezone(IST)
        if not self.calendar.is_open_day(local.date()) or not self.ready_at <= local.time() < OPENS or self.db.saved_overnight(local.date()):
            return False
        start, end = self.calendar.overnight(now)
        content = self.reviewer.overnight(start, end, now, set(load_shares(self.home)), self.ready_at)
        self.db.save_overnight(local.date(), now, content)
        by_action = {do: [e["symbol"] or e["name"] for section in content["sections"].values() for e in section if (e["action"] or {}).get("do") == do] for do in (BUY, LATER)}
        names = {do: f"{len(found)}" + (f" ({', '.join(found[:12])}{', and more' if len(found) > 12 else ''})" if found else "") for do, found in by_action.items()}
        await self.alerts.send(f"overnight list ready. Potential buys at market open: {names[BUY]}. Don't buy now, buy later: {names[LATER]}. Paper trades only."
                               + "".join(f" {gap}" for gap in content["missing"]))
        return True

    async def check(self, now: datetime) -> None:
        if sent := await self.send_alerts(now):
            log.info("%d new alerts", sent)
        if await self.save_morning_list(now):
            log.info("overnight list saved")

    # --- market days -----------------------------------------------------------
    async def refresh_market(self, client: httpx.AsyncClient, now: datetime) -> int:
        """Holidays and index closes. History once a day; today's figures while the market is open and once after."""
        local = now.astimezone(IST)
        today = local.date()
        names = [MARKET, *self._market["sectors"]]
        jobs = []
        if self._history_for != today:
            self.db.save_holidays(await fetch_holidays(client))
            self.calendar = Calendar(set(self.db.holidays()))
            jobs += [fetch_index_days(client, name, today, history=True) for name in names]
        if self.calendar.is_open_day(today) and local.time() >= OPENS and self._final_for != today:
            jobs += [fetch_index_days(client, name, today, history=False) for name in names]
        rows = [row for batch in await asyncio.gather(*jobs) for row in batch]
        self.db.save_index_days(rows)
        self._history_for = today
        if local.time() >= (datetime.combine(today, CLOSES) + timedelta(minutes=10)).time():
            self._final_for = today
        return len(rows)


def stay_awake(wanted: bool) -> bool:
    """Ask Windows not to sleep while recording, but only when plugged in, so a battery is never drained. The screen may turn off."""
    if sys.platform != "win32":
        return False
    status = (ctypes.c_ubyte * 12)()
    plugged_in = bool(ctypes.windll.kernel32.GetSystemPowerStatus(status)) and status[0] == 1
    awake = wanted and plugged_in
    continuous, system_required = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(continuous | (system_required if awake else 0)))
    return awake
