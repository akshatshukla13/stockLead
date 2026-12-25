"""Plain-text views of what has been recorded."""

import json
import statistics
from datetime import datetime, time, timedelta

from stocklead.db import Database
from stocklead.documents import order_amount
from stocklead.models import IST, from_text, to_text, utcnow
from stocklead.news_tags import same_story_key


def day_start(day: str | None) -> datetime:
    local = datetime.strptime(day, "%Y-%m-%d") if day else utcnow().astimezone(IST)
    return datetime.combine(local.date(), time.min, IST)


def crore(rupees: float | None) -> str:
    return f"Rs {rupees / 1e7:,.1f} cr" if rupees else ""


def leads(db: Database, day: str | None, include_review: bool) -> str:
    start = day_start(day)
    tiers = ("material", "review") if include_review else ("material", "material")
    rows = db.conn.execute(
        "SELECT i.*, d.status, d.fields, t.fields AS twin_fields FROM items i"
        " LEFT JOIN documents d ON d.item_id = i.id"
        " LEFT JOIN items c ON c.pair_of = i.id LEFT JOIN documents t ON t.item_id = c.id"
        " WHERE i.kind='filing' AND i.pair_of IS NULL AND i.tier IN (?,?) AND i.published_at >= ? AND i.published_at < ?"
        " ORDER BY i.published_at", (*tiers, to_text(start), to_text(start + timedelta(days=1)))).fetchall()
    lines = [f"{len(rows)} leads on {start:%d %b %Y}"]
    for row in rows:
        amount = next((a for f in (row["fields"], row["twin_fields"]) if f and (a := order_amount(json.loads(f)))), None)
        when = from_text(row["published_at"]).astimezone(IST)
        lines.append(f"{when:%H:%M}  {row['symbol'] or '?':<12} {row['topic_group']:<17} {crore(amount):<16} "
                     f"{row['company'][:42]:<42} {row['topic'][:50]}")
    return "\n".join(lines)


def source_health(db: Database, start: datetime, end: datetime) -> list[dict]:
    """How each source did in a period. Delay is from publication until we saw it, for items published while we were watching."""
    span = (to_text(start), to_text(end))
    found = []
    for row in db.conn.execute("SELECT source, COUNT(*) polls, SUM(ok=0) failed, MAX(CASE WHEN ok THEN at END) last_ok, SUM(new_items) new_items"
                               " FROM polls WHERE at>=? AND at<? GROUP BY source", span).fetchall():
        delays = [(from_text(r["seen_at"]) - from_text(r["published_at"])).total_seconds() for r in db.conn.execute(
            "SELECT seen_at, published_at FROM items WHERE source=? AND live=1 AND published_at IS NOT NULL"
            " AND seen_at>=? AND seen_at<?", (row["source"], *span))]
        found.append({**dict(row), "live_items": len(delays), "delay_seconds": statistics.median(delays) if delays else None})
    return found


def status(db: Database, day: str | None) -> str:
    start = day_start(day)
    span = (to_text(start), to_text(start + timedelta(days=1)))
    ask = db.conn.execute
    lines = [f"Recorded for {start:%d %b %Y} (IST)", "", "Filings by tier:"]
    for row in ask("SELECT tier, COUNT(*) n, SUM(symbol IS NOT NULL) matched FROM items WHERE kind='filing'"
                   " AND published_at>=? AND published_at<? GROUP BY tier ORDER BY n DESC", span):
        lines.append(f"  {row['tier']:<10} {row['n']:>5}   matched to a symbol: {row['matched']}")
    pairs = ask("SELECT COUNT(*) FROM items WHERE pair_of IS NOT NULL AND published_at>=? AND published_at<?", span).fetchone()[0]
    lines += [f"  second copies merged: {pairs}", "", "Documents:"]
    for row in ask("SELECT d.format, d.status, COUNT(*) n FROM documents d JOIN items i ON i.id=d.item_id"
                   " WHERE i.published_at>=? AND i.published_at<? GROUP BY 1,2 ORDER BY 1,2", span):
        lines.append(f"  {row['format']:<6} {row['status']:<12} {row['n']:>5}")
    lines += ["", "Sources:"]
    for source in source_health(db, start, start + timedelta(days=1)):
        delay = f"median delay {source['delay_seconds']:.0f}s over {source['live_items']}" if source["live_items"] else "no live items yet"
        last = from_text(source["last_ok"])
        lines.append(f"  {source['source']:<20} polls {source['polls']:>4}  failed {source['failed']:>3}  "
                     f"last ok {last.astimezone(IST).strftime('%H:%M:%S') if last else 'never':<9} {delay}")
    problems = ask("SELECT message FROM problems").fetchall()
    lines += ["", "Problems: " + ("; ".join(p["message"] for p in problems) if problems else "none")]
    return "\n".join(lines)


TONE_LABELS = {"bad_event": "BAD", "good_event": "good", "after_fall": "fell", "after_rise": "rose"}


def news(db: Database, day: str | None, about: str | None, bad_only: bool, everything: bool, patterns: list[dict] = ()) -> str:
    """Headlines tied to a company, group or theme. The same story from several portals is shown once."""
    known = {p["name"]: p for p in patterns}
    start = day_start(day)
    rows = db.conn.execute(
        "SELECT i.id, i.title, i.published_at, i.source, GROUP_CONCAT(t.kind || ':' || t.value, '|') AS tags"
        " FROM items i LEFT JOIN news_tags t ON t.item_id = i.id"
        " WHERE i.kind='news' AND i.published_at >= ? AND i.published_at < ? GROUP BY i.id ORDER BY i.published_at",
        (to_text(start), to_text(start + timedelta(days=1)))).fetchall()
    stories: dict[str, dict] = {}
    for row in rows:
        tags = [tag.split(":", 1) for tag in (row["tags"] or "").split("|") if tag]
        subjects = sorted({value for kind, value in tags if kind in ("company", "group", "theme")})
        events = [value for kind, value in tags if kind == "event" and value in known]
        tones = [value for kind, value in tags if kind == "tone"]
        if not everything and not subjects:
            continue
        if bad_only and not {"bad_event", "after_fall"} & set(tones):
            continue
        if about and about.lower() not in [s.lower() for s in subjects + events]:
            continue
        story = stories.setdefault(same_story_key(row["title"]), {"row": row, "subjects": subjects, "tones": tones, "events": events, "times": 0})
        story["times"] += 1
    lines = [f"{len(stories)} stories on {start:%d %b %Y} ({len(rows)} headlines recorded)",
             "BAD/good = the event itself. fell/rose = the price had already moved when this was written.", ""]
    for story in stories.values():
        when = from_text(story["row"]["published_at"]).astimezone(IST)
        labels = " ".join(TONE_LABELS[t] for t in TONE_LABELS if t in story["tones"])
        lines.append(f"{when:%H:%M}  {labels:<10} {', '.join(story['subjects'])[:34]:<34} "
                     f"{', '.join(known[e]['label'] for e in story['events'])[:16]:<16} {story['row']['title'][:110]}")
    seen = {e for story in stories.values() for e in story["events"]}
    if seen:
        lines += ["", "What happened in past cases (returns over the Nifty 500, after costs, buying the next morning):"]
        lines += [f"  {p['label']:<16} {p['history']}" for p in patterns if p["name"] in seen]
    return "\n".join(lines)
