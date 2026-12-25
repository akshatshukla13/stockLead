import http.client
import json
import sqlite3
import threading

import pytest

from helpers import PATTERNS, filing, ist, setup_names, story
from stocklead.dashboard import WEB, Dashboard, Server, make_handler
from stocklead.db import Database
from stocklead.shares import load_shares

NOW = ist(24, 21)


@pytest.fixture
def page(config, tmp_path):
    db = Database(tmp_path / "stocklead.db")
    setup_names(db)
    db.log_poll("nse", ist(24, 20, 59), True, 200, 5, 5, 1)
    db.save_holidays([("2026-12-25", "Christmas")])
    db.save_index_days([("Nifty 500", "2026-12-23", 100), ("Nifty 500", "2026-12-24", 98), ("Nifty IT", "2026-12-23", 100), ("Nifty IT", "2026-12-24", 96)])
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), text="Subject: Cyber Incident Dear Sir, we wish to inform you that the Bank detected unauthorised transactions.")
    filing(db, config, "INFY", "Updates", ist(24, 17), text="Subject: Schedule of Investor Meeting Dear Sir, details.")
    story(db, config, "Adani group shares fall after SEBI order", ist(24, 18))
    story(db, config, "<script>alert(1)</script> Infosys wins AI contract", ist(24, 19), source="mint")
    story(db, config, "AGI Infra shares crash after ED raid", ist(24, 16))
    dashboard = Dashboard(tmp_path, config, PATTERNS, clock=lambda: NOW)
    server = Server(("127.0.0.1", 0), None)
    port = server.server_address[1]
    server.RequestHandlerClass = make_handler(dashboard, port)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()

    def ask(path, method="GET", body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request(method, path, json.dumps(body) if body is not None else None, headers or {})
        reply = connection.getresponse()
        text = reply.read().decode()
        ask.headers = reply.headers
        return reply.status, json.loads(text) if "json" in reply.headers["Content-Type"] else text

    ask.home, ask.dashboard, ask.db = tmp_path, dashboard, db
    yield ask
    server.shutdown()
    server.server_close()
    dashboard.close()
    db.close()


CHANGE = {"X-StockLead": "1"}


def test_every_section_answers(page):
    for name in ("overnight", "feed", "paper", "shares", "health", "market", "options", "status"):
        status, content = page(f"/api/{name}")
        assert status == 200 and content
    status, content = page("/api/overnight")
    assert [e["symbol"] or e["name"] for e in content["sections"]["warnings"]] == ["Adani group", "CSBBANK", "AGIIL"]
    assert page("/api/status")[1]["recorder"]["running"] is True


@pytest.mark.parametrize("query, titles", [
    ("group=Adani", ["Adani group"]), ("theme=ai", ["<script>"]), ("event=raid", ["AGI Infra"]), ("event=bad", ["Adani group", "Cyber", "AGI Infra"]),
    ("company=csb", ["Cyber"]), ("company=Infosys", ["<script>"]), ("company=infosys&routine=1", ["<script>", "Schedule"]), ("kind=filing", ["Cyber"]), ("company=nobody", []),
])
def test_feed_filters(page, query, titles):
    items = page(f"/api/feed?{query}")[1]["items"]
    assert len(items) == len(titles) and all(item["title"].startswith(title) for item, title in zip(items, titles))


def test_feed_shows_past_record_and_standing(page):
    raid = page("/api/feed?event=raid")[1]["items"][0]
    assert raid["history"].startswith("Does not bounce back") and raid["warn"] and raid["standing"]["label"] == "rumour"
    assert raid["action"]["do"] == "later" and raid["action"]["again"] == "2027-01-25"


def test_my_shares_add_warn_remove(page):
    assert page("/api/shares", "POST", {"symbol": "csbbank"}, CHANGE)[0] == 200
    shares = page("/api/shares")[1]["shares"]
    assert shares[0]["symbol"] == "CSBBANK" and shares[0]["bad"][0]["event"] == "cyberattack"
    assert page("/api/overnight")[1]["sections"]["warnings"][0]["owned"] == ["CSBBANK"]
    status = page("/api/status")[1]
    assert (status["mine"], status["bad_shares"], status["open_now"], status["next_open"]) == (["CSBBANK"], ["CSBBANK"], False, "2026-12-28T03:45:00+00:00")
    assert page("/api/shares", "POST", {"symbol": "NOPE"}, CHANGE)[0] == 400
    assert load_shares(page.home) == ["CSBBANK"]
    assert page("/api/shares", "DELETE", {"symbol": "CSBBANK"}, CHANGE)[1]["shares"] == []


def test_my_shares_does_not_claim_days_it_did_not_record(page):
    assert page("/api/shares")[1]["since"] == "2026-12-23T18:30:00+00:00"  # midnight on the first day, not a week ago


def test_other_websites_cannot_read_or_change_anything(page):
    assert page("/api/overnight", headers={"Host": "evil.example"})[0] == 403
    assert page("/api/shares", "POST", {"symbol": "INFY"})[0] == 403
    assert load_shares(page.home) == []
    page("/")
    assert "script-src 'self'" in page.headers["Content-Security-Policy"] and "Access-Control-Allow-Origin" not in page.headers


@pytest.mark.parametrize("path, status", [("/../config.toml", 404), ("/.env", 404), ("/api/none", 404), ("/api/version?id=x", 400), ("/api/version?id=99", 400), ("/api/version", 400), ("/api/update", 400), ("/api/feed?days=x", 400)])
def test_bad_addresses_are_refused(page, path, status):
    assert page(path)[0] == status


def test_the_dashboard_cannot_change_recorded_data(page):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        page.dashboard.db.conn.execute("DELETE FROM items")


def test_the_page_never_inserts_text_as_html():
    script = (WEB / "app.js").read_text(encoding="utf-8")
    assert not any(word in script for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("))
    assert "http://" not in script and "https://" not in script.replace("https?:", "")  # nothing is loaded from elsewhere


def test_market_page(page):
    market = page("/api/market")[1]
    assert market["closes"] == [["2026-12-23", 100.0], ["2026-12-24", 98.0]]
    assert market["change"] == pytest.approx(-0.02) and market["panics"][0]["whole_market"] and market["panics"][0]["sectors"][0][0] == "Nifty IT"
    assert market["holidays"] == [{"day": "2026-12-25", "name": "Christmas"}] and market["next_open"] == "2026-12-28T03:45:00+00:00"
