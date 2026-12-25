"""Small builders for tests: companies, filings and headlines."""

import itertools
from datetime import datetime, timedelta

from stocklead.config import load_patterns
from stocklead.models import IST, Item
from stocklead.news_tags import NewsTagger
from stocklead.rules import TopicRules
from stocklead.symbols import Match, Security

PATTERNS = load_patterns()["patterns"]
NAMES = {"CSBBANK": "CSB Bank Limited", "AGIIL": "AGI Infra Limited", "MOTISONS": "Motisons Jewellers Limited", "BONDADA": "Bondada Engineering Limited",
         "NTPC": "NTPC Limited", "PACEDIGITK": "Pace Digitek Limited", "INFY": "Infosys Limited", "POLICYBZR": "PB Fintech Limited",
         "KEC": "KEC International Limited", "ADANIENT": "Adani Enterprises Limited", "ADANIPOWER": "Adani Power Limited", "ULTRACEMCO": "UltraTech Cement Limited"}
SECURITIES = [Security(symbol, name, "EQ", f"INE{at:09d}") for at, (symbol, name) in enumerate(NAMES.items())]
LARGE = ["CSBBANK", "NTPC", "INFY", "KEC", "ADANIENT", "ADANIPOWER", "ULTRACEMCO", "POLICYBZR"]
LAW = "Regulation 30 of the SEBI (Listing Obligations and Disclosure Requirements) Regulations, 2015"
_ids = itertools.count()


def ist(day: int, hour: int, minute: int = 0, month: int = 12, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=IST)


def setup_names(db) -> None:
    db.save_securities(SECURITIES)
    db.save_large_companies(LARGE)


def filing(db, config, symbol, topic, at, text=None, fields=None, live=True, status=None, body="", seen=None) -> int:
    n = next(_ids)
    security = next(s for s in SECURITIES if s.symbol == symbol)
    kind = "xml" if fields else "pdf"
    item = Item("nse", "filing", f"f{n}", security.name, body, f"https://nsearchives.nseindia.com/corporate/{n}.{kind}", at, security.name, topic)
    item_id = db.add_item(item, TopicRules(config["topics"]).classify(topic), Match(security, "name"), seen or at, live, timedelta(days=1))
    if status != "pending":
        db.finish_document(item_id, status or "done", text=text, fields=fields)
    db.conn.commit()
    return item_id


def story(db, config, title, at, source="google_raids", live=True, seen=None) -> int:
    n = next(_ids)
    tagger = NewsTagger(config["news"]["tags"], SECURITIES, set(LARGE), PATTERNS)
    item = Item(source, "news", f"n{n}", title, "", f"https://news.example/{n}", at)
    from stocklead.rules import Verdict
    item_id = db.add_item(item, Verdict("news", "news", False), None, seen or at, live, timedelta(days=1))
    db.add_tags(item_id, tagger.tag(title))
    db.conn.commit()
    return item_id
