import os
import sys
import tomllib
from pathlib import Path

from dotenv import dotenv_values

PROJECT_DIR = Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    """Database and secrets live here, outside the OneDrive-synced project folder."""
    if override := os.environ.get("STOCKLEAD_HOME"):
        path = Path(override)
    elif sys.platform == "win32":
        path = Path(os.environ["LOCALAPPDATA"]) / "stockLead"
    else:
        path = Path.home() / ".local" / "share" / "stockLead"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_config(path: Path | None = None) -> dict:
    path = path or Path(os.environ.get("STOCKLEAD_CONFIG", PROJECT_DIR / "config.toml"))
    with open(path, "rb") as handle:
        return tomllib.load(handle)


def load_patterns() -> dict:
    """Event types such as raids: how to recognise them, and what past cases did. Shared by the recorder and the research."""
    with open(PROJECT_DIR / "patterns.toml", "rb") as handle:
        return tomllib.load(handle)


def load_secrets() -> dict[str, str]:
    values = {k: v for k, v in dotenv_values(data_dir() / ".env").items() if v}
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values
