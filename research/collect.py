"""Collect past stories for each event type from Google News, one date window at a time.

Every reply is saved, so the run can be stopped and continued. Usage: python research/collect.py
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import httpx

from stocklead.config import data_dir, load_patterns
from stocklead.sources.rss_news import RssNews, google_search_url

WORKERS = 5  # replies take about 5 seconds, so this is still under one request a second
PAUSE_SECONDS = 0.7


def windows(first: date, last: date, months: int):
    start = first
    while start <= last:
        index = start.year * 12 + start.month - 1 + months
        end = date(index // 12, index % 12 + 1, 1)
        yield start, end
        start = end


def cache_dir() -> Path:
    folder = data_dir() / "research" / "stories"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def fetch(client: httpx.Client, query: str, start: date, end: date, target: Path) -> str | None:
    """Save one window of stories. Returns the problem, if any."""
    url = google_search_url(f"{query} after:{start} before:{end}")
    try:
        reply = client.get(url)
        reply.raise_for_status()
    except httpx.HTTPError as error:
        return f"{target.stem}: {type(error).__name__}"
    stories = [{"at": i.published_at.isoformat(), "title": i.title} for i in RssNews("g", url, 0).parse(reply.content)
               if i.published_at] if b"<item>" in reply.content else []
    target.write_text(json.dumps({"query": query, "stories": stories}, ensure_ascii=False), encoding="utf-8")
    time.sleep(PAUSE_SECONDS)
    return None


def main() -> int:
    settings = load_patterns()
    first = date.fromisoformat(settings["first_day"])
    folder = cache_dir()
    jobs = [(query, a, b, folder / f"{p['name']}_{a}{suffix}.json") for p in settings["patterns"]
            for query, suffix in ((p["query"], ""), (p.get("second_query"), "_b")) if query
            for a, b in windows(first, date.today(), p["months"])]
    todo = [job for job in jobs if not job[3].exists()]
    problems = 0
    with (httpx.Client(headers={"User-Agent": "stocklead-feed-reader/0.1"}, timeout=30, follow_redirects=True) as client,
          ThreadPoolExecutor(WORKERS) as pool):
        for number, problem in enumerate(pool.map(lambda job: fetch(client, *job), todo), 1):
            if problem:
                problems += 1
                print(problem, flush=True)
                if problems >= 8:
                    print("Stopping: the site keeps refusing. Run again later.", flush=True)
                    pool.shutdown(cancel_futures=True)
                    return 1
            if number % 50 == 0:
                print(f"{number}/{len(todo)}", flush=True)
    print(f"done: {len(jobs)} windows, {len(todo) - problems} fetched now, {problems} failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
