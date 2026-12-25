"""Turn raw filings and headlines into a short list: one entry per company, repeats merged, bad news marked.

Bad news about one company is only ever a warning. Good news can be a candidate for a paper trade, see actions.py.
"""

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from stocklead.actions import BUY, LATER, SKIP, decide, look_again, timing
from stocklead.db import Database
from stocklead.filings import FilingReader, spoken_amount
from stocklead.market import Calendar
from stocklead.models import IST, clock, from_text, to_text
from stocklead.news_tags import NewsTagger, same_story_key, strip_publisher
from stocklead.symbols import company_key

SECTIONS = ("warnings", "bad", "good", "other")
PUBLISHERS = {"et_markets": "ET Markets", "cnbctv18": "CNBC TV18", "bleepingcomputer": "BleepingComputer", "businessline": "BusinessLine", "techcrunch_ai": "TechCrunch",
              "hacker_news_security": "The Hacker News", "mint_companies": "Mint", "business_standard_companies": "Business Standard"}
# How far from a news story a company's own filing still counts as being about it.
FILED_BEFORE, FILED_AFTER = timedelta(days=3), timedelta(days=5)
_RELIEF = re.compile(r"\b(favou?rable|quashed|set aside|dropped|allowed the appeal|withdrawn|disposal of|closure of|clean chit|nil penalty)\b", re.I)
_DENIED_HEADLINE = re.compile(r"\b(den(?:y|ies|ied|ying)|baseless|false|refutes?|dismiss(?:es|ed) (?:rumou?rs?|reports?))\b", re.I)
_PEOPLE = re.compile(r"resignation|cessation|change in (?:directors?|management)", re.I)
_COMMON = set("a an and are as at be by crore for from has have in india indian inr into is it its limited ltd market new of on or over per rs says share shares "
              "stock stocks that the this to today under up with worth after amid company why what here news".split())


@dataclass
class View:
    """One filing or headline, understood."""

    id: int
    kind: str
    source: str
    symbols: tuple[str, ...]  # companies it is about
    mentions: tuple[str, ...]  # every company named
    groups: tuple[str, ...]
    themes: tuple[str, ...]
    company: str
    title: str
    event: str | None
    mark: str | None  # "bad", "good" or None
    moved: str | None  # "fell" or "rose": the price had already moved when this was written
    routine: bool
    denial: bool
    amount: float | None
    at: datetime
    seen: datetime
    live: bool
    publisher: str
    link: str
    topic: str
    topic_group: str
    is_update: bool
    waiting: bool  # the document has not been read yet
    words: frozenset[str] = frozenset()


@dataclass
class Development:
    """One piece of news about a company, with every filing and story that reported it."""

    views: list[View] = field(default_factory=list)

    @property
    def event(self) -> str | None:
        return next((v.event for v in self.views if v.event), None)

    def filings(self) -> list[View]:
        return [v for v in self.views if v.kind == "filing"]

    def stories(self) -> list[View]:
        return [v for v in self.views if v.kind == "news"]


def significant_words(title: str, company: str = "") -> frozenset[str]:
    name = set(company_key(company).split())
    words = re.findall(r"[a-z0-9]+", re.sub(r"(?<=\d),(?=\d)", "", title.lower()))
    return frozenset(w.removesuffix("s") for w in words if len(w) > 2 and w not in _COMMON and w not in name)


def alike(one: frozenset[str], other: frozenset[str]) -> bool:
    shared = one & other
    if any(w.isdigit() and not w.startswith(("19", "20")) for w in shared):
        return True  # the same unusual number, such as an order value
    return len(shared) >= 2 and len(shared) / min(len(one), len(other)) >= 0.4


def informative(title: str, topic: str) -> bool:
    """False for headings such as "Press Release" and for teasers such as "Why did X fall?"."""
    same = re.sub(r"[^a-z]", "", title.lower()) in re.sub(r"[^a-z]", "", topic.lower())
    return len(title.split()) >= 4 and not same and not re.match(r"(?:why|how|what|could|can|should|is|are|will|do|does)\b", title, re.I) and not title.endswith("?")


class Reviewer:
    def __init__(self, db: Database, config: dict, patterns: list[dict]):
        self.db = db
        self._reader = FilingReader(patterns, config["overnight"]["routine_filings"])
        self._skip = re.compile("|".join(config["overnight"]["skip_headlines"]), re.I)
        self._most_companies = config["overnight"]["max_companies_in_headline"]
        self.patterns = {p["name"]: p for p in patterns}
        rank = {"warn": 0, "dip": 1, "pop": 2}
        self._rank = {p["name"]: rank["warn" if p.get("warn") else p["side"]] for p in patterns}
        self._important, self._actions = config["important"], config["actions"]
        self._paperwork = re.compile("|".join(config["actions"]["paperwork"]), re.I)
        self._calendar = Calendar()
        self._tax_floor = config["overnight"]["tax_demand_crore"] * 1e7
        self._tags, self._all_patterns = config["news"]["tags"], patterns
        self._groups = {g["name"]: g["symbols"] for g in config["news"]["tags"]["groups"]}
        self._cache: dict[tuple, View] = {}
        self.refresh_names()

    def refresh_names(self) -> None:
        securities = self.db.securities()
        self.names = {s.symbol: s.name for s in securities}
        self.large = self.db.large_companies()
        self._tagger = NewsTagger(self._tags, securities, self.large, self._all_patterns)
        self._cache.clear()

    def group_names(self) -> list[str]:
        return list(self._groups)

    def members(self, group: str) -> list[str]:
        return self._groups.get(group, [])

    # --- reading -----------------------------------------------------------
    def views(self, start: datetime, end: datetime) -> list[View]:
        """Every filing (except headings that are always routine) and headline from the period, oldest first."""
        rows = self.db.conn.execute(
            "SELECT i.id, d.status, d.fetched_at, (SELECT GROUP_CONCAT(t.kind || ':' || t.value, '|') FROM news_tags t WHERE t.item_id=i.id) AS tags"
            " FROM items i LEFT JOIN documents d ON d.item_id=i.id"
            " WHERE i.published_at >= ? AND i.published_at < ? AND i.tier != 'routine' ORDER BY i.published_at, i.id",
            (to_text(start), to_text(end))).fetchall()
        self._calendar = Calendar(set(self.db.holidays()))
        if len(self._cache) > 30_000:
            self._cache.clear()
        found = []
        for row in rows:
            key = tuple(row)
            if key not in self._cache:
                self._cache[key] = self._read(row)
            found.append(self._cache[key])
        return found

    def _read(self, key) -> View:
        row = self.db.conn.execute("SELECT i.*, d.text, d.fields FROM items i LEFT JOIN documents d ON d.item_id=i.id WHERE i.id=?", (key["id"],)).fetchone()
        return self._read_filing(row, key["status"]) if row["kind"] == "filing" else self._read_story(row, key["tags"] or "")

    def _read_filing(self, row, status: str | None) -> View:
        reading = self._reader.read(row["topic"], row["body"], row["text"], json.loads(row["fields"]) if row["fields"] else None)
        event = reading.event
        if event is None and row["topic_group"] in ("press_release", "unclassified") and not reading.routine:
            event = min(self._tagger.events(reading.summary), key=self._rank.get, default=None)  # "Secures order from ..." in a press release
        if event and self.patterns[event]["side"] == "dip" and _RELIEF.search(reading.summary):
            event = None
        mark = {None: None, "dip": "bad", "pop": "good"}[self.patterns[event]["side"] if event else None]
        return self._view(row, symbols=(row["symbol"],) if row["symbol"] else (), company=row["company"], title=reading.summary, event=event, mark=mark,
                          routine=reading.routine, denial=reading.denial, amount=reading.amount, publisher="NSE filing", waiting=status == "pending")

    def _read_story(self, row, tags: str) -> View:
        tagged = defaultdict(list)
        for tag in tags.split("|") if tags else ():
            kind, _, value = tag.partition(":")
            tagged[kind].append(value)
        title = strip_publisher(row["title"])
        publisher = row["title"][len(title):].strip(" -") or PUBLISHERS.get(row["source"]) or row["source"].replace("_", " ").title()
        events = sorted((e for e in tagged["event"] if e in self.patterns), key=self._rank.get)
        event = events[0] if events else None
        tones = tagged["tone"]
        moved = self._tagger.price_move(title) if any(t.startswith("after_") for t in tones) else None
        if event == "block_deal" and moved == "rose":
            event = None  # the share went up, so this is not a holder pushing the price down
        mark = {None: None, "dip": "bad", "pop": "good"}[self.patterns[event]["side"] if event else None]
        if event is None and tagged["company"] + tagged["group"]:
            mark = {("bad_event",): "bad", ("good_event",): "good"}.get(tuple(t for t in tones if t.endswith("_event")))
        warned = bool(event and self.patterns[event].get("warn"))
        routine = len(tagged["company"]) > self._most_companies or bool(self._skip.search(title)) and not warned and "bad_event" not in tones
        symbols = tuple(s for s in tagged["company"] if s in self._tagger.subjects(title))
        return self._view(row, symbols=symbols, mentions=tuple(tagged["company"]), groups=tuple(tagged["group"]), themes=tuple(tagged["theme"]), title=title, event=event, mark=mark,
                          company=self.names.get(symbols[0], "") if symbols else "", routine=routine, denial=bool(_DENIED_HEADLINE.search(title)), amount=spoken_amount(title) if event == "order_win" else None,
                          moved=moved, publisher=publisher)

    def _view(self, row, *, symbols, title, event, mark, routine, denial, mentions=None, company="", groups=(), themes=(), amount=None, moved=None, publisher="", waiting=False) -> View:
        return View(id=row["id"], kind=row["kind"], source=row["source"], symbols=symbols, mentions=symbols if mentions is None else mentions, groups=groups, themes=themes, company=company or "", title=title,
                    event=event, mark=mark, moved=moved, routine=routine, denial=denial, amount=amount, at=from_text(row["published_at"]),
                    seen=from_text(row["seen_at"]), live=bool(row["live"]), publisher=publisher, link=row["link"] or "", topic=row["topic"] or "",
                    topic_group=row["topic_group"], is_update=bool(row["is_update"]), waiting=waiting, words=significant_words(title, company or ""))

    # --- merging -----------------------------------------------------------
    def developments(self, views: list[View]) -> list[Development]:
        """Group one company's filings and stories into separate pieces of news. Clear events first, so vague items join them."""
        found: list[Development] = []
        for view in sorted(views, key=lambda v: (v.event is None, v.at)):
            home = next((d for d in found if self._belongs(view, d)), None)
            if home is None:
                found.append(home := Development())
            home.views.append(view)
        return found

    def _belongs(self, view: View, development: Development) -> bool:
        if view.event and view.event == development.event:
            return True
        if view.moved and not view.event and not view.mark and all(v.moved and not v.event and not v.mark for v in development.views):
            return True  # several stories that only say the price moved
        for other in development.views:
            if view.event and other.event:
                continue
            if view.kind == other.kind == "filing" and view.topic_group == other.topic_group and view.topic_group != "unclassified":
                return True  # the PDF and the data copy, or a batch of similar filings
            if view.kind == other.kind == "filing" and _PEOPLE.search(view.topic) and _PEOPLE.search(other.topic) and not informative(view.title, view.topic):
                return True  # a bare "Resignation of Director/KMP" beside the filing that names the person
            if alike(view.words, other.words):
                return True
        return False

    # --- rumour or confirmed -------------------------------------------------
    def standing(self, development: Development, evidence: list[View]) -> dict | None:
        """Has the company itself filed about this? Looks at filings only; other proof, such as a SEBI order, is not checked."""
        event = development.event
        if event and not self.patterns[event].get("filed", True):
            return None
        filed = development.filings()
        if event and (stories := development.stories()):
            first, last = min(v.at for v in stories) - FILED_BEFORE, max(v.at for v in stories) + FILED_AFTER
            filed = filed + [v for v in evidence if v.event == event and v not in filed and first <= v.at <= last]
        if any(not v.denial for v in filed):
            proof = next(v for v in filed if not v.denial)
            return {"label": "confirmed", "note": "The company has filed about this.", "link": proof.link, "at": to_text(proof.at)}
        if filed:
            return {"label": "denied", "note": "The company filed a statement saying the reports are not true.", "link": filed[0].link, "at": to_text(filed[0].at)}
        if not event and not any(v.mark for v in development.views):
            return None
        if any(v.denial for v in development.stories()):
            return {"label": "denied", "note": "News reports say the company denies it. We have not seen its filing.", "link": "", "at": None}
        if not event:
            return {"label": "unmatched", "note": "We could not match this story to a company filing.", "link": "", "at": None}
        return {"label": "rumour", "note": "We have not seen a company filing about this. It may still be true.", "link": "", "at": None}

    # --- the overnight list --------------------------------------------------
    def overnight(self, start: datetime, end: datetime, now: datetime, shares: set[str], ready_at: time = time(8, 30)) -> dict:
        until = min(now, end)
        wider = self.views(start - FILED_BEFORE, until)
        views = [v for v in wider if v.at >= start]
        companies: dict[str, list[View]] = defaultdict(list)
        for view in views:
            if view.routine:
                continue
            for symbol in view.symbols:
                companies[symbol].append(view)
            if not view.symbols:
                for group in view.groups:
                    companies[f"group:{group}"].append(view)
        evidence = defaultdict(list)
        for view in wider:
            if view.kind == "filing" and view.symbols:
                evidence[view.symbols[0]].append(view)
        ready = datetime.combine(end.astimezone(IST).date(), ready_at, IST)
        sections: dict[str, list[dict]] = {name: [] for name in SECTIONS}
        for key, own in companies.items():
            entry = self._entry(key, own, evidence[key], shares, ready, now)
            if (entry["action"] or {}).get("do") == BUY:
                entry["action"] = self._confirm_entry(entry, own, wider, now)
            sections[entry["section"]].append(entry)
        for entries in sections.values():
            entries.sort(key=lambda e: (not e["owned"], not e["large"], -(e["amount"] or 0), -e["reports"], e["name"]))
        shown = sum(len(d["reports"]) for entries in sections.values() for e in entries for d in e["developments"])
        return {
            "from": to_text(start), "to": to_text(end), "made_at": to_text(now), "ready_at": to_text(ready), "sections": sections,
            "ahead": self.ahead_of_news(views), "missing": self.missing_days(start, until),
            "counts": {"collected": self._collected(start, until), "reports": shown, "companies": len(companies)},
        }

    def _confirm_entry(self, entry: dict, own: list[View], wider: list[View], now: datetime) -> dict:
        """Check each potential buy of a company; the first that holds is its action."""
        checked = []
        for told in entry["developments"]:
            if (told["action"] or {}).get("do") == BUY:
                view = next(v for v in own if any(v.link == r["link"] and v.title == r["title"] for r in told["reports"]))
                told["action"] = self.confirm_buy(told["action"], view, wider, now)
                checked.append(told["action"])
        return next((a for a in checked if a["do"] == BUY), checked[0])

    def _entry(self, key: str, views: list[View], evidence: list[View], shares: set[str], ready: datetime, now: datetime) -> dict:
        group = key.removeprefix("group:") if key.startswith("group:") else None
        found = [self.describe(d, evidence, ready, now) for d in self.developments(views)]
        rank = {name: at for at, name in enumerate(SECTIONS)}
        found.sort(key=lambda d: (rank[d["section"]], -(d["amount"] or 0), -len(d["reports"])))
        members = self._groups.get(group, []) if group else [key]
        owned = sorted(shares & set(members))
        section = found[0]["section"]
        # Bad news outweighs any good news about the same company.
        action = found[0]["action"] if section != "good" else next((d["action"] for d in found if d["action"] and d["action"]["do"] == BUY), found[0]["action"])
        return {"symbol": None if group else key, "name": f"{group} group" if group else self.names.get(key, key), "owned": owned, "section": section,
                "large": bool(group) or key in self.large, "action": action, "developments": found, "amount": found[0]["amount"],
                "reports": sum(len(d["reports"]) for d in found)}

    def action(self, section: str, event: str | None, standing: dict | None, moved: str | None, amount: float | None, views: list[View], now: datetime) -> dict | None:
        """What to do about it, why, and when."""
        at, filed = views[0].at, [v for v in views if v.kind == "filing"]
        paperwork = bool(filed) and all(self._paperwork.search(v.title) for v in filed)
        chosen = decide(section, event, standing and standing["label"], moved, amount, bool(set(views[0].symbols) & self.large), self._important["order_crore"] * 1e7, paperwork)
        if not chosen:
            return None
        when, first = timing(at, now, self._calendar, self._actions["act_within_minutes"])
        return {"do": chosen[0], "why": chosen[1], "when": when, "open": to_text(first),
                "again": look_again(at, self._calendar, self._actions["buy_later_days"]).isoformat() if chosen[0] == LATER else None}

    def recent(self, now: datetime) -> list[View]:
        """Everything since three days before the last close: enough to judge a potential buy."""
        return self.views(self._last_close(now) - FILED_BEFORE, now + timedelta(minutes=10))

    def _last_close(self, now: datetime) -> datetime:
        return Calendar(set(self.db.holidays())).last_close(now)

    def confirm_buy(self, action: dict | None, view: View, recent: list[View], now: datetime) -> dict | None:
        """A potential buy must still hold when all the recent news about the company is counted. Other actions pass unchanged."""
        if not action or action["do"] != BUY:
            return action
        own = [v for v in recent if not v.routine and set(v.symbols) & set(view.symbols)]
        found = [(d, self.describe(d, [v for v in own if v.kind == "filing"], now, now)) for d in self.developments(own)]
        if bad := next((told for _, told in found if told["section"] in ("warnings", "bad")), None):
            return {**action, "do": SKIP, "why": f"Recent bad news: {bad['label'] or bad['title'][:60]}."}
        whole = next((told["action"] for d, told in found if any(v.id == view.id for v in d.views)), None) or action
        if whole["do"] == BUY and whole["when"] == "passed" and action["when"] == "open":
            return {**whole, "do": SKIP, "why": "The news was already out during market hours."}
        return whole

    def describe(self, development: Development, evidence: list[View], ready: datetime, now: datetime) -> dict:
        views, event = sorted(development.views, key=lambda v: v.at), development.event
        pattern = self.patterns.get(event) if event else None
        marks = {v.mark for v in views}
        amount = max((v.amount for v in views if v.amount), default=None)
        section = "warnings" if pattern and pattern.get("warn") else "bad" if "bad" in marks else "good" if "good" in marks else "other"
        if event == "tax_demand" and (amount or 0) < self._tax_floor:
            section = "other"
        # The clearest wording: about the event, a real sentence, and sharing the most words with the other reports.
        # A denial (often another company's) is not the headline when this company has confirmed the event itself.
        standing = self.standing(development, evidence)
        confirmed = bool(standing) and standing["label"] == "confirmed"
        headline = max(views, key=lambda v: (v.event == event, not (confirmed and v.denial), informative(v.title, v.topic), v.kind == "news", sum(len(v.words & o.words) for o in views), v.title == views[0].title))
        moves = [v.moved for v in views if v.moved]
        moved = moves[-1] if moves else None
        reports, seen = [], set()
        for view in views:
            story = same_story_key(view.title)
            if story not in seen or view.kind == "filing":
                seen.add(story)
                reports.append({"title": view.title, "publisher": view.publisher, "link": view.link, "kind": view.kind, "at": to_text(view.at)})
        return {"title": headline.title, "event": event, "label": pattern["label"] if pattern else None, "history": pattern["history"] if pattern else None,
                "section": section, "standing": standing, "moved": moved,
                "amount": amount, "at": to_text(views[0].at), "new": views[0].seen > ready, "reports": reports,
                "action": self.action(section, event, standing, moved, amount, views, now)}

    def _collected(self, start: datetime, end: datetime) -> dict[str, int]:
        rows = self.db.conn.execute("SELECT kind, COUNT(*) n FROM items WHERE published_at >= ? AND published_at < ? GROUP BY kind", (to_text(start), to_text(end)))
        return {row["kind"]: row["n"] for row in rows}

    def missing_days(self, start: datetime, end: datetime) -> list[str]:
        """NSE's feed starts again each midnight, so filings made after the last check of a day are lost."""
        gaps, day = [], start.astimezone(IST).date()
        while day <= end.astimezone(IST).date():
            midnight = datetime.combine(day, time.min, IST)
            closes = min(end, midnight + timedelta(days=1))
            last = from_text(self.db.conn.execute("SELECT MAX(at) FROM polls WHERE source='nse' AND ok=1 AND at >= ? AND at < ?",
                                                  (to_text(midnight), to_text(closes))).fetchone()[0])
            if last is None:
                if closes - max(start, midnight) > timedelta(minutes=30):
                    gaps.append(f"No filings were collected on {day:%a %d %b}. The recorder was not running.")
            elif closes - last > timedelta(minutes=30):
                gaps.append(f"Filings made after {clock(last)} on {day:%a %d %b} may be missing. The recorder was not running.")
            day += timedelta(days=1)
        return gaps

    # --- filings the news has not noticed --------------------------------------
    def reported(self, filing: View, stories: list[View]) -> View | None:
        """The first news story about the same thing, if any feed has one."""
        about = (v for v in stories if set(v.symbols) & set(filing.symbols))
        return next((v for v in about if (filing.event and v.event == filing.event) or alike(filing.words, v.words)), None)

    def ahead_of_news(self, views: list[View]) -> list[dict]:
        """Important filings that came before any story in our news feeds, newest first, with how long the news took."""
        stories, found = [v for v in views if v.kind == "news"], {}
        for view in views:
            if reason := self.importance(view):
                news = self.reported(view, stories)
                if (view.symbols[0], view.event or view.topic_group) not in found and not (news and news.at <= view.at):
                    found[view.symbols[0], view.event or view.topic_group] = {
                        "at": to_text(view.at), "symbol": view.symbols[0], "name": self.names.get(view.symbols[0], view.company), "title": view.title, "reason": reason,
                        "bad": view.mark == "bad", "link": view.link, "news_link": news.link if news else None,
                        "news_minutes": round((news.at - view.at).total_seconds() / 60) if news else None}
        return list(found.values())[::-1]

    def importance(self, view: View) -> str | None:
        """Why a filing deserves an alert, or None."""
        settings = self._important
        if view.kind != "filing" or view.routine or view.is_update or view.waiting or not view.symbols:
            return None
        pattern = self.patterns.get(view.event) if view.event else None
        if pattern and pattern.get("warn"):
            return f"Bad news: {pattern['label']}"
        if view.event == "order_win" and (view.amount or 0) >= settings["order_crore"] * 1e7:
            return f"Order worth ₹{view.amount / 1e7:,.0f} crore"
        if view.symbols[0] in self.large and (view.topic_group in settings["groups"] or view.event in ("buyback", "bonus_split", "order_win")):
            return f"Large company: {pattern['label'] if pattern else view.topic_group.replace('_', ' ')}"
        return None
