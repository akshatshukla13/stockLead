import argparse
import asyncio
import logging
import logging.handlers
import sys
from contextlib import contextmanager
from pathlib import Path

import httpx

from stocklead import dashboard, report, telegram_setup
from stocklead.alerts import Alerts
from stocklead.config import data_dir, load_config, load_patterns, load_secrets
from stocklead.db import Database
from stocklead.recorder import Recorder

log = logging.getLogger("stocklead")


@contextmanager
def only_one(path: Path):
    """Hold a lock so two recorders never run on the same data."""
    handle = open(path, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise SystemExit("The recorder is already running.") from None
    try:
        yield
    finally:
        handle.close()


def setup_logging(folder: Path) -> None:
    to_file = logging.handlers.RotatingFileHandler(folder / "recorder.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), to_file])
    # httpx logs full addresses, and Telegram's address contains the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def record(config: dict, home: Path, once: bool) -> int:
    db = Database(home / "stocklead.db")
    http = config["http"]
    async with httpx.AsyncClient(headers={"User-Agent": http["user_agent"]}, timeout=http["timeout_seconds"]) as client:
        alerts = Alerts(client, load_secrets)
        recorder = Recorder(config, db, client, alerts, home)
        try:
            if not once:
                log.info("recording to %s (Telegram warnings %s)", home, "on" if alerts.ready else "off")
                await recorder.run()
                return 0
            print(f"symbol list: {await recorder.refresh_symbols()} companies")
            results = await asyncio.gather(*(recorder.poll(s) for s in recorder.sources), return_exceptions=True)
            for source, result in zip(recorder.sources, results):
                print(f"{source.name:<20} {'FAILED ' + repr(result) if isinstance(result, Exception) else f'{result} new'}")
            return int(any(isinstance(r, Exception) for r in results))
        finally:
            db.close()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="stocklead", description="Record Indian market news and filings")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="record continuously until stopped")
    commands.add_parser("once", help="poll every source once; use this to test a new server")
    commands.add_parser("test-alert", help="send a test message to Telegram")
    commands.add_parser("setup-telegram", help="connect your own Telegram bot, step by step")
    page = commands.add_parser("dashboard", help="open the web page that shows what has been recorded")
    page.add_argument("--port", type=int, help="default is in config.toml")
    page.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    for name, text in (("leads", "list filings that could move a price"), ("status", "show counts, delays and problems"),
                       ("news", "list news tied to a company, business group or theme")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--day", help="YYYY-MM-DD, default today")
        if name == "leads":
            command.add_argument("--all", action="store_true", help="include vaguely titled filings")
        if name == "news":
            command.add_argument("--about", help="a symbol, group, theme or event, such as INFY, Adani, cybersecurity or raid")
            command.add_argument("--bad", action="store_true", help="only bad news and price falls")
            command.add_argument("--all", action="store_true", help="include stories not tied to anything")
    args = parser.parse_args()
    home = data_dir()

    if args.command in ("leads", "status", "news"):
        db = Database(home / "stocklead.db")
        if args.command == "news":
            print(report.news(db, args.day, args.about, args.bad, args.all, load_patterns()["patterns"]))
        else:
            print(report.leads(db, args.day, args.all) if args.command == "leads" else report.status(db, args.day))
        if args.command == "status":
            print(f"Data folder: {home}")
        return
    if args.command == "dashboard":
        config = load_config()
        logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
        return dashboard.serve(home, config, load_patterns()["patterns"], args.port or config["dashboard"]["port"], not args.no_browser)
    if args.command == "setup-telegram":
        raise SystemExit(telegram_setup.main(home / ".env"))
    if args.command == "test-alert":
        raise SystemExit(asyncio.run(_test_alert()))

    setup_logging(home)
    with only_one(home / "recorder.lock"):
        try:
            raise SystemExit(asyncio.run(record(load_config(), home, once=args.command == "once")))
        except KeyboardInterrupt:
            log.info("stopped")


async def _test_alert() -> int:
    async with httpx.AsyncClient(timeout=15) as client:
        alerts = Alerts(client, load_secrets)
        if not alerts.ready:
            print("Telegram is not set up yet. Double-click setup-telegram.cmd.")
            return 1
        sent = await alerts.send("test message, warnings are working")
        print("sent" if sent else "failed, see message above")
        return 0 if sent else 1


if __name__ == "__main__":
    main()
