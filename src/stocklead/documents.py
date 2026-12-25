"""Download filings and pull out their text (PDF) or their official data fields (XBRL)."""

import asyncio
import re
import sys
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from defusedxml import ElementTree

from stocklead.models import utcnow

ORDER_AMOUNT = "AmountOfTheOrdersOrContracts"
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class DocumentError(Exception):
    def __init__(self, message: str, retry: bool):
        super().__init__(message)
        self.retry = retry


def xbrl_fields(content: bytes) -> dict[str, str | list[str]]:
    fields: dict[str, str | list[str]] = {}
    for node in ElementTree.fromstring(content).iter():
        value = (node.text or "").strip()
        if not value or "contextRef" not in node.attrib:
            continue
        name = node.tag.rsplit("}", 1)[-1]
        if name in fields:
            earlier = fields[name]
            fields[name] = [*earlier, value] if isinstance(earlier, list) else [earlier, value]
        else:
            fields[name] = value
    return fields


def order_amount(fields: dict) -> float | None:
    """Total rupee value. Companies often enter 0 when they do not disclose it, so 0 means unknown."""
    values = fields.get(ORDER_AMOUNT)
    if values is None:
        return None
    try:
        total = sum(float(v) for v in (values if isinstance(values, list) else [values]))
    except ValueError:
        return None
    return total or None


def first(value: str | list[str] | None) -> str | None:
    return value[0] if isinstance(value, list) else value


async def download(client: httpx.AsyncClient, url: str, settings: dict) -> bytes:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in settings["hosts"]:
        raise DocumentError(f"link is not on an allowed site: {parts.hostname}", retry=False)
    limit = settings["max_megabytes"] * 1024 * 1024
    async with client.stream("GET", url, follow_redirects=False) as response:
        if response.status_code != 200:
            gone = response.status_code in (404, 410)
            # A filing can appear in the feed moments before its file does, so a 404 is worth retrying.
            raise DocumentError(f"HTTP {response.status_code}", retry=gone or response.status_code >= 400)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > limit:
                raise DocumentError(f"larger than {settings['max_megabytes']} MB", retry=False)
    return bytes(body)


async def pdf_text(path: Path, max_pages: int, timeout: float = 60) -> str:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "stocklead.pdftext", str(path), str(max_pages),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, creationflags=_NO_WINDOW)
    try:
        output, errors = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError) as stopped:
        process.kill()
        await process.wait()
        if isinstance(stopped, asyncio.CancelledError):
            raise
        raise DocumentError("PDF took too long to read", retry=False) from None
    if process.returncode != 0:
        last_line = errors.decode("utf-8", "replace").strip().splitlines()[-1:] or ["unknown error"]
        raise DocumentError(f"PDF could not be read: {last_line[0][:200]}", retry=False)
    return output.decode("utf-8", "replace")


def has_text(text: str) -> bool:
    """Scanned PDFs give almost no letters; those need to be read as images later."""
    return len(re.findall(r"[A-Za-z]", text)) >= 200


def retry_time(attempts: int):
    return utcnow() + timedelta(minutes=2 ** attempts)


def prune_files(folder: Path, keep_days: int) -> int:
    cutoff = time.time() - keep_days * 86400
    old = [f for f in folder.glob("*.pdf") if f.stat().st_mtime < cutoff]
    for file in old:
        file.unlink()
    return len(old)
