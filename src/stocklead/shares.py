"""The "My shares" list. The dashboard writes it, and the recorder reads it to send warnings."""

import json
import os
from pathlib import Path

FILE = "my_shares.json"


def load_shares(home: Path) -> list[str]:
    try:
        return [str(symbol) for symbol in json.loads((home / FILE).read_text(encoding="utf-8"))["shares"]]
    except FileNotFoundError:
        return []
    except (ValueError, KeyError, TypeError):
        return []  # a damaged file must not stop the recorder


def save_shares(home: Path, symbols: list[str]) -> None:
    draft = home / f"{FILE}.new"
    draft.write_text(json.dumps({"shares": sorted(set(symbols))}, indent=1), encoding="utf-8")
    os.replace(draft, home / FILE)  # all or nothing, so a crash cannot leave half a list
