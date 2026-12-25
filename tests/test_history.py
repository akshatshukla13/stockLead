import asyncio
from datetime import timedelta

import httpx
import pytest

from helpers import filing, ist, story
from stocklead.history import REQUEST, History, ask_for_update, asked_at, changes, summarise
from stocklead.models import to_text, utcnow
from test_dashboard import CHANGE, NOW, page  # noqa: F401
from test_recorder import make

BIG_ORDER = "Subject: Receipt of work order worth Rs. 500 crore Dear Sir, details."


def pages(title="A", checked="1"):
    overnight = {"from": "x", "sections": {"good": [{"title": title}]}, "ahead": [], "missing": [], "made_at": checked}
    return {"overnight": overnight, "feed": {"items": []}, "shares": {"shares": [], "since": checked}, "market": {}, "health": {"last": checked}, "status": {}}


# --- the saved versions ----------------------------------------------------------
def test_versions_are_kept_newest_first_and_the_oldest_go(tmp_path):
    history = History(tmp_path / "history.db", keep=2)
    ids = [history.add(ist(24, hour), pages(f"at {hour}"), {"hour": hour})[0] for hour in (9, 10, 11)]
    assert [v["summary"]["hour"] for v in history.list()] == [11, 10]
    assert history.get(ids[0]) is None and history.get(ids[2]) == {"made_at": to_text(ist(24, 11)), "pages": pages("at 11")}
    history.close()


def test_the_same_content_is_not_saved_twice(tmp_path):
    history = History(tmp_path / "history.db", keep=9)
    first = history.add(ist(24, 9), pages(checked="09:00"), {})
    assert history.add(ist(24, 10), pages(checked="10:00"), {}) == (first[0], False)  # only the time of the check differs
    assert history.add(ist(24, 11), pages("B"), {})[1] is True
    history.close()


def test_changes_name_what_is_new():
    before = {"from": "a", "buy": [["KEC", "KEC"], ["INFY", "Infosys"]], "later": [], "wait": [], "filings": 5, "news": 9}
    after = {"from": "a", "buy": [["KEC", "KEC"], ["NTPC", "NTPC"]], "later": [["CSBBANK", "CSB Bank"]], "wait": [], "filings": 7, "news": 9}
    assert changes(before, after) == {"new_list": False, "buy": ["NTPC"], "later": ["CSB Bank"], "no_longer_buy": ["Infosys"], "filings": 2, "news": 0}
    next_night = changes(before, {**after, "from": "b"})
    assert next_night["new_list"] and next_night["filings"] == 7 and next_night["no_longer_buy"] == []


def test_a_half_written_request_is_ignored(tmp_path):
    assert asked_at(tmp_path) is None
    (tmp_path / REQUEST).write_text("", encoding="utf-8")
    assert asked_at(tmp_path) is None
    ask_for_update(tmp_path, NOW)
    assert asked_at(tmp_path) == NOW


# --- the recorder's part -----------------------------------------------------------
def test_the_recorder_acts_on_a_request_once_and_ignores_an_old_one(config, db, tmp_path):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(200))
    assert recorder.check_update() is False
    ask_for_update(tmp_path, utcnow() - timedelta(minutes=3))
    assert recorder.check_update() is False and not any(e.is_set() for e in recorder._wake.values())
    ask_for_update(tmp_path, utcnow())
    assert recorder.check_update() is True and all(e.is_set() for e in recorder._wake.values())
    assert recorder.check_update() is False


@pytest.mark.parametrize("status, polls", [(200, 2), (500, 1)])
def test_a_request_wakes_a_waiting_source_but_not_one_that_refused(config, db, tmp_path, feed, status, polls):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(status, content=feed))

    async def run():
        task = asyncio.create_task(recorder.poll_forever(recorder.sources[0]))
        await asyncio.sleep(0.2)
        ask_for_update(tmp_path, utcnow())
        recorder.check_update()
        await asyncio.sleep(0.2)
        task.cancel()

    asyncio.run(run())
    assert db.conn.execute("SELECT COUNT(*) FROM polls").fetchone()[0] == polls


def test_google_searches_are_not_repeated_too_soon(config, db, tmp_path):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(200))
    for name, age in (("google_raids", 30), ("google_adani", 200), ("mint", 30)):
        db.log_poll(name, utcnow() - timedelta(seconds=age), True, 200, 1, 0, 1)
    ask_for_update(tmp_path, utcnow())
    recorder.check_update()
    assert [recorder._wake[name].is_set() for name in ("google_raids", "google_adani", "mint")] == [False, True, True]


def test_google_searches_go_one_at_a_time_and_a_restart_does_not_repeat_them(config, db, tmp_path):
    config["news"]["seconds_between_searches"] = 0.05
    busy, most, asked = [0], [0], []

    async def answer(request):
        asked.append(str(request.url))
        busy[0] += 1
        most[0] = max(most[0], busy[0])
        await asyncio.sleep(0.01)
        busy[0] -= 1
        return httpx.Response(429)

    recorder = make(config, db, tmp_path, answer)
    db.log_poll("google_raids", utcnow() - timedelta(seconds=30), True, 200, 1, 0, 1)

    async def run():
        jobs = [asyncio.create_task(recorder.poll_forever(s)) for s in recorder.sources if s.name.startswith("google_")]
        await asyncio.sleep(0.7)
        for job in jobs:
            job.cancel()

    asyncio.run(run())
    assert most[0] == 1 and len(asked) == len(config["news"]["searches"]) - 1


def test_a_search_made_just_before_the_click_counts_as_checked(page):  # noqa: F811
    page("/api/update", "POST", {}, CHANGE)
    page.db.log_poll("google_raids", NOW - timedelta(seconds=30), True, 200, 1, 0, 1)
    page.db.log_poll("google_adani", NOW - timedelta(seconds=300), True, 200, 1, 0, 1)
    page.db.log_poll("mint", NOW + timedelta(seconds=1), False, None, 0, 0, 1, "timeout")
    progress = page("/api/update")[1]
    assert "google_raids" not in progress["waiting"] and "google_adani" in progress["waiting"] and progress["failed"] == ["mint"]


def test_the_market_figures_report_back(config, db, tmp_path):
    recorder = make(config, db, tmp_path, lambda request: httpx.Response(503))  # an update ends even if NSE does not answer

    async def run():
        ask_for_update(tmp_path, utcnow())
        recorder.check_update()
        task = asyncio.create_task(recorder.market_forever())
        await asyncio.sleep(0.2)
        task.cancel()

    asyncio.run(run())
    assert db.conn.execute("SELECT market_at FROM updates").fetchone()[0]


# --- the whole click -----------------------------------------------------------------
def everything_checked(page, at, failed=None):  # noqa: F811
    """What the recorder does after a request."""
    news = page.dashboard.config["news"]
    for name in ["nse", *news["feeds"], *news["searches"]]:
        page.db.log_poll(name, at, name != failed, 403 if name == failed else 200, 1, 1, 1)
    page.db.finish_market_update(at)


def test_new_update_keeps_the_version_before_it(page, config):  # noqa: F811
    shown_before = {name: page(f"/api/{name}")[1] for name in ("overnight", "shares", "market", "health")}
    status, started = page("/api/update", "POST", {}, CHANGE)
    assert status == 200 and started["added"] and asked_at(page.home) == NOW
    progress = page("/api/update")[1]
    assert not progress["seen"] and not progress["done"] and len(progress["waiting"]) == progress["sources"] == 19

    page.db.add_update(NOW)
    filing(page.db, config, "KEC", "Bagging/Receiving of orders/contracts", NOW - timedelta(minutes=1), text=BIG_ORDER)
    everything_checked(page, NOW)
    progress = page("/api/update")[1]
    assert progress["seen"] and progress["done"] and progress["waiting"] == progress["failed"] == []
    assert progress["changes"]["buy"] == ["KEC International Limited"] and progress["changes"]["filings"] == 1 and progress["version"] == started["version"]

    listed = page("/api/history")[1]
    assert [(v["id"], v["kind"], len(v["summary"]["later"])) for v in listed["versions"]] == [(started["version"], "update", 3)] and listed["kept"] == 300
    old = page(f"/api/version?id={started['version']}")[1]
    assert set(old["pages"]) == {"overnight", "feed", "shares", "market", "health", "status"} and old["older"] is old["newer"] is None
    for name, content in shown_before.items():
        assert old["pages"][name] == content
    assert "KEC" not in str(old["pages"]) and "KEC" in str(page("/api/overnight")[1])


def test_a_source_that_refuses_does_not_hold_up_the_update(page):  # noqa: F811
    page("/api/update", "POST", {}, CHANGE)
    page.db.add_update(NOW)
    page.db.log_poll("mint", NOW - timedelta(minutes=1), False, 403, 0, 0, 1)
    for name in ["nse", *page.dashboard.config["news"]["feeds"], *page.dashboard.config["news"]["searches"]]:
        if name != "mint":
            page.db.log_poll(name, NOW, True, 200, 1, 0, 1)
    assert page("/api/update")[1]["done"] is False  # the market figures are still missing
    page.db.finish_market_update(NOW)
    progress = page("/api/update")[1]
    assert progress["done"] and progress["failed"] == ["mint"]


def test_an_update_ends_after_a_minute_whatever_is_missing(page):  # noqa: F811
    page("/api/update", "POST", {}, CHANGE)
    page.dashboard.now = lambda: NOW + timedelta(seconds=61)
    assert page("/api/update")[1]["done"] is True


def test_when_an_update_is_refused(page):  # noqa: F811
    assert page("/api/update", "POST", {})[0] == 403  # another website cannot start one
    assert page("/api/update", "POST", {}, CHANGE)[0] == 200
    status, answer = page("/api/update", "POST", {}, CHANGE)
    assert status == 400 and "Try again in 60 seconds" in answer["error"]
    page.dashboard.now = lambda: NOW + timedelta(seconds=61)
    assert page("/api/update", "POST", {}, CHANGE)[1]["added"] is False  # nothing changed, so no second copy
    page.dashboard.now = lambda: NOW + timedelta(minutes=30)
    status, answer = page("/api/update", "POST", {}, CHANGE)
    assert status == 400 and "The recorder is stopped" in answer["error"]
    assert len(page("/api/history")[1]["versions"]) == 1


def test_morning_lists_are_in_the_history_too(page):  # noqa: F811
    page("/api/update", "POST", {}, CHANGE)
    morning = page("/api/overnight")[1]
    page.db.save_overnight(ist(28, 0).date(), ist(28, 8, 30), {**morning, "made_at": to_text(ist(28, 8, 30))})
    first, second = page("/api/history")[1]["versions"]
    assert (first["id"], first["kind"], second["kind"]) == ("2026-12-28", "morning", "update") and first["changes"]["filings"] == 0
    old = page("/api/version?id=2026-12-28")[1]
    assert list(old["pages"]) == ["overnight"] and old["older"] == second["id"] and old["newer"] is None


def test_the_summary_sorts_by_action():
    entry = lambda symbol, do: {"symbol": symbol, "name": symbol, "action": {"do": do} if do else None}  # noqa: E731
    content = {"from": "x", "sections": {"good": [entry("A", "buy"), entry("B", "wait"), entry("C", "skip")], "warnings": [entry("D", "later")], "other": [entry("E", None)]}, "counts": {"collected": {"filing": 4}}}
    assert summarise(content) == {"buy": [["A", "A"]], "later": [["D", "D"]], "wait": [["B", "B"], ["C", "C"]], "from": "x", "filings": 4, "news": 0}
