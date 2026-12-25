"""A web page for this PC only. It reads the recorder's data and cannot change it. It saves only "My shares" and earlier versions of its own pages."""

import json
import logging
import sys
import threading
import webbrowser
from datetime import date, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from math import ceil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from stocklead.actions import BUY
from stocklead.db import Database
from stocklead.history import History, ask_for_update, asked_at, changes, summarise
from stocklead.market import MARKET, Calendar, daily_moves, panic_days
from stocklead.models import IST, from_text, to_text, utcnow
from stocklead.news_tags import same_story_key
from stocklead.paper import NEEDED_DAYS, NEEDED_TRADES, PLANS, outcomes, tally
from stocklead.report import source_health
from stocklead.review import Development, Reviewer, View
from stocklead.shares import load_shares, save_shares

log = logging.getLogger("stocklead.dashboard")
WEB = Path(__file__).parent / "web"
PAGES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"), "/icon.svg": ("icon.svg", "image/svg+xml")}
MAX_FEED, MAX_FEED_SAVED = 200, 1000
UPDATE_LIMIT = timedelta(seconds=60)  # after this long an update ends without the sources that have not answered


class BadRequest(Exception):
    pass


class Dashboard:
    """Answers the page's questions. One question at a time, so the single database connection is safe to share."""

    def __init__(self, home: Path, config: dict, patterns: list[dict], clock=utcnow):
        self.home, self.config, self.now = home, config, clock
        self.db = Database(home / "stocklead.db", read_only=True)
        self.reviewer = Reviewer(self.db, config, patterns)
        self.history = History(home / "history.db", config["dashboard"]["versions_kept"])
        self._mornings: dict[str, dict] = {}  # summaries of the 8:30 lists, which never change
        self.lock = threading.Lock()
        self._names_loaded = clock()

    def close(self) -> None:
        self.db.close()
        self.history.close()

    # --- pages ---------------------------------------------------------------
    def overnight(self, query: dict) -> dict:
        shares, now = set(load_shares(self.home)), self.now()
        start, end = self._calendar().overnight(now)
        content = self.reviewer.overnight(start, end, now, shares, datetime.strptime(self.config["overnight"]["ready_at"], "%H:%M").time())
        for entry in (e for section in content["sections"].values() for e in section if (e["action"] or {}).get("do") == BUY):
            traded = self.db.share_size(entry["symbol"], now.astimezone(IST).date() - timedelta(days=7))
            entry["thin"] = traded if traded is not None and traded < self.config["paper"]["least_traded_crore"] * 1e7 else None
        return content

    def status(self, query: dict) -> dict:
        """Shown on every page: the recorder, the market's hours, and whether a share you own has bad news."""
        now, calendar, mine = self.now(), self._calendar(), load_shares(self.home)
        return {"recorder": self._recorder(now), "mine": mine, "bad_shares": [s["symbol"] for s in self.shares({})["shares"] if s["bad"]] if mine else [],
                "open_now": calendar.in_session(now), "next_open": to_text(calendar.next_open(now))}

    def feed(self, query: dict, limit: int = MAX_FEED) -> dict:
        days = min(max(int(query.get("days") or 1), 1), 7)
        now = self.now()
        start = datetime.combine(now.astimezone(IST).date() - timedelta(days=days - 1), datetime.min.time(), IST)
        views = self.reviewer.views(start, now + timedelta(minutes=10))
        filings = {}
        for view in views:
            if view.kind == "filing" and view.event and view.symbols:
                filings.setdefault((view.symbols[0], view.event), []).append(view)
        stories: dict[str, dict] = {}
        recent = self.reviewer.recent(now)
        for view in (v for v in reversed(views) if self._wanted(v, query)):
            key = same_story_key(view.title) if view.kind == "news" else f"{view.symbols}{view.event}{view.title.lower()}"
            if key in stories:
                stories[key]["times"] += 1
            else:
                evidence = [f for symbol in view.symbols for f in filings.get((symbol, view.event), [])]
                stories[key] = self._row(view, evidence, recent, now)
        rows = list(stories.values())
        return {"total": len(rows), "items": rows[:limit]}

    def _wanted(self, view: View, query: dict) -> bool:
        if view.routine and not query.get("routine"):
            return False
        if query.get("kind") and view.kind != query["kind"]:
            return False
        if query.get("group") and query["group"] not in view.groups and not set(self.reviewer.members(query["group"])) & set(view.mentions):
            return False
        if query.get("theme") and query["theme"] not in view.themes:
            return False
        if query.get("event") and query["event"] not in (view.event, view.mark):
            return False
        if company := (query.get("company") or "").strip().lower():
            names = [view.company, *view.mentions, *(self.reviewer.names.get(s, "") for s in view.mentions)]
            return any(company in name.lower() for name in names)
        return True

    def _row(self, view: View, evidence: list[View], recent: list[View], now: datetime) -> dict:
        pattern = self.reviewer.patterns.get(view.event) if view.event else None
        told = self.reviewer.describe(Development([view]), evidence, now, now)
        return {"at": to_text(view.at), "seen": to_text(view.seen), "kind": view.kind, "publisher": view.publisher, "title": view.title, "link": view.link,
                "topic": view.topic, "companies": [{"symbol": s, "name": self.reviewer.names.get(s, s)} for s in view.mentions], "company": view.company,
                "groups": view.groups, "themes": view.themes, "event": view.event, "label": pattern["label"] if pattern else None,
                "history": pattern["history"] if pattern else None, "warn": bool(pattern and pattern.get("warn")), "mark": view.mark, "moved": view.moved,
                "amount": view.amount, "times": 1, "standing": told["standing"] if view.event else None, "action": self.reviewer.confirm_buy(told["action"], view, recent, now) if view.symbols else None}

    def shares(self, query: dict) -> dict:
        now, mine = self.now(), load_shares(self.home)
        first = (self._first_poll() or now).astimezone(IST).replace(hour=0, minute=0, second=0)  # NSE's feed holds the whole day
        start = max(self._calendar().last_close(now) - timedelta(days=6), first)  # never claim more than was recorded
        views = [v for v in self.reviewer.views(start, now + timedelta(minutes=10)) if not v.routine] if mine else []
        rows = []
        for symbol in mine:
            own = [v for v in views if symbol in v.symbols]
            parts = [self.reviewer.describe(d, own, now, now) for d in self.reviewer.developments(own)]
            parts.sort(key=lambda d: d["reports"][-1]["at"], reverse=True)
            rows.append({"symbol": symbol, "name": self.reviewer.names.get(symbol, symbol), "bad": [d for d in parts if d["section"] in ("warnings", "bad")],
                         "rest": [d for d in parts if d["section"] not in ("warnings", "bad")]})
        rows.sort(key=lambda r: (not r["bad"], r["symbol"]))
        return {"shares": rows, "since": to_text(start)}

    def add_share(self, body: dict) -> dict:
        symbol = str(body.get("symbol", "")).strip().upper()
        if symbol not in self.reviewer.names:
            raise BadRequest(f"NSE does not list a share called {symbol[:20]!r}. Pick one from the suggestions.")
        mine = load_shares(self.home)
        if len(mine) >= 200:
            raise BadRequest("the list is full (200 shares)")
        save_shares(self.home, [*mine, symbol])
        return self.shares({})

    def remove_share(self, body: dict) -> dict:
        save_shares(self.home, [s for s in load_shares(self.home) if s != body.get("symbol")])
        return self.shares({})

    def companies(self, query: dict) -> dict:
        """Suggestions while typing a company name."""
        text = query.get("q", "").strip().lower()
        if len(text) < 2:
            return {"companies": []}
        hits = [(not s.lower().startswith(text), not n.lower().startswith(text), s not in self.reviewer.large, s, n)
                for s, n in self.reviewer.names.items() if text in s.lower() or text in n.lower()]
        return {"companies": [{"symbol": h[3], "name": h[4]} for h in sorted(hits)[:12]]}

    def health(self, query: dict) -> dict:
        now = self.now()
        start = now - timedelta(hours=24)
        problems = {r["key"]: r["message"] for r in self.db.conn.execute("SELECT key, message FROM problems")}
        sources = source_health(self.db, start, now + timedelta(minutes=1))
        for source in sources:
            source["problem"] = next((m for k, m in problems.items() if k.partition(":")[2] == source["source"]), None)
        sources.sort(key=lambda s: (s["source"] != "nse", s["problem"] is None, s["source"]))
        documents = {f"{r['status']}": r["n"] for r in self.db.conn.execute(
            "SELECT d.status, COUNT(*) n FROM documents d JOIN items i ON i.id=d.item_id WHERE i.published_at >= ? GROUP BY 1", (to_text(start),))}
        days = self.reviewer.missing_days(max(now - timedelta(days=6), self._first_poll() or now), now)
        return {"recorder": self._recorder(now), "sources": sources, "problems": list(problems.values()), "documents": documents, "missing": days}

    def market(self, query: dict) -> dict:
        settings, index_days = self.config["market"], self.db.index_days()
        moves = daily_moves(index_days.get(MARKET, []))
        panics = panic_days(index_days, settings["panic_fall_percent"] / 100, settings["sector_fall_percent"] / 100)
        latest, closes = moves[-1][0] if moves else None, index_days.get(MARKET, [])
        sectors = sorted(({"name": name, "change": dict(daily_moves(rows)).get(latest)} for name, rows in index_days.items() if name != MARKET),
                         key=lambda s: (s["change"] is None, s["change"]))
        today = self.now().astimezone(IST)
        holidays = [{"day": day.isoformat(), "name": name} for day, name in sorted(self.db.holidays().items()) if day >= today.date()]
        return {"latest": latest, "closes": closes, "change": moves[-1][1] if moves else None, "sectors": sectors, "panics": panics[:40], "days": len(moves), "first": moves[0][0] if moves else None,
                "market_fall": settings["panic_fall_percent"], "sector_fall": settings["sector_fall_percent"], "holidays": holidays,
                "next_open": to_text(self._calendar().next_open(today)), "open_now": self._calendar().in_session(today)}

    def paper(self, query: dict) -> dict:
        """Paper trades: what buying on the news would have earned. Not part of the saved versions."""
        now, rules = self.now(), self.config["paper"]
        trades, costs = self.db.paper_trades(), rules["costs_percent"] / 100
        shown = ("kind", "day", "symbol", "name", "news_at", "decided_at", "buy_from", "title", "link", "label", "amount", "practice")
        rows = [{**{name: t[name] for name in shown}, "left_out": t["result"].get("left_out"), "closed": bool(t["result"].get("closed")),
                 "buys": [{"delay": d, **t["result"].get("buys", {}).get(str(d), {})} for d in PLANS[t["kind"]].delays],
                 "sells": [{"day": n, **t["result"].get("sells", {}).get(str(n), {})} for n in PLANS[t["kind"]].days],
                 "outcomes": [{"delay": d, "day": n, **o} for (d, n), o in outcomes(t, costs).items()]} for t in trades]
        coming, end = [], self._calendar().overnight(now)[1]
        if now < end and not any(t["kind"] == "open" and t["day"] == end.astimezone(IST).date().isoformat() for t in trades):
            for entry in (e for section in self.overnight({})["sections"].values() for e in section):
                if entry["symbol"] and (entry["action"] or {}).get("do") == BUY and entry["action"]["when"] == "open":
                    told = next(d for d in entry["developments"] if (d["action"] or {}).get("do") == BUY)
                    coming.append({"symbol": entry["symbol"], "name": entry["name"], "title": told["title"], "link": told["reports"][0]["link"], "news_at": told["reports"][0]["at"],
                                   "label": told["label"], "amount": told["amount"], "thin": entry["thin"]})
        return {"tests": {kind: tally(trades, kind, costs) for kind in PLANS}, "trades": rows, "coming": coming, "next_open": to_text(end) if now < end else None,
                "rules": rules, "needed": [NEEDED_TRADES, NEEDED_DAYS]}

    def options(self, query: dict) -> dict:
        return {"events": [{"name": p["name"], "label": p["label"], "warn": bool(p.get("warn")), "side": p["side"], "history": p["history"]} for p in self.reviewer.patterns.values()],
                "groups": self.reviewer.group_names(), "themes": [t["name"] for t in self.config["news"]["tags"]["themes"]]}

    # --- "New update" and earlier versions ---------------------------------------
    def start_update(self, body: dict) -> dict:
        """Save what every page shows now, then ask the recorder to check every source."""
        now, wait = self.now(), timedelta(seconds=self.config["dashboard"]["seconds_between_updates"])
        if not self._recorder(now)["running"]:
            raise BadRequest("The recorder is stopped, so there is nothing new to fetch. Double-click start-recorder.cmd, then try again.")
        last = asked_at(self.home)
        if last and timedelta(0) <= now - last < wait:
            raise BadRequest(f"You updated a moment ago. Try again in {ceil((wait - (now - last)).total_seconds())} seconds.")
        pages = {"overnight": self.overnight({}), "feed": self.feed({}, MAX_FEED_SAVED), "shares": self.shares({}), "market": self.market({}), "health": self.health({}), "status": self.status({})}
        version, added = self.history.add(now, pages, summarise(pages["overnight"]))
        ask_for_update(self.home, now)
        return {"asked": to_text(now), "version": str(version), "added": added}

    def update_progress(self, query: dict) -> dict:
        """How far the last update is, and what it brought once it is done."""
        now, asked = self.now(), asked_at(self.home)
        if not asked:
            raise BadRequest("no update was asked for")
        news, waiting, failed = self.config["news"], [], []
        fresh = asked - timedelta(seconds=news["search_fresh_seconds"])
        names = ["nse", *news["feeds"], *news["searches"]]
        for name in names:
            row = self.db.conn.execute("SELECT at, ok, http_status FROM polls WHERE source=? ORDER BY id DESC LIMIT 1", (name,)).fetchone()
            old = not row or row["at"] < to_text(fresh if name in news["searches"] else asked)
            if old and not (row and not row["ok"] and (row["http_status"] or 0) >= 400):
                waiting.append(name)
            elif not row["ok"]:
                failed.append(name)  # it did not answer now, or it refused before and is left alone for a while
        seen = self.db.conn.execute("SELECT market_at FROM updates WHERE asked_at=?", (to_text(asked),)).fetchone()
        reading = self.db.conn.execute("SELECT COUNT(*) FROM documents WHERE status='pending' AND (next_try_at IS NULL OR next_try_at <= ?)", (to_text(now),)).fetchone()[0]
        done = now - asked > UPDATE_LIMIT or bool(seen and seen["market_at"] and not waiting and not reading)
        progress = {"asked": to_text(asked), "seen": bool(seen), "sources": len(names), "waiting": waiting, "failed": failed, "reading": reading, "done": done}
        if done and (versions := self.history.list()):
            progress |= {"changes": changes(versions[0]["summary"], summarise(self.overnight({}))), "version": versions[0]["id"]}
        return progress

    def versions(self, query: dict) -> dict:
        """Every earlier version, newest first: one per "New update", and the list saved each trading morning."""
        found = [{**v, "kind": "update"} for v in self.history.list()]
        for row in self.db.conn.execute("SELECT day, made_at FROM overnight_lists ORDER BY day DESC LIMIT 100"):
            if row["day"] not in self._mornings:
                self._mornings[row["day"]] = summarise(self.db.saved_overnight(date.fromisoformat(row["day"])))
            found.append({"id": row["day"], "made_at": row["made_at"], "summary": self._mornings[row["day"]], "kind": "morning"})
        found.sort(key=lambda v: v["made_at"], reverse=True)
        for newer, older in zip(found, found[1:]):
            newer["changes"] = changes(older["summary"], newer["summary"])
        return {"versions": found, "kept": self.history.keep}

    def version(self, query: dict) -> dict:
        wanted = query.get("id", "")
        order = [v["id"] for v in self.versions({})["versions"]]
        if wanted not in order:
            raise BadRequest("that version is no longer kept")
        if wanted.isdigit():
            content = {**self.history.get(int(wanted)), "kind": "update"}
        else:
            morning = self.db.saved_overnight(date.fromisoformat(wanted))
            content = {"made_at": morning["made_at"], "pages": {"overnight": morning}, "kind": "morning"}
        at = order.index(wanted)
        return {"id": wanted, **content, "newer": order[at - 1] if at else None, "older": order[at + 1] if at + 1 < len(order) else None}

    # --- shared ----------------------------------------------------------------
    def _calendar(self) -> Calendar:
        return Calendar(set(self.db.holidays()))

    def _first_poll(self) -> datetime | None:
        return from_text(self.db.conn.execute("SELECT MIN(at) FROM polls").fetchone()[0])

    def _recorder(self, now: datetime) -> dict:
        row = self.db.conn.execute("SELECT at FROM polls ORDER BY id DESC LIMIT 1").fetchone()
        last = from_text(row["at"]) if row else None
        return {"running": bool(last and now - last < timedelta(minutes=10)), "last": to_text(last)}

    def answer(self, method: str, path: str, query: dict, body: dict) -> dict:
        with self.lock:
            if self.now() - self._names_loaded > timedelta(hours=6):
                self.reviewer.refresh_names()  # NSE's company list changes now and then
                self._names_loaded = self.now()
            return ROUTES[method, path](self, query if method == "GET" else body)


ROUTES = {("GET", f"/api/{name}"): getattr(Dashboard, name) for name in ("overnight", "feed", "paper", "shares", "companies", "health", "market", "options", "status")}
ROUTES |= {("GET", "/api/history"): Dashboard.versions, ("GET", "/api/version"): Dashboard.version, ("GET", "/api/update"): Dashboard.update_progress, ("POST", "/api/update"): Dashboard.start_update}
ROUTES |= {("POST", "/api/shares"): Dashboard.add_share, ("DELETE", "/api/shares"): Dashboard.remove_share}


def make_handler(dashboard: Dashboard, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "stockLead", ""
        timeout = 30

        def _handle(self):
            # Another website open in the same browser could try to reach this page. It cannot use our address in "Host",
            # and it cannot add the "X-StockLead" header to a change without the browser asking us first.
            if self.headers.get("Host") not in allowed_hosts:
                return self._send(HTTPStatus.FORBIDDEN, {"error": "this page opens only at its own address on this PC"})
            parts = urlsplit(self.path)
            if self.command == "GET" and parts.path in PAGES:
                name, kind = PAGES[parts.path]
                return self._reply(HTTPStatus.OK, (WEB / name).read_bytes(), kind)
            if (self.command, parts.path) not in ROUTES:
                return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
            if self.command != "GET" and self.headers.get("X-StockLead") != "1":
                return self._send(HTTPStatus.FORBIDDEN, {"error": "changes must come from the dashboard page"})
            try:
                query = {key: values[0] for key, values in parse_qs(parts.query).items()}
                size = int(self.headers.get("Content-Length") or 0)
                if size > 10_000:
                    raise BadRequest("too much data")
                body = json.loads(self.rfile.read(size)) if size else {}
                if not isinstance(body, dict):
                    raise BadRequest("expected an object")
                self._send(HTTPStatus.OK, dashboard.answer(self.command, parts.path, query, body))
            except (BadRequest, ValueError) as error:
                self._send(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            except Exception:
                log.exception("%s %s failed", self.command, parts.path)
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "something went wrong, see the dashboard window"})

        do_GET = do_POST = do_DELETE = _handle

        def _send(self, status: HTTPStatus, content: dict):
            self._reply(status, json.dumps(content, ensure_ascii=False).encode(), "application/json")

        def _reply(self, status: HTTPStatus, content: bytes, kind: str):
            self.send_response(status)
            for name, value in (("Content-Type", f"{kind}; charset=utf-8"), ("Content-Length", str(len(content))), ("Cache-Control", "no-store"),
                                ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                                ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:;"
                                                            " base-uri 'none'; form-action 'none'; frame-ancestors 'none'")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *args):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = sys.platform != "win32"  # on Windows this would let two dashboards share one port


def serve(home: Path, config: dict, patterns: list[dict], port: int, open_browser: bool) -> None:
    if not (home / "stocklead.db").exists():
        raise SystemExit("There is no data yet. Start the recorder first (start-recorder.cmd).")
    dashboard = Dashboard(home, config, patterns)
    tables = {r[0] for r in dashboard.db.conn.execute("SELECT name FROM sqlite_master")}
    if not {"overnight_lists", "lead_alerts", "updates", "paper_trades"} <= tables:
        raise SystemExit("The recorder is an older version. Close it and start it again (start-recorder.cmd), then open the dashboard.")
    address = f"http://127.0.0.1:{port}"
    try:
        server = Server(("127.0.0.1", port), make_handler(dashboard, port))
    except OSError:
        if open_browser:
            webbrowser.open(address)
        raise SystemExit(f"Something is already using {address}. If it is the dashboard, it is ready in your browser.") from None
    print(f"Dashboard: {address}  (only this PC can open it). Close this window to stop it.", flush=True)
    if open_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        dashboard.close()
