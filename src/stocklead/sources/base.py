from datetime import datetime
from typing import Protocol

from stocklead.models import Item


class Source(Protocol):
    """Anything that can be polled. A US source only needs to provide these."""

    name: str
    kind: str
    url: str

    def interval(self, now: datetime) -> float: ...

    def parse(self, content: bytes) -> list[Item]: ...
