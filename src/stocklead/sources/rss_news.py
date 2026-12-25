import calendar
import html
import re
import urllib.parse
from datetime import datetime, timezone

import feedparser

from stocklead.models import Item


def google_search_url(words: str) -> str:
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": words, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})


class RssNews:
    kind = "news"

    def __init__(self, name: str, url: str, interval_seconds: float):
        self.name = name
        self.url = url
        self._interval = interval_seconds

    def interval(self, now: datetime) -> float:
        return self._interval

    def parse(self, content: bytes) -> list[Item]:
        feed = feedparser.parse(content)
        if feed.bozo and not feed.entries:
            raise ValueError(f"{self.name}: response is not a readable feed")
        items = {}
        for entry in feed.entries:
            uid = entry.get("id") or entry.get("link")
            if not uid:
                continue
            stamp = entry.get("published_parsed") or entry.get("updated_parsed")
            published = datetime.fromtimestamp(calendar.timegm(stamp), timezone.utc) if stamp else None
            items[uid] = Item(
                source=self.name, kind=self.kind, uid=uid, title=_plain(entry.get("title", "")),
                body=_plain(entry.get("summary", ""))[:2000], link=entry.get("link", ""), published_at=published,
            )
        return list(items.values())


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()
