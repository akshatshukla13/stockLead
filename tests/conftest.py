from pathlib import Path

import pytest

from stocklead.config import PROJECT_DIR, load_config
from stocklead.db import Database

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def config():
    return load_config(PROJECT_DIR / "config.toml")


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    yield database
    database.close()


@pytest.fixture
def feed() -> bytes:
    return (FIXTURES / "nse_feed.xml").read_bytes()
