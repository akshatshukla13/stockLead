"""Match a company name to its NSE symbol. If unsure, return nothing rather than guess."""

import csv
import io
import re
from dataclasses import dataclass

EQUITY_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
SME_URL = "https://nsearchives.nseindia.com/emerge/corporates/content/SME_EQUITY_L.csv"

_DROP_WORDS = {"limited", "ltd", "the", "company", "co", "corporation", "corp", "pvt", "private"}


@dataclass(frozen=True)
class Security:
    symbol: str
    name: str
    series: str
    isin: str


@dataclass(frozen=True)
class Match:
    security: Security
    method: str


def company_key(name: str) -> str:
    words = re.sub(r"[^a-z0-9]+", " ", name.lower().replace("&", " and ").replace("'", "")).split()
    return " ".join(word for word in words if word not in _DROP_WORDS)


def parse_master(text: str) -> list[Security]:
    rows = csv.reader(io.StringIO(text))
    header = [column.strip().upper().replace("_", " ") for column in next(rows)]
    at = {name: header.index(name) for name in ("SYMBOL", "NAME OF COMPANY", "SERIES")}
    isin_at = next(i for i, column in enumerate(header) if column.startswith("ISIN"))
    return [
        Security(row[at["SYMBOL"]].strip(), row[at["NAME OF COMPANY"]].strip(), row[at["SERIES"]].strip(), row[isin_at].strip())
        for row in rows
        if len(row) > isin_at and row[at["SYMBOL"]].strip()
    ]


class SymbolBook:
    def __init__(self, securities: list[Security], aliases: dict[str, str] | None = None):
        self.by_symbol = {s.symbol: s for s in securities}
        self.by_isin = {s.isin: s for s in securities}
        self._by_key: dict[str, Security | None] = {}
        for security in securities:
            key = company_key(security.name)
            clash = key in self._by_key and self._by_key[key] != security
            self._by_key[key] = None if clash else security
        self._aliases = dict(aliases or {})  # company key -> ISIN, learned from XBRL filings

    def __len__(self) -> int:
        return len(self.by_symbol)

    def learn(self, company: str, isin: str) -> None:
        self._aliases[company_key(company)] = isin

    def match(self, company: str, link: str = "") -> Match | None:
        key = company_key(company)
        by_name = self._by_key.get(key)
        method = "name"
        if by_name is None and key in self._aliases:
            by_name, method = self.by_isin.get(self._aliases[key]), "alias"
        by_file = self._from_filename(link)
        if by_name and by_file and by_name != by_file:
            return None
        if by_name:
            return Match(by_name, method)
        return Match(by_file, "filename") if by_file else None

    def match_xbrl(self, isin: str | None, symbol: str | None) -> Match | None:
        security = self.by_isin.get(isin or "") or self.by_symbol.get(symbol or "")
        return Match(security, "xbrl") if security else None

    def _from_filename(self, link: str) -> Security | None:
        # NSE names PDFs SYMBOL_ddmmyyyyhhmmss_title.pdf
        found = re.match(r"([A-Z0-9&-]+)_\d{14}_", link.rsplit("/", 1)[-1])
        return self.by_symbol.get(found.group(1)) if found else None
