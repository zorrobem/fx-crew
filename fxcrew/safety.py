"""Safety switch ("alpha decay" guard).

Idea taken from the Revelio Trading "ai-trading-contest" repo (Claude's strategy there); this is our
own version. For every setup (strategy + market) we keep a paper record of what EVERY signal would
have made, in R, whether we really took it or not. A new trade is taken only while the sum of the
last WINDOW paper results is above zero. If the setup has fewer than WINDOW finished paper trades,
it is allowed (not enough evidence either way).

The switch can only make the bot trade LESS, never more, so it never loosens risk.
WINDOW was fixed before any results were seen and must not be tuned on backtest results.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import datetime

WINDOW = 100


class SafetySwitch:
    def __init__(self, window: int = WINDOW):
        self.window = window
        self._records: dict[tuple[str, str], list[tuple[datetime, float]]] = defaultdict(list)

    def record(self, strategy: str, symbol: str, closed_at: datetime, r: float) -> None:
        rec = self._records[(strategy, symbol)]
        rec.append((closed_at, r))
        rec.sort(key=lambda x: x[0])

    def clear(self) -> None:
        self._records.clear()

    def recent(self, strategy: str, symbol: str, now: datetime) -> list[float]:
        """Paper results that had finished by `now`, last WINDOW of them."""
        rec = self._records.get((strategy, symbol), [])
        n = bisect_right([t for t, _ in rec], now)
        return [r for _, r in rec[:n]][-self.window:]

    def allows(self, strategy: str, symbol: str, now: datetime) -> bool:
        last = self.recent(strategy, symbol, now)
        return len(last) < self.window or sum(last) > 0
