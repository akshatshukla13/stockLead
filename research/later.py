"""After bad news about one company, did it help to wait before buying? Uses the trades saved by `study.py report`.

Each day counts once. Returns are over the Nifty 500, after costs.
"""

import json
import statistics
from collections import defaultdict

from collect import cache_dir
from study import COST
from stocklead.config import load_patterns

SPANS = ((0, 20), (5, 20), (20, 40), (20, 60))  # trading days waited before buying, and the day of selling


def after_waiting(trades: list[dict], wait: int, sell: int) -> list[float]:
    """The return from buying after `wait` trading days, one average per news day."""
    days = defaultdict(list)
    for trade in trades:
        returns = trade["returns"]
        if str(sell) in returns and (not wait or str(wait) in returns):
            start = 1 + returns[str(wait)] + COST if wait else 1.0
            days[trade["signal"]].append((1 + returns[str(sell)] + COST) / start - 1 - COST)
    return [statistics.mean(values) for values in days.values()]


def main() -> None:
    saved = json.loads((cache_dir().parent / "trades.json").read_text(encoding="utf-8"))
    names = [p["name"] for p in load_patterns()["patterns"] if p.get("warn")]
    for name in [*names, "all together"]:
        trades = [t for n in names for t in saved[n]] if name == "all together" else saved[name]
        print(name)
        for wait, sell in SPANS:
            values = after_waiting(trades, wait, sell)
            if len(values) >= 8:
                error = statistics.stdev(values) / len(values) ** 0.5
                print(f"  wait {wait:>2} days, sell on day {sell}: {statistics.mean(values):+.1%} (give or take {error:.1%}, {len(values)} days)")


if __name__ == "__main__":
    main()
