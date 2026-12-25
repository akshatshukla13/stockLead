import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Verdict:
    tier: str
    group: str
    is_update: bool


class TopicRules:
    """Sorts filings by their official heading, before any AI is involved."""

    def __init__(self, topics: list[dict]):
        self._rules = [
            (topic["tier"], topic["group"], re.compile("|".join(topic["match"]), re.I)) for topic in topics
        ]

    def classify(self, topic: str) -> Verdict:
        heading = re.sub(r"\s+", " ", topic).strip()
        is_update = heading.lower().startswith("update-")
        for tier, group, pattern in self._rules:
            if pattern.search(heading):
                return Verdict(tier, group, is_update)
        return Verdict("review", "unclassified", is_update)
