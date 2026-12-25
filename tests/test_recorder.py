import asyncio
from datetime import timedelta

import httpx
import pytest

from conftest import FIXTURES
from stocklead import documents, report
from stocklead.alerts import Alerts
from stocklead.db import Database
from stocklead.documents import DocumentError
from stocklead.health import find_problems
from stocklead.models import from_text, utcnow
from stocklead.recorder import Recorder
from stocklead.symbols import Security

APTECH = Security("APTECHT", "Aptech Limited", "EQ", "INE266F01018")
DAY = "2026-12-24"


class FakeAlerts:
    ready = True

    def __init__(self):
        self.sent = []

    async def send(self, message):
        self.sent.append(message)
        return True


def make(config, db, tmp_path, handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Recorder(config, db, client, FakeAlerts(), tmp_path)


def count(db, where="1=1"):
    return db.conn.execute(f"SELECT COUNT(*) FROM items WHERE {where}").fetchone()[0]


def test_polling_twice_or_restarting_adds_nothing(config, tmp_path, feed):
    def handler(request):
        return httpx.Response(200, content=feed)

    async def run():
        for _ in range(2):  # the second round is a fresh start on the same data
            db = Database(tmp_path / "test.db")
            recorder = make(config, db, tmp_path, handler)
            results = [await recorder.poll(recorder.sources[0]) for _ in range(2)]
            total = count(db)
            db.close()
            yield_results.append((results, total))

    yield_results = []
    asyncio.run(run())
    assert yield_results == [([28, 0], 28), ([0, 0], 28)]


def test_unchanged_feed_is_not_downloaded_again(config, db, tmp_path, feed):
    def handler(request):
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=feed, headers={"etag": '"v1"'})

    recorder = make(config, db, tmp_path, handler)
    assert asyncio.run(recorder.poll(recorder.sources[0])) == 28
    assert asyncio.run(recorder.poll(recorder.sources[0])) == 0
    assert [r[0] for r in db.conn.execute("SELECT http_status FROM polls")] == [200, 304]


def test_only_items_seen_while_watching_count_towards_delay(config, db, tmp_path, feed):
    first = feed.replace(b"Aptech Limited", b"Someone Else Limited")
    answers = iter([first, feed])
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(200, content=next(answers)))
    asyncio.run(recorder.poll(recorder.sources[0]))
    assert count(db, "live=1") == 0
    asyncio.run(recorder.poll(recorder.sources[0]))
    assert count(db, "live=1") == 2


def test_failed_poll_is_logged_and_saves_nothing(config, db, tmp_path):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(403))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(recorder.poll(recorder.sources[0]))
    assert count(db) == 0
    assert tuple(db.conn.execute("SELECT ok, http_status FROM polls").fetchone()) == (0, 403)


def test_pdf_and_xbrl_copies_are_paired(config, db, tmp_path, feed):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(200, content=feed))
    asyncio.run(recorder.poll(recorder.sources[0]))

    def pairs(company):
        return [tuple(r) for r in db.conn.execute(
            "SELECT later.link LIKE '%.xml', earlier.link LIKE '%.xml' FROM items later JOIN items earlier"
            " ON later.pair_of = earlier.id WHERE later.company = ?", (company,))]

    assert pairs("Aptech Limited") == [(0, 1)]  # XBRL came first
    assert pairs("Bondada Engineering Limited") == [(1, 0)]  # PDF first, XBRL seven hours later
    assert len(pairs("Krystal Integrated Services Limited")) == 1  # one PDF, two XBRL: only one pairs
    assert pairs("Railtel Corporation Of India Limited") == []


def test_xbrl_download_fills_symbol_and_amount(config, db, tmp_path, feed):
    db.save_securities([APTECH])

    def handler(request):
        if request.url.path.endswith("Online_announcements.xml"):
            return httpx.Response(200, content=feed)
        if "REG30_PARA_B_2010" in request.url.path:
            return httpx.Response(200, content=(FIXTURES / "xbrl_aptech.xml").read_bytes())
        return httpx.Response(404)

    async def run():
        recorder = make(config, db, tmp_path, handler)
        await recorder.poll(recorder.sources[0])
        while row := db.next_document(utcnow()):
            await recorder.read_document(row)

    asyncio.run(run())
    listing = report.leads(db, DAY, include_review=False)
    aptech = [line for line in listing.splitlines() if "Aptech" in line]
    assert len(aptech) == 1 and "APTECHT" in aptech[0] and "Rs 2.1 cr" in aptech[0]
    waiting = db.conn.execute("SELECT COUNT(*) FROM documents WHERE status='pending' AND attempts=1").fetchone()[0]
    assert waiting > 10  # missing files are retried later, not dropped


def test_downloads_only_from_allowed_sites(config):
    async def run(url):
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 2_000_000)))
        return await documents.download(client, url, {**config["documents"], "max_megabytes": 1})

    for url in ("https://evil.example/a.pdf", "http://nsearchives.nseindia.com/a.pdf",
                "https://nsearchives.nseindia.com/too-big.pdf"):
        with pytest.raises(DocumentError) as caught:
            asyncio.run(run(url))
        assert caught.value.retry is False


def test_unreadable_pdf_fails_cleanly(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    with pytest.raises(DocumentError):
        asyncio.run(documents.pdf_text(bad, 5))


def test_unexpected_document_error_does_not_loop_forever(config, db, tmp_path, feed, monkeypatch):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(200, content=feed))
    asyncio.run(recorder.poll(recorder.sources[0]))

    async def explode(*args):
        raise OSError("disk full")

    monkeypatch.setattr(documents, "download", explode)
    later = utcnow() + timedelta(days=1)
    tries = 0
    while row := db.next_document(later):
        asyncio.run(recorder.read_document(row))
        tries += 1
        assert tries <= 28 * config["documents"]["max_attempts"]
    assert {r[0] for r in db.conn.execute("SELECT status FROM documents")} == {"failed"}


def test_health_alerts_once_and_reports_recovery(config, db, tmp_path):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(200))
    recorder.started = utcnow() - timedelta(hours=2)

    async def run():
        await recorder.check_health()
        await recorder.check_health()
        for source in recorder.sources:
            db.log_poll(source.name, utcnow(), True, 200, 0, 0, 1)
        await recorder.check_health()

    asyncio.run(run())
    sent = recorder.alerts.sent
    assert len([m for m in sent if "has not answered" in m and not m.startswith("fixed")]) == len(recorder.sources)
    assert len([m for m in sent if m.startswith("fixed")]) == len(recorder.sources)


def test_quiet_nse_feed_is_reported_in_market_hours(config, db, tmp_path, feed):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(200, content=feed))
    asyncio.run(recorder.poll(recorder.sources[0]))
    newest = from_text(db.newest_published("nse"))
    monday = newest + timedelta(days=4, hours=-7)  # 28 Dec 2026, about 12:00 IST
    db.log_poll("nse", monday, True, 200, 0, 0, 1)
    problems = find_problems(db, recorder.sources[:1], config["health"], monday, monday)
    assert list(problems) == ["quiet:nse"]


def test_telegram_token_never_reaches_the_log(caplog):
    def broken(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(broken))
        return await Alerts(client, lambda: {"TELEGRAM_BOT_TOKEN": "SECRET123", "TELEGRAM_CHAT_ID": "1"}).send("hello")

    assert asyncio.run(run()) is False
    assert "SECRET123" not in caplog.text
