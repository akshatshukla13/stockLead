"""Answers what you send to your Telegram bot, such as /list or "TCS".

Only your own chat gets an answer. The answers come from the same code as the dashboard pages and only read. The one exception is
/update, which does what "New update" does. Nothing here can place an order or change a setting.
"""

import asyncio
import logging
import re
import time
from datetime import datetime
from html import escape, unescape
from pathlib import Path

import httpx

from stocklead.actions import BUY, LATER, SKIP, WAIT, words
from stocklead.alerts import Alerts
from stocklead.dashboard import MAX_FEED_SAVED, BadRequest, Dashboard
from stocklead.models import IST, clock, from_text, utcnow
from stocklead.telegram_setup import setup_running

log = logging.getLogger("stocklead.phone")
COMMANDS = {"update": "Check every source now", "list": "Potential buys, and what not to buy now", "ai": "PDF of the potential buys with all reasons, for your AI", "news": "Latest important news. Add a name: /news TCS",
            "shares": "News about my shares", "paper": "Paper trades: gain or loss so far", "market": "Nifty 500 and sectors", "status": "Is everything working?", "help": "What you can ask"}
SAME = {"start": "help", "hi": "help", "hello": "help", "buy": "list", "buys": "list", "refresh": "update", "share": "shares", "trades": "paper", "pdf": "ai"}
LONGEST = 3800  # Telegram refuses messages over 4096 characters


def understand(text: str) -> tuple[str, str]:
    """(command, the rest). A message that is not a command is taken as a name to look up."""
    first, _, rest = text.strip().partition(" ")
    name = first.lower().lstrip("/").partition("@")[0].strip("?!.,")
    name = SAME.get(name, name)
    if name in COMMANDS:
        return name, re.sub(r"^(about|on|of|for)\s+", "", rest.strip(), flags=re.I)[:60]
    return ("help", "") if first.startswith("/") else ("news", text.strip()[:60])


class Phone:
    def __init__(self, home: Path, config: dict, patterns: list[dict], alerts: Alerts, client: httpx.AsyncClient, now=utcnow):
        self.home, self.alerts, self.client, self.now, self.config = home, alerts, client, now, config
        self.pages = Dashboard(home, config, patterns, now)
        self.checks: set[asyncio.Task] = set()  # updates that are still running

    def close(self) -> None:
        self.pages.close()

    # --- listening -----------------------------------------------------------
    async def listen_forever(self) -> None:
        token_seen, offset, working = None, 0, True
        while True:
            token, chat = self.alerts.target()
            if not token or not chat or setup_running(self.home):  # while the setup runs, the code you send is for the setup
                await asyncio.sleep(5)
                continue
            if token != token_seen:
                failed, _ = await self.alerts.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS.items()], scope={"type": "chat", "chat_id": chat})
                token_seen, offset = (None if failed else token), 0
            failed, updates = await self.alerts.call("getUpdates", wait=40, offset=offset, timeout=25, allowed_updates=["message"])
            if failed:
                if working:
                    log.warning("cannot read Telegram messages (%s), trying again every 30 seconds", failed)
                working = False
                await asyncio.sleep(30)
                continue
            if not working:
                log.info("reading Telegram messages again")
            working = True
            if updates:
                offset = updates[-1]["update_id"] + 1
                await self.handle(updates, chat)

    async def handle(self, updates: list[dict], chat: str) -> None:
        """Answer each different message once, and only those from your own chat."""
        messages = [u.get("message") or {} for u in updates]
        for text in dict.fromkeys(m["text"] for m in messages if m.get("text") and str(m["chat"]["id"]) == chat):
            command, about = understand(text)
            log.info("Telegram: /%s", command)
            try:
                if command == "update":
                    await self._update()
                elif command == "ai":
                    await self._ai()
                else:
                    await self.alerts.reply(await self._read(getattr(self, f"say_{command}"), about))
            except BadRequest as error:
                await self.alerts.reply(escape(str(error)))
            except Exception:  # one bad answer must not stop the others
                log.exception("no answer to /%s", command)
                await self.alerts.reply("Something went wrong with that one. The details are in the log on your PC.")

    async def _read(self, job, *values):
        """Run in a thread, so the recorder never waits for an answer."""
        return await asyncio.to_thread(job, *values)

    def _page(self, name: str, method: str = "GET", **query) -> dict:
        return self.pages.answer(method, f"/api/{name}", query, query)

    async def _update(self) -> None:
        await self._read(lambda: self._page("update", "POST"))
        await self.alerts.reply("Checking every source now. This usually takes a few seconds, at most a minute.")
        check = asyncio.create_task(self._finish_update())  # on its own, so you can ask other things meanwhile
        self.checks.add(check)
        check.add_done_callback(self.checks.discard)

    async def _finish_update(self) -> None:
        try:
            limit = time.monotonic() + 90
            while not (progress := await self._read(lambda: self._page("update")))["done"] and time.monotonic() < limit:
                await asyncio.sleep(2)
            await self.alerts.reply(self.updated(progress))
        except Exception:
            log.exception("the update could not be followed")
            await self.alerts.reply("The check was started, but I could not see how it ended. Try /list.")

    async def _ai(self) -> None:
        """The potential buys as a PDF, with a question to copy. No AI is asked here."""
        from stocklead import ai_file  # loaded only now, so a fault in the PDF library cannot stop the other answers

        await self.alerts.call("sendChatAction", chat_id=self.alerts.target()[1], action="upload_document")
        content = await self._read(ai_file.collect, self.pages, self.now())
        await ai_file.add_prices(self.client, content)
        pdf = await self._read(ai_file.make_pdf, content)
        names = [*(_short(b["entry"]["name"]) for b in content["buys"]), *map(_short, content["more"])]
        told = f"<b>{_count(len(names), 'potential buy')}</b>: {_names(names, 8)}." if names else "<b>No potential buys right now.</b> The file lists what to watch instead."
        caption = f"{told}\n\nGive this file to your AI. Tap the question to copy it:\n<code>{escape(ai_file.SHORT_QUESTION)}</code>"
        if not await self.alerts.send_pdf(f"stockLead {self.now().astimezone(IST):%Y-%m-%d %H-%M}.pdf", pdf, caption):
            await self.alerts.reply("The PDF is made, but Telegram did not take it. Send /ai again in a minute.")

    # --- answers ---------------------------------------------------------------
    def updated(self, progress: dict) -> str:
        found, missed = progress.get("changes") or {}, [*progress["waiting"], *progress["failed"]]
        lines = [f"<b>Updated at {clock(self.now())}</b>"]
        if found:
            brought = [_count(found["filings"], "filing"), _count(found["news"], "news story", "news stories")]
            lines.append(f"This check brought {' and '.join(brought)}." if found["filings"] or found["news"] else "Nothing new since the last check.")
            for title, names in (("New potential buys", found["buy"]), ("New: don't buy now, buy later", found["later"]), ("No longer a potential buy", found["no_longer_buy"])):
                if names:
                    lines.append(f"{title}: {_names([_short(n) for n in names])}.")
        if missed:
            lines.append(f"No answer from {len(missed)} of {progress['sources']} sources: {_names([m.replace('_', ' ') for m in missed])}. They are tried again automatically.")
        return _fit([*lines, "", "/list shows what to do."])

    def say_list(self, about: str = "") -> str:
        page, now = self._page("overnight"), self.now()
        end, collected = from_text(page["to"]), page["counts"]["collected"]
        lines = [f"<b>For the market open on {_day(end)}, {clock(end)}</b>",
                 f"Since {_when(page['from'], now)}: {_count(collected.get('filing', 0), 'filing')}, {_count(collected.get('news', 0), 'news story', 'news stories')}."]
        groups: dict[str, list[dict]] = {}
        entries = [e for section in page["sections"].values() for e in section if e["action"]]
        for entry in sorted(entries, key=lambda e: (BUY, LATER, WAIT, SKIP).index(e["action"]["do"])):
            groups.setdefault(words(entry["action"]), []).append(entry)
        for action, found in groups.items():
            do = found[0]["action"]["do"]
            if do == SKIP:
                continue
            lines += ["", f"<b>{escape(action)} ({len(found)})</b>"]
            if do == WAIT:
                lines.append(_names([_short(e["name"]) for e in found]) + ". Not confirmed by a filing yet.")
                continue
            for entry in found[:15]:
                told = next((d for d in entry["developments"] if (d["action"] or {}).get("do") == do), entry["developments"][0])
                standing = told["standing"]["label"]
                facts = [told["label"] or "bad news", _crore(told["amount"]) if do == BUY else standing if standing in ("confirmed", "denied", "rumour") else "", f"trades only {_crore(entry['thin'])} a day, so no paper trade" if entry.get("thin") else ""]
                lines.append(f"• {escape(_short(entry['name']))}: {_link(', '.join(f for f in facts if f), told['reports'][0]['link'])}")
            if len(found) > 15:
                lines.append(f"and {len(found) - 15} more on the dashboard")
            if do == BUY:
                past = {d["label"]: d["history"] for e in found for d in e["developments"] if (d["action"] or {}).get("do") == BUY and d["history"]}
                lines += [f"<i>Past record, {escape(label)}: {escape(history)}</i>" for label, history in past.items()]
        if not any(do in (BUY, LATER) for do in (e["action"]["do"] for e in entries)):
            lines += ["", "Nothing to buy and no bad news so far."]
        return _fit([*lines, "", "Paper trades only."])

    def say_news(self, about: str = "") -> str:
        now = self.now()
        if not about:
            latest = {}  # one line for each company's news, however many papers wrote about it
            for row in self._page("feed")["items"]:
                if row["action"] and row["action"]["do"] != SKIP:
                    latest.setdefault((row["companies"][0]["symbol"] if row["companies"] else row["company"], row["event"]), row)
            rows = list(latest.values())
            return _fit(["<b>Latest important news today</b>", *(_story(r, now) for r in rows[:8]), *([] if rows else ["Nothing important yet today."]), "", "For one company, send its name, such as TCS."])
        title, rows = self._search(about)
        if not rows:
            return f"No news about {escape(title)} in the last 7 days.\n\n/help shows what you can ask."
        more = [f"and {len(rows) - 8} more on the dashboard"] if len(rows) > 8 else []
        return _fit([f"<b>{escape(title)}, last 7 days</b>", *(_story(r, now) for r in rows[:8]), *more])

    def _search(self, about: str) -> tuple[str, list[dict]]:
        """News about an exact symbol, a business group, a theme, an event such as a raid, or else any company name or headline with these words."""
        wanted, names, options = about.lower(), self.pages.reviewer.names, self._page("options")
        feed = lambda **query: self._page("feed", days="7", **query)["items"]  # noqa: E731
        if (symbol := about.upper()) in names:
            return f"{_short(names[symbol])} ({symbol})", [r for r in feed(company=symbol) if symbol in {c["symbol"] for c in r["companies"]}]
        for kind, choices in (("group", {g.lower(): g for g in options["groups"]}), ("theme", {t.lower(): t for t in options["themes"]}),
                              ("event", {n.lower(): e["name"] for e in options["events"] for n in (e["name"], e["name"].replace("_", " "), e["label"])})):
            if found := choices.get(wanted) or choices.get(wanted.removesuffix("s")):
                return about, feed(**{kind: found})
        starts = re.compile(rf"\b{re.escape(wanted)}", re.I)  # "tata" is Tata Motors, but "ata" is not
        with self.pages.lock:
            rows = self.pages.feed({"days": "7"}, MAX_FEED_SAVED)["items"]
        return about, [r for r in rows if any(starts.search(n) for n in (r["title"], r["company"] or "", *(c["name"] for c in r["companies"]), *(c["symbol"] for c in r["companies"])))]

    def say_shares(self, about: str = "") -> str:
        page, now = self._page("shares"), self.now()
        if not page["shares"]:
            return "You have not added any shares yet. Add them on the dashboard, on the page My shares."
        lines = [f"<b>News about your shares since {_when(page['since'], now)}</b>"]
        for share in page["shares"]:
            lines += ["", f"<b>{escape(_short(share['name']))}</b>"]
            lines += [f"⚠ Bad news, {_when(d['at'], now)}: {_link(d['title'], d['reports'][0]['link'])}" for d in share["bad"][:4]]
            lines += [f"• {_when(d['at'], now)}: {_link(d['title'], d['reports'][0]['link'])}" for d in share["rest"][:3]]
            if not share["bad"]:
                lines.append("No bad news.")
        return _fit(lines)

    def say_paper(self, about: str = "") -> str:
        page, rules = self._page("paper"), self.config["paper"]
        lines = ["<b>Paper trades</b> (no real money)"]
        for kind, title in (("open", "Buying at market open"), ("news", "Buying right after the news"), ("later", "Buying 20 trading days after bad news")):
            test = page["tests"][kind]
            lines += ["", f"<b>{title}</b>"]
            if not test["trades"]:
                lines.append("No finished trades yet.")
                continue
            better = "better" if test["beat"] > 0 else "worse"
            lines += [f"{_count(test['trades'], 'trade')} finished" + (f" of the {page['needed'][0]} needed." if kind == "open" else "."),
                      f"Average after costs: {_percent(test['own'])}, or {_rupees(test['own'] * rules['rupees_per_trade'])} on each ₹{rules['rupees_per_trade']:,}.",
                      f"That is {abs(test['beat']):.1%} {better} than the Nifty 500."]
        recent = [(t, o) for t in page["trades"] if not t["practice"] for o in t["outcomes"] if (o["delay"], o["day"]) == (0, t["sells"][0]["day"])]
        if recent:
            lines += ["", "<b>Latest</b>", *(f"• {escape(_short(t['name']))}, {_day(datetime.fromisoformat(t['day']))}: {_percent(o['own'])}{'' if o['final'] else ' so far'}"
                                             for t, o in sorted(recent, key=lambda r: r[0]["day"], reverse=True)[:8])]
        if page["coming"]:
            bought, thin = [_short(c["name"]) for c in page["coming"] if not c["thin"]], [_short(c["name"]) for c in page["coming"] if c["thin"]]
            lines += ["", f"<b>At the open on {_day(from_text(page['next_open']))}</b>", f"To buy: {_names(bought)}." if bought else "Nothing to buy so far."]
            lines += [f"Left out, too little trading: {_names(thin)}."] if thin else []
        return _fit(lines)

    def say_market(self, about: str = "") -> str:
        page = self._page("market")
        if not page["latest"]:
            return "No market figures yet."
        sectors = [s for s in page["sectors"] if s["change"] is not None]
        show = lambda rows: ", ".join(f"{escape(s['name'].removeprefix('Nifty '))} {_percent(s['change'])}" for s in rows)  # noqa: E731
        lines = [f"<b>Nifty 500: {_percent(page['change'])}</b> on {_day(datetime.fromisoformat(page['latest']))}{', so far' if page['open_now'] else ''}"]
        if len(sectors) > 5:
            lines += [f"Strongest: {show(sectors[:-4:-1])}", f"Weakest: {show(sectors[:3])}"]
        opens = from_text(page["next_open"])
        return "\n".join([*lines, "", "The market is open now." if page["open_now"] else f"Next open: {_day(opens)}, {clock(opens)}."])

    def say_status(self, about: str = "") -> str:
        page, now = self._page("health"), self.now()
        bad = [s["source"].replace("_", " ") for s in page["sources"] if s["problem"]]
        with self.pages.lock:  # in SQLite the other columns come from the row with the highest id
            last = self.pages.db.conn.execute("SELECT source, ok, MAX(id) FROM polls GROUP BY source").fetchall()
        missed = [name for name in (r["source"].replace("_", " ") for r in last if not r["ok"]) if name not in bad]
        new = sum(s["new_items"] or 0 for s in page["sources"])
        lines = ["<b>The recorder is running</b>" if page["recorder"]["running"] else "<b>The recorder has not checked anything for 10 minutes</b>",
                 f"Last check: {_when(page['recorder']['last'], now)}.", f"Last 24 hours: {_count(new, 'new item')} from {len(page['sources'])} sources."]
        lines += [f"No answer at the last try: {_names(missed)}. Tried again automatically."] if missed else []
        lines += [f"⚠ {escape(p.replace('_', ' '))}" for p in page["problems"][:6]] + [escape(m) for m in page["missing"]]
        lines += [] if page["problems"] or missed else ["All sources are working."]
        return _fit(lines)

    def say_help(self, about: str = "") -> str:
        return "\n".join(["<b>What you can ask</b>", *(f"/{c}  {escape(d)}" for c, d in COMMANDS.items()), "",
                          "You can also just send a name, such as <b>TCS</b>, <b>Adani</b> or <b>raid</b>.", "I answer only while the recorder is running on your PC."])


# --- wording ------------------------------------------------------------------
def _story(row: dict, now: datetime) -> str:
    action = f"\n   <b>{escape(words(row['action']))}</b>" if row["action"] else ""
    names = ", ".join(c["symbol"] for c in row["companies"][:3])
    return f"• {_when(row['at'], now)}{', ' + escape(names) if names else ''}: {_link(row['title'], row['link'])}{action}"


def _link(title: str, address: str | None) -> str:
    title = escape(title if len(title) <= 160 else title[:157].rstrip() + "...")
    return f'<a href="{escape(address)}">{title}</a>' if (address or "").startswith("https://") else title


def _names(names: list[str], most: int = 12) -> str:
    return escape(", ".join(names[:most])) + (f" and {len(names) - most} more" if len(names) > most else "")


def _short(name: str) -> str:
    """"RHI MAGNESITA INDIA LIMITED" becomes "Rhi Magnesita India", and "NTPC Limited" becomes "NTPC"."""
    return re.sub(r"\s+(limited|ltd\.?)$", "", name.title() if name.isupper() and " " in name else name, flags=re.I)


def _count(number: int, one: str, many: str | None = None) -> str:
    return f"{number:,} {one if number == 1 else many or one + 's'}"


def _percent(change: float) -> str:
    shown = round(change * 100, 1)
    return f"{shown:+.1f}%".replace("-", "−") if shown else "0.0%"


def _rupees(amount: float) -> str:
    return f"{'gained' if amount >= 0 else 'lost'} ₹{abs(amount):,.0f}"


def _crore(amount: float | None) -> str:
    return f"₹{amount / 1e7:,.1f} crore".replace(".0 crore", " crore") if amount else ""


def _day(at: datetime) -> str:
    return f"{at.astimezone(IST):%a} {at.astimezone(IST).day} {at.astimezone(IST):%b}"


def _when(at: str | None, now: datetime) -> str:
    moment = from_text(at)
    if not moment:
        return "never"
    return clock(moment) if moment.astimezone(IST).date() == now.astimezone(IST).date() else f"{_day(moment)}, {clock(moment)}"


def _fit(lines: list[str]) -> str:
    """Whole lines only, so a cut never breaks a link."""
    size, kept = 0, []
    for line in lines:
        size += len(unescape(re.sub(r"<[^>]+>", "", line))) + 1
        if size > LONGEST:
            return "\n".join([*kept, "The rest is on the dashboard."])
        kept.append(line)
    return "\n".join(kept)
