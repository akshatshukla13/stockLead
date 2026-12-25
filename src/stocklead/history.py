"""Earlier versions of the dashboard. "New update" saves what every page shows, then asks the recorder to check all sources.

The versions have their own file, history.db, so the dashboard still cannot change what the recorder collected.
"""

import hashlib
import json
import sqlite3
import zlib
from datetime import datetime
from pathlib import Path

from stocklead.models import from_text, to_text

REQUEST = "update-request"
SCHEMA = """
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, made_at TEXT NOT NULL,
    digest TEXT NOT NULL,           -- to notice that nothing changed since the last version
    summary TEXT NOT NULL, content BLOB NOT NULL
);
"""


# --- the note from the dashboard to the recorder ------------------------------
def ask_for_update(home: Path, at: datetime) -> None:
    (home / REQUEST).write_text(to_text(at), encoding="utf-8")


def asked_at(home: Path) -> datetime | None:
    try:
        return from_text((home / REQUEST).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None  # none yet, or it is being written right now


# --- versions -----------------------------------------------------------------
class History:
    def __init__(self, path: Path, keep: int):
        self.conn = sqlite3.connect(path, timeout=15, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.keep = keep

    def close(self) -> None:
        self.conn.close()

    def add(self, at: datetime, pages: dict, summary: dict) -> tuple[int, bool]:
        """Save a version. If nothing changed since the newest one, that one is returned instead. Also says whether it is new."""
        digest = hashlib.sha256(json.dumps(_lasting(pages), sort_keys=True).encode()).hexdigest()
        newest = self.conn.execute("SELECT id, digest FROM versions ORDER BY id DESC LIMIT 1").fetchone()
        if newest and newest["digest"] == digest:
            return newest["id"], False
        with self.conn:
            packed = zlib.compress(json.dumps(pages, ensure_ascii=False).encode())
            added = self.conn.execute("INSERT INTO versions (made_at, digest, summary, content) VALUES (?,?,?,?)", (to_text(at), digest, json.dumps(summary), packed)).lastrowid
            self.conn.execute("DELETE FROM versions WHERE id <= ?", (added - self.keep,))
        return added, True

    def list(self) -> list[dict]:
        return [{"id": str(r["id"]), "made_at": r["made_at"], "summary": json.loads(r["summary"])} for r in self.conn.execute("SELECT id, made_at, summary FROM versions ORDER BY id DESC")]

    def get(self, version: int) -> dict | None:
        row = self.conn.execute("SELECT made_at, content FROM versions WHERE id=?", (version,)).fetchone()
        return {"made_at": row["made_at"], "pages": json.loads(zlib.decompress(row["content"]))} if row else None


def _lasting(pages: dict) -> dict:
    """What counts as a change: the news, prices and shares, not the time of the last check."""
    overnight = {k: v for k, v in pages["overnight"].items() if k in ("from", "sections", "ahead", "missing")}
    return {"overnight": overnight, "feed": pages["feed"], "shares": pages["shares"]["shares"], "market": pages["market"]}


def summarise(overnight: dict) -> dict:
    """The few facts shown for a version without opening it."""
    found = {"buy": [], "later": [], "wait": []}
    for section in overnight["sections"].values():
        for entry in section:
            do = (entry.get("action") or {}).get("do")
            if do:
                found["wait" if do == "skip" else do].append([entry["symbol"] or entry["name"], entry["name"]])
    collected = overnight["counts"]["collected"]
    return {**found, "from": overnight["from"], "filings": collected.get("filing", 0), "news": collected.get("news", 0)}


def changes(before: dict, after: dict) -> dict:
    """What `after` has that `before` did not. A new night starts its own list, so its counts start again."""
    same_night = before["from"] == after["from"]
    names = lambda rows, others: [name for symbol, name in rows if symbol not in {s for s, _ in others}]  # noqa: E731
    return {"new_list": not same_night, "buy": names(after["buy"], before["buy"]), "later": names(after["later"], before["later"]),
            "no_longer_buy": names(before["buy"], after["buy"]) if same_night else [],
            "filings": after["filings"] - (before["filings"] if same_night else 0), "news": after["news"] - (before["news"] if same_night else 0)}
