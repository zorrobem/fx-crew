"""Paper broker: replays historical 1-minute data as if it were live.

Used to test the live engine end to end (and as the "simulated $2,000 account")
before a real demo connection exists. Same fill model as the backtester.
"""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from ..config import load_instruments
from .base import Broker, ClosedTrade, Position


class PaperBroker(Broker):
    is_demo = True

    def __init__(self, data: dict[str, pd.DataFrame], start: datetime, balance: float = 2000.0):
        self.data = data
        self.inst = load_instruments()
        self.clock = start
        self.balance = balance
        self._open: list[Position] = []
        self._closed: list[ClosedTrade] = []
        self._ids = itertools.count(1)

    # ---- clock ----
    def now(self):
        return self.clock

    def advance(self, minutes: int = 1):
        """Move time forward, checking stops/targets on each new bar."""
        for _ in range(minutes):
            self.clock += timedelta(minutes=1)
            for p in list(self._open):
                bar = self._bar(p.symbol, self.clock - timedelta(minutes=1))
                if bar is None:
                    continue
                spread = self.inst[p.symbol].spread
                if p.side > 0:
                    hit_s, hit_t = bar.low <= p.stop, bar.high >= p.target
                else:
                    hit_s, hit_t = bar.high + spread >= p.stop, bar.low + spread <= p.target
                if hit_s:
                    self._close(p, p.stop, "stop")
                elif hit_t:
                    self._close(p, p.target, "target")

    def _bar(self, symbol, t):
        df = self.data[symbol]
        return df.loc[t] if t in df.index else None

    def _price(self, symbol):
        df = self.data[symbol]
        pos = df.index.searchsorted(self.clock, side="left")
        if pos >= len(df):
            return None
        return float(df["open"].iloc[pos])

    # ---- account ----
    def equity(self):
        return self.balance

    def positions(self):
        return list(self._open)

    def m1_bars(self, symbol, lookback_days):
        df = self.data[symbol]
        return df[(df.index >= self.clock - timedelta(days=lookback_days)) & (df.index < self.clock)]

    def quote_to_usd(self, symbol):
        if self.inst[symbol].quote == "USD":
            return 1.0
        gj, gu = self._price("GBPJPY"), self._price("GBPUSD")
        return gu / gj if gj and gu else 1 / 150

    # ---- orders ----
    def place(self, symbol, side, lots, stop, target, strategy, risk_usd):
        px = self._price(symbol)
        if px is None:
            raise RuntimeError("market closed")
        fill = px + (self.inst[symbol].spread if side > 0 else 0)
        p = Position(str(next(self._ids)), symbol, side, lots, fill, stop, target, self.clock, risk_usd, strategy)
        self._open.append(p)
        return p

    def _close(self, p: Position, px: float, why: str):
        i = self.inst[p.symbol]
        pnl = p.side * (px - p.entry) * i.contract_size * p.lots * self.quote_to_usd(p.symbol) \
            - i.commission_per_lot_rt * p.lots
        self.balance += pnl
        self._open.remove(p)
        ct = ClosedTrade(p, px, self.clock, pnl, why)
        self._closed.append(ct)
        return ct

    def close_all(self, reason, symbol=None):
        out = []
        for p in list(self._open):
            if symbol and p.symbol != symbol:
                continue
            px = self._price(p.symbol) or p.entry
            if p.side < 0:
                px += self.inst[p.symbol].spread
            out.append(self._close(p, px, reason))
        # returned here, so poll_closed() must not report them a second time
        self._closed = [c for c in self._closed if c not in out]
        return out

    def close_symbol(self, symbol, reason):
        return self.close_all(reason, symbol)

    def poll_closed(self):
        out, self._closed = self._closed, []
        return out
