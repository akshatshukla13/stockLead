"""Work out which companies, groups and themes a headline is about, and whether it is good or bad news.

This is plain word matching, meant to sort news cheaply. It does not understand meaning; the AI step does that later.
"""

import re
from collections import defaultdict

from stocklead.symbols import Security, company_key

NIFTY500_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"

Tag = tuple[str, str]  # (kind, value): company, group, theme, tone or event
_SHARES = re.compile(r"\b(?:shares?|stocks?|sensex|nifty|markets?|ipo)\b", re.I)
_ORDER = re.compile(r"\b(?:orders?|contracts?|award|loa)\b.*\b(?:from|for)\b", re.I)
_OWN_NEWS = {"share", "shares", "stock", "profit", "q1", "q2", "q3", "q4", "results", "board"}


class NewsTagger:
    def __init__(self, settings: dict, securities: list[Security], large: set[str], events: list[dict] = ()):
        self._events = [(e["name"], *([re.compile(p, re.I) for p in words] for words in (
            e["must"], e.get("also", []), e["skip"] + e.get("skip_live", [])))) for e in events]
        self._groups = [(g["name"], _words(g["match"])) for g in settings.get("groups", [])]
        self._themes = [(t["name"], _words(t["match"])) for t in settings.get("themes", [])]
        self._tones = [(name, _words(words)) for name, words in settings["tones"].items()]
        self._ordinary = {word.lower() for word in settings["ordinary_words"]}
        self._brokers = set(settings["broker_symbols"])
        known = {s.symbol for s in securities}
        short = {name: symbol for name, symbol in settings["short_names"].items() if symbol in known}
        # Longest first, so "SBI Life" is not read as "SBI".
        self._short = [(re.compile(rf"(?<![\w&]){re.escape(name)}(?![\w&])"), short[name])
                       for name in sorted(short, key=len, reverse=True)]
        ignored_symbols = {word.upper() for word in self._ordinary}
        self._symbols = {s for s in large & known if len(s) >= 3 and s not in ignored_symbols}
        self._phrases = self._name_phrases(securities, large)
        listed = [*settings.get("groups", []), *settings.get("themes", [])]
        mentioned = {*settings["short_names"].values(), *self._brokers, *(s for entry in listed for s in entry["symbols"])}
        self.unknown_symbols = sorted(mentioned - known)

    def _name_phrases(self, securities: list[Security], large: set[str]) -> dict[str, str]:
        """Map each phrase that identifies exactly one company, such as "quick heal", to its symbol."""
        owners: dict[str, set[str]] = defaultdict(set)
        for security in securities:
            words = company_key(security.name).split()
            for size in range(1, len(words) + 1):
                owners[" ".join(words[:size])].add(security.symbol)
        full = {company_key(s.name): s.symbol for s in securities}
        phrases = {}
        for phrase, symbols in owners.items():
            symbol = next(iter(symbols)) if len(symbols) == 1 else full.get(phrase)
            if symbol is None:
                continue
            unusual = [word for word in phrase.split() if word not in self._ordinary and word != "and"]
            if not unusual:
                continue
            # A complete name such as "Yes Bank" is enough. Part of a name needs a longer, unusual word,
            # and a single word is trusted only for large companies.
            complete = phrase in full and " " in phrase
            if complete or (max(map(len, unusual)) >= 4 and (" " in phrase or symbol in large)):
                phrases[phrase] = symbol
        return phrases

    def tag(self, title: str) -> list[Tag]:
        headline = strip_publisher(title)
        tags: list[Tag] = [("company", symbol) for symbol in sorted(self._companies(headline))]
        tags += [("group", name) for name, pattern in self._groups if pattern.search(headline)]
        if tags:  # an event matters only when it happens to a listed company or group
            tags += [("event", name) for name in self.events(headline)]
        about_shares = bool(tags) or bool(_SHARES.search(headline))
        tags += [("theme", name) for name, pattern in self._themes if pattern.search(headline)]
        # "Cyberattacks surge" is not a share price rising, so price words need a share to refer to.
        tags += [("tone", name) for name, pattern in self._tones
                 if pattern.search(headline) and (about_shares or not name.startswith("after_"))]
        return tags

    def events(self, headline: str) -> list[str]:
        return [name for name, must, also, skip in self._events
                if (all(p.search(headline) for p in must) or any(p.search(headline) for p in also)) and not any(p.search(headline) for p in skip)]

    def subjects(self, title: str) -> set[str]:
        """Companies the headline is about, leaving out a customer placing an order and an expert being quoted."""
        headline = strip_publisher(title)
        if _ORDER.search(headline):
            headline = re.split(r"\b(?:from|for)\b", headline, maxsplit=1, flags=re.I)[0]
        before, colon, speaker = headline.rpartition(": ")
        return self._companies(before if colon and len(speaker.split()) <= 4 and before.count(" ") >= 4 else headline)

    def price_move(self, title: str) -> str | None:
        """"fell" or "rose". In "Adani Energy jumps even as market falls" the first word is about the share."""
        headline = strip_publisher(title)
        found = [(match.start(), move) for name, move in (("after_fall", "fell"), ("after_rise", "rose"))
                 for tone, pattern in self._tones if tone == name and (match := pattern.search(headline))]
        return min(found)[1] if found else None

    def _companies(self, headline: str) -> set[str]:
        found = set()
        for pattern, symbol in self._short:
            headline, times = pattern.subn(" ", headline)
            if times:
                found.add(symbol)
        found |= {token for token in re.findall(r"[A-Z0-9&]+(?:-[A-Z]+)?", headline) if token in self._symbols - self._brokers}
        # Keep the original spelling beside the simplified one: a name must start with a capital letter.
        original = re.findall(r"[A-Za-z0-9]+", headline.replace("'s", "").replace("’s", "").replace("&", " and "))
        lowered = [word.lower() for word in original]
        at = 0
        while at < len(lowered):
            for size in range(min(6, len(lowered) - at), 0, -1):
                symbol = self._phrases.get(" ".join(lowered[at : at + size]))
                if symbol and not original[at][0].islower():
                    # Brokers are usually quoted giving an opinion on some other company.
                    following = lowered[at + size] if at + size < len(lowered) else ""
                    if symbol not in self._brokers or following in _OWN_NEWS:
                        found.add(symbol)
                    at += size
                    break
            else:
                at += 1
        return found


def strip_publisher(title: str) -> str:
    """Google News adds " - Publisher" to headlines, and some publishers are listed companies."""
    head, dash, tail = title.rpartition(" - ")
    return head if dash and len(tail) <= 45 and len(head) >= 20 else title


def same_story_key(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", strip_publisher(title).lower()))


def _words(patterns: list[str]) -> re.Pattern:
    return re.compile(r"(?<!\w)(?:" + "|".join(patterns) + r")(?!\w)", re.I)
