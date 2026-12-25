import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from stocklead.models import Item, from_text, to_text, utcnow
from stocklead.rules import Verdict
from stocklead.symbols import Match, Security, company_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    uid TEXT NOT NULL,
    kind TEXT NOT NULL,
    company TEXT, company_key TEXT, title TEXT, topic TEXT, body TEXT, link TEXT,
    published_at TEXT,
    seen_at TEXT NOT NULL,
    live INTEGER NOT NULL,          -- 1 if we were already watching when it was published
    tier TEXT NOT NULL, topic_group TEXT NOT NULL, is_update INTEGER NOT NULL,
    symbol TEXT, isin TEXT, series TEXT, match_method TEXT,
    pair_of INTEGER REFERENCES items(id),   -- the earlier copy of the same news
    UNIQUE (source, uid)
);
CREATE INDEX IF NOT EXISTS items_published ON items (published_at);
CREATE INDEX IF NOT EXISTS items_company ON items (company_key, topic_group, published_at);
CREATE TABLE IF NOT EXISTS documents (
    item_id INTEGER PRIMARY KEY REFERENCES items(id),
    format TEXT NOT NULL,           -- pdf, xml or other
    status TEXT NOT NULL,           -- pending, done, no_text, failed, unsupported
    attempts INTEGER NOT NULL DEFAULT 0,
    next_try_at TEXT, fetched_at TEXT, bytes INTEGER, path TEXT, text TEXT, fields TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS polls (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL, at TEXT NOT NULL, ok INTEGER NOT NULL,
    http_status INTEGER, items INTEGER, new_items INTEGER, millis INTEGER, error TEXT
);
CREATE INDEX IF NOT EXISTS polls_source ON polls (source, at);
CREATE TABLE IF NOT EXISTS news_tags (
    item_id INTEGER NOT NULL REFERENCES items(id),
    kind TEXT NOT NULL,             -- company, group, theme, tone or event
    value TEXT NOT NULL,
    PRIMARY KEY (item_id, kind, value)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS news_tags_value ON news_tags (kind, value);
CREATE TABLE IF NOT EXISTS large_companies (symbol TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS securities (symbol TEXT PRIMARY KEY, name TEXT, series TEXT, isin TEXT);
CREATE TABLE IF NOT EXISTS aliases (company_key TEXT PRIMARY KEY, isin TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS problems (key TEXT PRIMARY KEY, message TEXT NOT NULL, since TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS holidays (day TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS index_days (
    name TEXT NOT NULL, day TEXT NOT NULL, close REAL NOT NULL, PRIMARY KEY (name, day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS lead_alerts (
    key TEXT PRIMARY KEY,           -- company and event, so each story alerts once
    at TEXT NOT NULL,
    kind TEXT NOT NULL,             -- filing (not in the news yet) or my_share
    item_id INTEGER NOT NULL REFERENCES items(id),
    symbol TEXT, title TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS overnight_lists (
    day TEXT PRIMARY KEY,           -- the trading day it was made for
    made_at TEXT NOT NULL, content TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS updates (  -- each "New update" click that the recorder has acted on
    asked_at TEXT PRIMARY KEY, market_at TEXT
);
CREATE TABLE IF NOT EXISTS paper_trades (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,             -- open (at market open), news (right after the news) or later (after bad news)
    day TEXT NOT NULL,              -- the trading day it was chosen on
    symbol TEXT NOT NULL, name TEXT NOT NULL, isin TEXT NOT NULL,
    news_at TEXT NOT NULL, decided_at TEXT NOT NULL, buy_from TEXT NOT NULL,
    title TEXT NOT NULL, link TEXT, label TEXT, amount REAL,
    practice INTEGER NOT NULL,      -- 1 if it was worked out afterwards, so it never counts
    result TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0,
    UNIQUE (kind, day, symbol)
);
CREATE TABLE IF NOT EXISTS share_sizes (symbol TEXT PRIMARY KEY, day TEXT NOT NULL, traded REAL NOT NULL);
"""


def document_format(link: str) -> str:
    ending = link.rsplit(".", 1)[-1].lower()
    return ending if ending in ("pdf", "xml") else "other"


class Database:
    def __init__(self, path: Path | str, read_only: bool = False):
        if read_only:  # the dashboard: it can look at the recorder's data but never change it
            self.conn = sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True, timeout=15, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            return
        self.conn = sqlite3.connect(path, timeout=15)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # --- items -----------------------------------------------------------
    def known(self, source: str, uids: list[str]) -> set[str]:
        found: set[str] = set()
        for start in range(0, len(uids), 500):
            chunk = uids[start : start + 500]
            marks = ",".join("?" * len(chunk))
            rows = self.conn.execute(f"SELECT uid FROM items WHERE source=? AND uid IN ({marks})", (source, *chunk))
            found.update(row["uid"] for row in rows)
        return found

    def add_item(self, item: Item, verdict: Verdict, match: Match | None, seen_at: datetime, live: bool,
                 pair_window: timedelta) -> int:
        security = match.security if match else None
        key = company_key(item.company)
        pair = self._earlier_copy(item, key, verdict, pair_window)
        cursor = self.conn.execute(
            "INSERT INTO items (source, uid, kind, company, company_key, title, topic, body, link, published_at, seen_at,"
            " live, tier, topic_group, is_update, symbol, isin, series, match_method, pair_of)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (item.source, item.uid, item.kind, item.company, key, item.title, item.topic, item.body, item.link,
             to_text(item.published_at), to_text(seen_at), int(live), verdict.tier, verdict.group,
             int(verdict.is_update), security and security.symbol, security and security.isin,
             security and security.series, match and match.method, pair),
        )
        if item.kind == "filing" and item.link and verdict.tier != "routine":
            kind = document_format(item.link)
            self.conn.execute(
                "INSERT INTO documents (item_id, format, status) VALUES (?,?,?)",
                (cursor.lastrowid, kind, "unsupported" if kind == "other" else "pending"),
            )
        return cursor.lastrowid

    def queue_documents(self, since: datetime) -> int:
        """Fetch filings saved before their type was being read."""
        rows = self.conn.execute(
            "SELECT id, link FROM items WHERE kind='filing' AND tier != 'routine' AND link != '' AND published_at >= ?"
            " AND id NOT IN (SELECT item_id FROM documents)", (to_text(since),)).fetchall()
        kinds = [(row["id"], document_format(row["link"])) for row in rows]
        with self.conn:
            self.conn.executemany("INSERT INTO documents (item_id, format, status) VALUES (?,?,?)",
                                  [(item, kind, "unsupported" if kind == "other" else "pending") for item, kind in kinds])
        return len(rows)

    def _earlier_copy(self, item: Item, key: str, verdict: Verdict, window: timedelta) -> int | None:
        """Pair a PDF with its XBRL twin, one to one, choosing the closest earlier filing."""
        kind = document_format(item.link)
        if verdict.tier != "material" or kind == "other" or not key or not item.published_at:
            return None
        twin = "xml" if kind == "pdf" else "pdf"
        row = self.conn.execute(
            "SELECT i.id FROM items i JOIN documents d ON d.item_id = i.id"
            " WHERE i.company_key=? AND i.topic_group=? AND d.format=? AND i.pair_of IS NULL"
            " AND i.published_at BETWEEN ? AND ?"
            " AND NOT EXISTS (SELECT 1 FROM items c WHERE c.pair_of = i.id)"
            " ORDER BY i.published_at DESC LIMIT 1",
            (key, verdict.group, twin, to_text(item.published_at - window), to_text(item.published_at)),
        ).fetchone()
        return row["id"] if row else None

    def set_match(self, item_id: int, match: Match) -> None:
        s = match.security
        self.conn.execute("UPDATE items SET symbol=?, isin=?, series=?, match_method=? WHERE id=?",
                          (s.symbol, s.isin, s.series, match.method, item_id))

    # --- news tags --------------------------------------------------------
    def add_tags(self, item_id: int, tags: list[tuple[str, str]]) -> None:
        self.conn.executemany("INSERT OR IGNORE INTO news_tags VALUES (?,?,?)", [(item_id, *tag) for tag in tags])

    def retag_news(self, tag, since: datetime) -> int:
        """Apply the current tag rules to recent news, so edits to config.toml also reach saved stories."""
        with self.conn:
            rows = self.conn.execute("SELECT id, title FROM items WHERE kind='news' AND seen_at >= ?", (to_text(since),)).fetchall()
            self.conn.executemany("DELETE FROM news_tags WHERE item_id=?", [(row["id"],) for row in rows])
            for row in rows:
                self.add_tags(row["id"], tag(row["title"]))
        return len(rows)

    # --- documents -------------------------------------------------------
    def next_document(self, now: datetime) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT d.item_id, d.format, d.attempts, i.link, i.company FROM documents d JOIN items i ON i.id = d.item_id"
            " WHERE d.status='pending' AND (d.next_try_at IS NULL OR d.next_try_at <= ?)"
            " ORDER BY i.tier = 'material' DESC, i.published_at DESC LIMIT 1", (to_text(now),)
        ).fetchone()

    def finish_document(self, item_id: int, status: str, *, size: int = 0, path: str | None = None,
                        text: str | None = None, fields: dict | None = None, error: str | None = None) -> None:
        self.conn.execute(
            "UPDATE documents SET status=?, attempts=attempts+1, fetched_at=?, bytes=?, path=?, text=?, fields=?, error=?"
            " WHERE item_id=?",
            (status, to_text(utcnow()), size, path, text, json.dumps(fields) if fields else None, error, item_id))
        self.conn.commit()

    def retry_document(self, item_id: int, next_try_at: datetime, error: str) -> None:
        self.conn.execute("UPDATE documents SET attempts=attempts+1, next_try_at=?, error=? WHERE item_id=?",
                          (to_text(next_try_at), error, item_id))
        self.conn.commit()

    # --- polls and health ------------------------------------------------
    def log_poll(self, source: str, at: datetime, ok: bool, status: int | None, items: int, new: int, millis: int,
                 error: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO polls (source, at, ok, http_status, items, new_items, millis, error) VALUES (?,?,?,?,?,?,?,?)",
            (source, to_text(at), int(ok), status, items, new, millis, error))
        self.conn.commit()

    def last_good_poll(self, source: str) -> str | None:
        return self.conn.execute("SELECT MAX(at) FROM polls WHERE source=? AND ok=1", (source,)).fetchone()[0]

    def last_poll(self, source: str) -> str | None:
        return self.conn.execute("SELECT MAX(at) FROM polls WHERE source=?", (source,)).fetchone()[0]

    def newest_published(self, source: str) -> str | None:
        return self.conn.execute("SELECT MAX(published_at) FROM items WHERE source=?", (source,)).fetchone()[0]

    def open_problem(self, key: str, message: str) -> bool:
        """Record a problem. Returns True only the first time, so each one alerts once."""
        added = self.conn.execute("INSERT OR IGNORE INTO problems VALUES (?,?,?)", (key, message, to_text(utcnow())))
        self.conn.commit()
        return added.rowcount == 1

    def close_problem(self, key: str) -> bool:
        removed = self.conn.execute("DELETE FROM problems WHERE key=?", (key,))
        self.conn.commit()
        return removed.rowcount == 1

    # --- company names ---------------------------------------------------
    def save_securities(self, securities: list[Security]) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM securities")
            self.conn.executemany("INSERT OR REPLACE INTO securities VALUES (?,?,?,?)",
                                  [(s.symbol, s.name, s.series, s.isin) for s in securities])

    def securities(self) -> list[Security]:
        return [Security(**dict(r)) for r in self.conn.execute("SELECT symbol, name, series, isin FROM securities")]

    def save_large_companies(self, symbols: list[str]) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM large_companies")
            self.conn.executemany("INSERT OR IGNORE INTO large_companies VALUES (?)", [(s,) for s in symbols])

    def large_companies(self) -> set[str]:
        return {r["symbol"] for r in self.conn.execute("SELECT symbol FROM large_companies")}

    def aliases(self) -> dict[str, str]:
        return {r["company_key"]: r["isin"] for r in self.conn.execute("SELECT * FROM aliases")}

    def save_alias(self, company: str, isin: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO aliases VALUES (?,?)", (company_key(company), isin))

    # --- market days -------------------------------------------------------
    def save_holidays(self, days: list[tuple[str, str]]) -> None:
        with self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO holidays VALUES (?,?)", days)

    def holidays(self) -> dict[date, str]:
        return {date.fromisoformat(r["day"]): r["name"] for r in self.conn.execute("SELECT * FROM holidays")}

    def save_index_days(self, rows: list[tuple[str, str, float]]) -> None:
        with self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO index_days VALUES (?,?,?)", rows)

    def index_days(self) -> dict[str, list[tuple[str, float]]]:
        found: dict[str, list[tuple[str, float]]] = {}
        for row in self.conn.execute("SELECT * FROM index_days ORDER BY name, day"):
            found.setdefault(row["name"], []).append((row["day"], row["close"]))
        return found

    # --- alerts and saved lists --------------------------------------------
    def add_lead_alert(self, key: str, at: datetime, kind: str, item_id: int, symbol: str | None, title: str, reason: str) -> bool:
        """Returns True only the first time, so each story alerts once."""
        added = self.conn.execute("INSERT OR IGNORE INTO lead_alerts VALUES (?,?,?,?,?,?,?)",
                                  (key, to_text(at), kind, item_id, symbol, title, reason))
        self.conn.commit()
        return added.rowcount == 1

    def save_overnight(self, day: date, made_at: datetime, content: dict) -> None:
        self.conn.execute("INSERT OR REPLACE INTO overnight_lists VALUES (?,?,?)",
                          (day.isoformat(), to_text(made_at), json.dumps(content, ensure_ascii=False)))
        self.conn.commit()

    def overnight_since(self, days: int, known: set[str]) -> list[tuple[str, datetime, dict]]:
        """(day, when it was saved, content) of the newest saved lists that are not in `known`."""
        rows = self.conn.execute("SELECT * FROM overnight_lists ORDER BY day DESC LIMIT ?", (days,)).fetchall()
        return [(r["day"], from_text(r["made_at"]), json.loads(r["content"])) for r in rows if r["day"] not in known]

    # --- paper trades --------------------------------------------------------
    def add_paper_trade(self, **trade) -> bool:
        """Returns False if this share was already chosen for the same test on the same day."""
        with self.conn:
            names = ", ".join(trade)
            return self.conn.execute(f"INSERT OR IGNORE INTO paper_trades ({names}) VALUES ({', '.join('?' * len(trade))})", tuple(trade.values())).rowcount > 0

    def paper_trades(self, unfinished: bool = False) -> list[dict]:
        rows = self.conn.execute(f"SELECT * FROM paper_trades {'WHERE done=0' if unfinished else ''} ORDER BY buy_from DESC, id")
        return [{**dict(r), "result": json.loads(r["result"])} for r in rows]

    def save_paper_result(self, trade_id: int, result: dict, done: bool) -> None:
        with self.conn:
            self.conn.execute("UPDATE paper_trades SET result=?, done=? WHERE id=?", (json.dumps(result, ensure_ascii=False), int(done), trade_id))

    def move_paper_trade(self, trade_id: int, buy_from: datetime) -> None:
        with self.conn:
            self.conn.execute("UPDATE paper_trades SET buy_from=? WHERE id=?", (to_text(buy_from), trade_id))

    def save_share_size(self, symbol: str, day: date, traded: float) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO share_sizes VALUES (?,?,?)", (symbol, day.isoformat(), traded))

    def share_size(self, symbol: str, since: date) -> float | None:
        """Rupees traded on an average day, if checked on or after `since`."""
        row = self.conn.execute("SELECT traded FROM share_sizes WHERE symbol=? AND day >= ?", (symbol, since.isoformat())).fetchone()
        return row["traded"] if row else None

    def add_update(self, asked_at: datetime) -> bool:
        """Note that the recorder has seen this request. False if it had already."""
        with self.conn:
            return self.conn.execute("INSERT OR IGNORE INTO updates (asked_at) VALUES (?)", (to_text(asked_at),)).rowcount > 0

    def finish_market_update(self, at: datetime) -> None:
        with self.conn:
            self.conn.execute("UPDATE updates SET market_at=? WHERE market_at IS NULL", (to_text(at),))

    def saved_overnight(self, day: date) -> dict | None:
        row = self.conn.execute("SELECT content FROM overnight_lists WHERE day=?", (day.isoformat(),)).fetchone()
        return json.loads(row["content"]) if row else None
