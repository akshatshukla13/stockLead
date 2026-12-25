from datetime import datetime, timedelta

from stocklead.db import Database
from stocklead.market import Calendar
from stocklead.models import IST, clock, from_text
from stocklead.sources.base import Source


def find_problems(db: Database, sources: list[Source], settings: dict, now: datetime, started: datetime,
                  calendar: Calendar = Calendar()) -> dict[str, str]:
    """Return {key: message} for everything wrong right now."""
    problems = {}
    for source in sources:
        name = source.name
        last = from_text(db.last_good_poll(name))
        limit = max(timedelta(minutes=settings["down_after_minutes"]), timedelta(seconds=3 * source.interval(now)))
        if now - max(last or started, started) > limit:
            problems[f"down:{name}"] = f"{name} has not answered since {_clock(last)}"
            continue
        newest = from_text(db.newest_published(name))
        if last is None or newest is None:
            continue
        age = now - newest
        if source.kind == "filing":
            # Give the market half an hour to open before calling the feed quiet.
            busy = calendar.in_session(now) and calendar.in_session(now - timedelta(minutes=30))
            if busy and age > timedelta(minutes=settings["nse_quiet_after_minutes"]):
                problems[f"quiet:{name}"] = f"{name} answers but has had no new filing since {_clock(newest)}"
        elif age > timedelta(hours=settings["news_stale_after_hours"]) and now.weekday() < 5:
            problems[f"stale:{name}"] = f"{name} answers but its newest story is from {_clock(newest)}"
    return problems


def _clock(moment: datetime | None) -> str:
    return f"{moment.astimezone(IST):%d %b}, {clock(moment)}" if moment else "it was started"
