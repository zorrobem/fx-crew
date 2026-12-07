"""Broker interface the engine talks to. Implementations: PaperBroker, CTraderBroker."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pandas as pd


@dataclass
class Position:
    id: str
    symbol: str
    side: int
    lots: float
    entry: float
    stop: float
    target: float
    opened: datetime
    risk_usd: float
    strategy: str


@dataclass
class ClosedTrade:
    position: Position
    exit: float
    closed: datetime
    pnl_usd: float
    reason: str


class Broker:
    is_demo: bool = True

    def now(self) -> datetime: ...
    def equity(self) -> float: ...
    def positions(self) -> list[Position]: ...
    def m1_bars(self, symbol: str, lookback_days: int) -> pd.DataFrame: ...
    def quote_to_usd(self, symbol: str) -> float: ...
    def place(self, symbol: str, side: int, lots: float, stop: float, target: float,
              strategy: str, risk_usd: float) -> Position: ...
    def close_all(self, reason: str) -> list[ClosedTrade]: ...
    def close_symbol(self, symbol: str, reason: str) -> list[ClosedTrade]:
        """Close the bot's positions on one market."""
        ...
    def poll_closed(self) -> list[ClosedTrade]:
        """Trades closed since the last call (stops/targets hit at the broker)."""
        ...
