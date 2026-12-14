"""Shadow broker for the watch-only forward test.

Wraps the real (watch-only) broker: prices, bars and the clock come from it, but NO order is ever sent.
Every order the RiskManager approves becomes a simulated position at the live bid/ask, checked every
minute against the new 1-minute bars (stop first if both are hit in one bar, as in the backtester), and
closed by the engine's usual rules (end of day, major news, kill switch). Results go to the watch
journal, so the forward test is judged on the same rules as the backtest.

Open simulated positions are saved to state/shadow_positions.json so a restart does not lose them.
"""
from __future__ import annotations

import itertools
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from ..config import load_instruments
from .base import Broker, ClosedTrade, Position


class ShadowBroker(Broker):
    def __init__(self, real: Broker, balance: float, state_file: Path | None = None):
        self.real = real
        self.inst = load_instruments()
        self.balance = balance
        self.state_file = state_file
        self._open: list[Position] = []
        self._closed: list[ClosedTrade] = []
        self._ids = itertools.count(1)
        self._load()

    # ---- delegated to the real broker ----
    @property
    def is_demo(self):
        return self.real.is_demo

    def __getattr__(self, name):          # account_login, close(), ... (only for names not defined here)
        return getattr(self.real, name)

    def now(self):
        return self.real.now()

    def m1_bars(self, symbol, lookback_days):
        return self.real.m1_bars(symbol, lookback_days)

    def quote_to_usd(self, symbol):
        return self.real.quote_to_usd(symbol)

    # ---- simulated account ----
    def equity(self):
        return self.balance

    def positions(self):
        return list(self._open)

    def _quote(self, symbol, side_to_buy: bool):
        book = getattr(self.real, "ask" if side_to_buy else "bid", None)
        if isinstance(book, dict) and book.get(symbol):
            return float(book[symbol])
        bars = self.real.m1_bars(symbol, 1)
        if bars is None or bars.empty:
            return None
        px = float(bars["close"].iloc[-1])
        return px + self.inst[symbol].spread if side_to_buy else px

    def place(self, symbol, side, lots, stop, target, strategy, risk_usd):
        px = self._quote(symbol, side > 0)
        if not px:
            raise RuntimeError(f"no live price for {symbol} yet - shadow trade not opened")
        if (px - stop) * side <= 0 or (target - px) * side <= 0:
            raise RuntimeError(f"price {px} already beyond stop/target - shadow trade not opened")
        p = Position(f"shadow-{next(self._ids)}", symbol, side, lots, px, stop, target, self.now(), risk_usd, strategy)
        self._open.append(p)
        self._save()
        return p

    def sync(self):
        sync = getattr(self.real, "sync", None)
        if sync:
            sync()
        self.check_stops()

    def check_stops(self):
        """Stops/targets on the 1-minute bars that closed since each position opened."""
        now = self.now()
        for p in list(self._open):
            bars = self.real.m1_bars(p.symbol, 3)
            if bars is None or bars.empty:
                continue
            start = pd.Timestamp(p.opened).floor("min")
            bars = bars[(bars.index >= start) & (bars.index + timedelta(minutes=1) <= now)]
            spread = self.inst[p.symbol].spread
            for t, b in bars.iterrows():
                if p.side > 0:
                    hit_s, hit_t = b.low <= p.stop, b.high >= p.target
                else:
                    hit_s, hit_t = b.high + spread >= p.stop, b.low + spread <= p.target
                if hit_s or hit_t:
                    ct = self._close(p, p.stop if hit_s else p.target, "stop" if hit_s else "target",
                                     (t + timedelta(minutes=1)).to_pydatetime())
                    self._closed.append(ct)   # reported by poll_closed(); engine-initiated closes are returned directly
                    break

    def _close(self, p: Position, px: float, why: str, when: datetime | None = None):
        i = self.inst[p.symbol]
        pnl = p.side * (px - p.entry) * i.contract_size * p.lots * self.quote_to_usd(p.symbol) \
            - i.commission_per_lot_rt * p.lots
        self.balance += pnl
        self._open.remove(p)
        ct = ClosedTrade(p, px, when or self.now(), pnl, why)
        self._save()
        return ct

    def close_all(self, reason, symbol=None):
        out = []
        for p in list(self._open):
            if symbol and p.symbol != symbol:
                continue
            px = self._quote(p.symbol, p.side < 0) or p.entry
            out.append(self._close(p, px, reason))
        return out

    def close_symbol(self, symbol, reason):
        return self.close_all(reason, symbol)

    def poll_closed(self):
        out, self._closed = self._closed, []
        return out

    # ---- persistence ----
    def _save(self):
        if not self.state_file:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        rows = [asdict(p) | {"opened": p.opened.isoformat()} for p in self._open]
        self.state_file.write_text(json.dumps(rows, indent=1))

    def _load(self):
        if not self.state_file or not self.state_file.exists():
            return
        for r in json.loads(self.state_file.read_text()):
            r["opened"] = datetime.fromisoformat(r["opened"])
            self._open.append(Position(**r))
        self._ids = itertools.count(len(self._open) + 1 + int(datetime.now().timestamp()) % 100000)
