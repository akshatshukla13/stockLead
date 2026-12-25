"""The 24x7 part: poll every source, save what is new, read the filings that matter."""

import asyncio
import csv
import io
import logging
import time
from datetime import timedelta
from pathlib import Path

import httpx

from stocklead import documents
from stocklead.alerts import Alerts
from stocklead.config import load_patterns
from stocklead.db import Database
from stocklead.documents import DocumentError
from stocklead.health import find_problems
from stocklead.history import asked_at
from stocklead.models import from_text, utcnow
from stocklead.news_tags import NIFTY500_URL, NewsTagger
from stocklead.paper import Paper
from stocklead.phone import Phone
from stocklead.rules import TopicRules, Verdict
from stocklead.sources.base import Source
from stocklead.sources.nse import NseAnnouncements
from stocklead.sources.rss_news import RssNews, google_search_url
from stocklead.symbols import EQUITY_URL, SME_URL, SymbolBook, parse_master
from stocklead.watch import Watch, stay_awake

log = logging.getLogger("stocklead")
MAX_BACKOFF = 900
MARKET_DAYS = "market days"


def build_sources(config: dict) -> list[Source]:
    news = config["news"]
    return [NseAnnouncements(config["nse"]),
            *(RssNews(name, url, news["interval_seconds"]) for name, url in news["feeds"].items()),
            *(RssNews(name, google_search_url(words), news["search_interval_seconds"])
              for name, words in news["searches"].items())]


class Recorder:
    def __init__(self, config: dict, db: Database, client: httpx.AsyncClient, alerts: Alerts, home: Path):
        self.config = config
        self.db = db
        self.client = client
        self.alerts = alerts
        self.home, self.files = home, home / "files"
        self.patterns = load_patterns()["patterns"]
        self.watch = Watch(db, config, self.patterns, alerts, home)
        self.paper = Paper(db, config, self.watch.reviewer)
        self.sources = build_sources(config)
        self.rules = TopicRules(config["topics"])
        self._load_names()
        self.pair_window = timedelta(minutes=config["pairing"]["window_minutes"])
        self.started = utcnow()
        self._validators: dict[str, dict[str, str]] = {}
        self._searches, self._search_turn = set(config["news"]["searches"]), asyncio.Lock()
        self._wake = {name: asyncio.Event() for name in (*(s.name for s in self.sources), MARKET_DAYS)}

    def _load_names(self) -> None:
        securities = self.db.securities()
        self.symbols = SymbolBook(securities, self.db.aliases())
        self.tagger = NewsTagger(self.config["news"]["tags"], securities, self.db.large_companies(), self.patterns)
        if securities and self.tagger.unknown_symbols:
            log.warning("config.toml names symbols NSE does not list: %s", ", ".join(self.tagger.unknown_symbols))
        self.db.retag_news(self.tagger.tag, utcnow() - timedelta(days=7))
        self.watch.reviewer.refresh_names()

    # --- polling ---------------------------------------------------------
    async def poll(self, source: Source) -> int:
        """Fetch one source once. Returns how many new items were saved."""
        began = time.monotonic()
        previous = from_text(self.db.last_good_poll(source.name))
        status = None
        try:
            response = await self.client.get(source.url, headers=self._validators.get(source.name, {}),
                                             follow_redirects=True)
            status = response.status_code
            seen_at = utcnow()
            if status == 304:
                self.db.log_poll(source.name, seen_at, True, status, 0, 0, _millis(began))
                return 0
            response.raise_for_status()
            items = source.parse(response.content)
            if not items and source.kind == "news":
                raise ValueError("feed is empty")
            interval = source.interval(seen_at)
            live = previous is not None and seen_at - previous <= timedelta(seconds=2.5 * interval)
            new = self._save(source, items, seen_at, live)
        except Exception as error:
            self.db.conn.rollback()
            self.db.log_poll(source.name, utcnow(), False, status, 0, 0, _millis(began),
                             f"{type(error).__name__}: {error}"[:300])
            raise
        self._validators[source.name] = {
            ask: response.headers[got]
            for ask, got in (("If-None-Match", "etag"), ("If-Modified-Since", "last-modified")) if got in response.headers}
        self.db.log_poll(source.name, seen_at, True, status, len(items), new, _millis(began))
        return new

    def _save(self, source: Source, items, seen_at, live: bool) -> int:
        known = self.db.known(source.name, [item.uid for item in items])
        fresh = sorted((i for i in items if i.uid not in known), key=lambda i: (i.published_at is None, i.published_at or seen_at))
        with self.db.conn:  # all or nothing, so a crash cannot leave half a poll behind
            for item in fresh:
                if item.kind == "filing":
                    verdict = self.rules.classify(item.topic)
                    match = self.symbols.match(item.company, item.link)
                else:
                    verdict, match = Verdict("news", "news", False), None
                item_id = self.db.add_item(item, verdict, match, seen_at, live, self.pair_window)
                if item.kind == "news":
                    self.db.add_tags(item_id, self.tagger.tag(item.title))
        return len(fresh)

    def _since_check(self, name: str) -> float:
        """Seconds since a source was last checked."""
        last = from_text(self.db.last_poll(name))
        return (utcnow() - last).total_seconds() if last else float("inf")

    async def _poll_in_turn(self, source: Source) -> int:
        """Google searches go one at a time, because Google refuses a burst of them."""
        if source.name not in self._searches:
            return await self.poll(source)
        async with self._search_turn:
            try:
                return await self.poll(source)
            finally:
                await asyncio.sleep(self.config["news"]["seconds_between_searches"])

    async def poll_forever(self, source: Source) -> None:
        failures = 0
        if source.name in self._searches:  # a restart is no reason to search again early
            await self._pause(source.name, max(0, source.interval(utcnow()) - self._since_check(source.name)))
        while True:
            refused = False
            try:
                new = await self._poll_in_turn(source)
                failures = 0
                delay = source.interval(utcnow())
                if new:
                    log.info("%s: %d new", source.name, new)
            except Exception as error:
                failures += 1
                delay = min(source.interval(utcnow()) * 2 ** failures, MAX_BACKOFF)
                if refused := isinstance(error, httpx.HTTPStatusError):
                    wait = error.response.headers.get("retry-after", "")
                    delay = max(delay, min(int(wait), 3600)) if wait.isdigit() else delay
                log.warning("%s failed (%s), next try in %ds", source.name, _describe(error), delay)
            if refused:
                await asyncio.sleep(delay)  # the site said no, so not even "New update" asks it again early
                self._wake[source.name].clear()
            else:
                await self._pause(source.name, delay)

    async def _pause(self, name: str, seconds: float) -> None:
        """Wait for the next check, or less if "New update" is clicked."""
        try:
            await asyncio.wait_for(self._wake[name].wait(), seconds)
        except TimeoutError:
            pass
        self._wake[name].clear()

    # --- "New update" on the dashboard -----------------------------------
    def check_update(self) -> bool:
        """If the dashboard asked for an update, have every source checked now."""
        asked = asked_at(self.home)
        if not asked or utcnow() - asked > timedelta(minutes=2) or not self.db.add_update(asked):
            return False
        for name, event in self._wake.items():
            if name not in self._searches or self._since_check(name) > self.config["news"]["search_fresh_seconds"]:
                event.set()
        return True

    async def updates_forever(self) -> None:
        while True:
            if self.check_update():
                log.info("new update asked for: checking every source now")
            await asyncio.sleep(1)

    # --- documents -------------------------------------------------------
    async def read_document(self, row) -> None:
        settings = self.config["documents"]
        item_id = row["item_id"]
        try:
            content = await documents.download(self.client, row["link"], settings)
            if row["format"] == "xml":
                self._read_xbrl(row, content)
            else:
                await self._read_pdf(item_id, content, settings)
        except Exception as error:  # one bad filing must never stop the rest
            retry = error.retry if isinstance(error, DocumentError) else True
            if retry and row["attempts"] + 1 < settings["max_attempts"]:
                self.db.retry_document(item_id, documents.retry_time(row["attempts"] + 1), _describe(error))
            else:
                self.db.finish_document(item_id, "failed", error=_describe(error))
                log.warning("filing %s not read: %s", item_id, _describe(error))

    def _read_xbrl(self, row, content: bytes) -> None:
        try:
            fields = documents.xbrl_fields(content)
        except Exception as error:
            raise DocumentError(f"XBRL could not be read: {type(error).__name__}", retry=False) from error
        match = self.symbols.match_xbrl(documents.first(fields.get("ISIN")), documents.first(fields.get("NSESymbol")))
        if match:
            # The filing itself states its ISIN, so trust it over the name and remember it.
            self.db.set_match(row["item_id"], match)
            if row["company"]:
                self.symbols.learn(row["company"], match.security.isin)
                self.db.save_alias(row["company"], match.security.isin)
        self.db.finish_document(row["item_id"], "done", size=len(content), fields=fields)

    async def _read_pdf(self, item_id: int, content: bytes, settings: dict) -> None:
        self.files.mkdir(parents=True, exist_ok=True)
        path = self.files / f"{item_id}.pdf"
        path.write_bytes(content)
        text = await documents.pdf_text(path, settings["max_pdf_pages"])
        if documents.has_text(text):
            path.unlink()  # the text is saved, and NSE keeps the original
            self.db.finish_document(item_id, "done", size=len(content), text=text)
        else:
            self.db.finish_document(item_id, "no_text", size=len(content), path=str(path), text=text)

    async def documents_forever(self) -> None:
        while True:
            row = self.db.next_document(utcnow())
            if row:
                await self.read_document(row)
            await asyncio.sleep(self.config["documents"]["seconds_between_downloads"] if row else 5)

    # --- upkeep ----------------------------------------------------------
    async def refresh_symbols(self) -> int:
        main, sme, nifty500 = await asyncio.gather(*(self.client.get(u) for u in (EQUITY_URL, SME_URL, NIFTY500_URL)))
        securities = []
        for response in (main, sme):
            response.raise_for_status()
            securities += parse_master(response.content.decode("utf-8-sig", "replace"))
        if len(securities) < 1000:
            raise ValueError(f"symbol list looks incomplete ({len(securities)} rows)")
        nifty500.raise_for_status()
        rows = csv.DictReader(io.StringIO(nifty500.content.decode("utf-8-sig", "replace")))
        self.db.save_securities(securities)
        self.db.save_large_companies([row["Symbol"].strip() for row in rows])
        self._load_names()
        return len(securities)

    async def upkeep_forever(self) -> None:
        while True:
            try:
                log.info("symbol list: %d companies", await self.refresh_symbols())
                delay = 24 * 3600
            except Exception as error:
                log.warning("symbol list not refreshed (%s), using the saved one", _describe(error))
                delay = 1800
            documents.prune_files(self.files, self.config["documents"]["keep_files_days"])
            await asyncio.sleep(delay)

    async def check_health(self) -> None:
        current = find_problems(self.db, self.sources, self.config["health"], utcnow(), self.started, self.watch.calendar)
        for key, message in current.items():
            if self.db.open_problem(key, message):
                await self.alerts.send(message)
        for row in self.db.conn.execute("SELECT key, message FROM problems").fetchall():
            if row["key"] not in current and self.db.close_problem(row["key"]):
                await self.alerts.send(f"fixed: {row['message']}")

    async def health_forever(self) -> None:
        awake = None
        while True:
            if (now_awake := stay_awake(self.config["recorder"]["keep_awake"])) != awake:
                awake = now_awake
                log.info("keeping the computer awake: %s", "yes" if awake else "no (turned off, or running on battery)")
            await asyncio.sleep(60)
            await self.check_health()

    async def watch_forever(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self.watch.check(utcnow())
            if added := self.paper.note_news(utcnow()):
                log.info("%d new paper trades", added)

    async def market_forever(self) -> None:
        while True:
            for name, job in ((MARKET_DAYS, self.watch.refresh_market), ("paper trades", self.paper.refresh)):
                try:
                    if saved := await job(self.client, utcnow()):
                        log.info("%s: %d updated", name, saved)
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    log.warning("%s not refreshed: %s", name, _describe(error))
            self.db.finish_market_update(utcnow())
            await self._pause(MARKET_DAYS, 300 if self.watch.calendar.in_session(utcnow()) else 900)

    async def phone_forever(self) -> None:
        """Answer what you send to the Telegram bot."""
        phone = Phone(self.home, self.config, self.patterns, self.alerts, self.client)
        try:
            await phone.listen_forever()
        finally:
            phone.close()

    # --- running ---------------------------------------------------------
    async def run(self) -> None:
        if not len(self.symbols):
            try:
                await self.refresh_symbols()  # first run: company matching needs this before any filing is saved
            except Exception as error:
                log.warning("starting without a symbol list: %s", _describe(error))
        self.db.queue_documents(utcnow() - timedelta(days=3))
        async with asyncio.TaskGroup() as group:
            for source in self.sources:
                group.create_task(self._keep_alive(source.name, lambda s=source: self.poll_forever(s)))
            group.create_task(self._keep_alive("documents", self.documents_forever))
            group.create_task(self._keep_alive("upkeep", self.upkeep_forever))
            group.create_task(self._keep_alive("health", self.health_forever))
            group.create_task(self._keep_alive("alerts", self.watch_forever))
            group.create_task(self._keep_alive(MARKET_DAYS, self.market_forever))
            group.create_task(self._keep_alive("updates", self.updates_forever))
            group.create_task(self._keep_alive("Telegram answers", self.phone_forever))

    async def _keep_alive(self, name: str, job) -> None:
        """Restart a job that crashes, so one fault never stops the others."""
        delay = 30
        while True:
            began = time.monotonic()
            try:
                await job()
            except Exception:
                if time.monotonic() - began > 3600:
                    delay = 30  # it ran well for a while, so treat this as a new fault
                log.exception("%s stopped unexpectedly, restarting in %ds", name, delay)
                if delay == 30:
                    await self.alerts.send(f"{name} crashed and is restarting. See the log.")
                await asyncio.sleep(delay)
                delay = min(delay * 2, MAX_BACKOFF)


def _millis(began: float) -> int:
    return round((time.monotonic() - began) * 1000)


def _describe(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    return f"{type(error).__name__}: {error}"[:200]
