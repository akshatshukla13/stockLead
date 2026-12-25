import hashlib
import re
from datetime import datetime, time

from defusedxml import ElementTree

from stocklead.models import IST, Item

_BROKEN_LINK = re.compile(r"^(https://nsearchives\.nseindia\.(?:in|com))(?=[A-Z0-9])", re.ASCII)


def is_market_hours(now: datetime) -> bool:
    local = now.astimezone(IST)
    return local.weekday() < 5 and time(9, 0) <= local.time() <= time(15, 35)


def clean_link(link: str) -> str:
    """Repair links where NSE left out the folder, e.g. "nseindia.inSMCGLOBAL_...PDF"."""
    return _BROKEN_LINK.sub(r"\1/corporate/", link.strip())


class NseAnnouncements:
    name = "nse"
    kind = "filing"

    def __init__(self, settings: dict):
        self.url = settings["url"]
        self._market = settings["market_interval_seconds"]
        self._quiet = settings["quiet_interval_seconds"]

    def interval(self, now: datetime) -> float:
        # The feed restarts each midnight, so poll faster around it to avoid losing late filings.
        local = now.astimezone(IST).time()
        around_midnight = local >= time(23, 45) or local <= time(0, 10)
        return self._market if is_market_hours(now) or around_midnight else self._quiet

    def parse(self, content: bytes) -> list[Item]:
        items = {}
        for node in ElementTree.fromstring(content).iterfind(".//item"):
            company = (node.findtext("title") or "").strip()
            link = clean_link(node.findtext("link") or "")
            published = (node.findtext("pubDate") or "").strip()
            body, _, topic = (node.findtext("description") or "").partition("|SUBJECT:")
            # The feed has no ids. NSE serves the same file from .in and .com, so ignore which one.
            same_file = link.replace("nseindia.in/", "nseindia.com/")
            uid = hashlib.sha256("|".join((company, same_file, published, body, topic)).encode()).hexdigest()[:32]
            items[uid] = Item(
                source=self.name, kind=self.kind, uid=uid, company=company, title=company,
                topic=re.sub(r"\s+", " ", topic).strip(), body=body.strip(), link=link,
                published_at=_parse_time(published),
            )
        return list(items.values())


def _parse_time(text: str) -> datetime | None:
    for pattern in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=IST)
        except ValueError:
            continue
    return None
