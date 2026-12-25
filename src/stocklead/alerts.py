import logging
from collections.abc import Callable
from datetime import datetime

import httpx

from stocklead.models import IST, utcnow

log = logging.getLogger("stocklead.alerts")


class Alerts:
    """Talks to Telegram when it is set up. Warnings always go to the log too. Secrets are read each time, so setting it up needs no restart."""

    def __init__(self, client: httpx.AsyncClient, secrets: Callable[[], dict[str, str]]):
        self._client, self._secrets = client, secrets

    def target(self) -> tuple[str | None, str | None]:
        found = self._secrets()
        return found.get("TELEGRAM_BOT_TOKEN"), found.get("TELEGRAM_CHAT_ID")

    @property
    def ready(self) -> bool:
        return all(self.target())

    async def call(self, method: str, wait: float = 15, file: tuple[str, bytes, str] | None = None, **values) -> tuple[str, object]:
        """Ask Telegram something. Returns ("", result), or (what went wrong, None). Never raises, and never shows the address, which includes the token."""
        try:
            body = {"data": values, "files": {"document": file}} if file else {"json": values}
            response = await self._client.post(f"https://api.telegram.org/bot{self.target()[0]}/{method}", timeout=wait, **body)
            return ("", response.json()["result"]) if response.status_code == 200 else (f"HTTP {response.status_code}", None)
        except (httpx.HTTPError, ValueError, KeyError) as error:
            return type(error).__name__, None

    async def _message(self, text: str, **values) -> bool:
        if not self.ready:
            return False
        failed, _ = await self.call("sendMessage", chat_id=self.target()[1], text=text, link_preview_options={"is_disabled": True}, **values)
        if failed:
            log.error("Telegram message failed: %s", failed)
        return not failed

    async def send(self, message: str) -> bool:
        """A warning or alert."""
        log.warning("ALERT: %s", message.replace("\n", " "))
        return await self._message(message, disable_notification=at_night(utcnow()))

    async def reply(self, html: str) -> bool:
        """An answer to something you asked. Everything taken from news or filings must already be escaped."""
        return await self._message(html, parse_mode="HTML")

    async def send_pdf(self, name: str, content: bytes, html: str) -> bool:
        """A PDF with a text below it. Telegram allows 1024 letters there."""
        failed, _ = await self.call("sendDocument", wait=60, file=(name, content, "application/pdf"), chat_id=self.target()[1], caption=html, parse_mode="HTML")
        if failed:
            log.error("Telegram file failed: %s", failed)
        return not failed


def at_night(now: datetime) -> bool:
    """From 10 pm to 7 am messages still arrive, but without a sound."""
    return not 7 <= now.astimezone(IST).hour < 22
