from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_text(moment: datetime | None) -> str | None:
    """Store every time as UTC text, so rows sort correctly."""
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds") if moment else None


def from_text(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def clock(moment: datetime) -> str:
    """Indian time the way people say it, such as "9:15 am"."""
    return moment.astimezone(IST).strftime("%I:%M %p").lstrip("0").lower()


@dataclass(frozen=True)
class Item:
    """One filing or news story, exactly as a source published it."""

    source: str
    kind: str  # "filing" or "news"
    uid: str
    title: str
    body: str
    link: str
    published_at: datetime | None
    company: str = ""
    topic: str = ""
