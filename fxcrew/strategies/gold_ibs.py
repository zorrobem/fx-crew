"""Gold "close near the high" momentum (daily).

Source: Gemini's gold rule in the Revelio Trading "ai-trading-contest" repo (strategies/gemini.py),
coded here as published - our interpretation, not the author's official method. Nothing tuned.

  Daily bars end at 17:00 New York (the forex/gold day).
  IBS = (close - low) / (high - low): 0 = closed at the low, 1 = closed at the high.
  Entry:   a day closes in the top 20% of its range (IBS > 0.8) -> buy at the next open.
  Stop:    2.5 x ATR(20) below the signal day's close (ATR = simple mean of the true range).
  Exit:    at the open after a day that closes in the lower half (IBS < 0.5), or after 2 daily bars.
  Long only, one trade at a time, no profit target (a far target is set only because every order
  needs one; it is 10x the stop distance and in practice never reached).

It HOLDS OVERNIGHT (1-2 nights, sometimes over a weekend), which our live engine does not allow:
it is a backtest-only strategy until the owner decides otherwise.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from .base import Signal, Strategy

NY = "America/New_York"
IBS_ENTRY, IBS_EXIT, MAX_HOLD_BARS, ATR_BARS, STOP_ATR = 0.8, 0.5, 2, 20, 2.5


def daily_bars(m1: pd.DataFrame) -> pd.DataFrame:
    """Completed daily bars ending 17:00 New York, indexed by their close time (naive UTC)."""
    ny = m1.index.tz_localize("UTC").tz_convert(NY)
    session = (ny + pd.Timedelta(hours=7)).normalize().tz_localize(None)       # 17:00 NY -> next date
    g = m1.groupby(session.values)
    d = g.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"))
    d = d[d.index.dayofweek < 5]
    closes = [(pd.Timestamp(s) + pd.Timedelta(hours=17)).tz_localize(NY, ambiguous=False).tz_convert("UTC")
              .tz_localize(None) for s in d.index]
    d.index = pd.DatetimeIndex(closes)
    last_seen = m1.index[-1] + pd.Timedelta(minutes=1)
    return d[d.index <= last_seen]                                              # drop the unfinished day


def _next_session_close(t: datetime) -> datetime:
    """The first weekday 17:00 New York strictly after t (naive UTC)."""
    local = pd.Timestamp(t).tz_localize("UTC").tz_convert(NY)
    day = local.normalize()
    while True:
        close = (day.tz_localize(None) + pd.Timedelta(hours=17)).tz_localize(NY, ambiguous=False)
        if close > local and close.dayofweek < 5:
            return close.tz_convert("UTC").tz_localize(None).to_pydatetime()
        day += pd.Timedelta(days=1)


class GoldIBS(Strategy):
    name = "gold_ibs_momentum"
    symbols = ("XAUUSD",)
    description = ("Gold daily momentum (from the 'Four AIs' video, Gemini's gold rule): buy at the next open "
                   "after a day closing in the top 20% of its range; exit at the open after a day closing in "
                   "the lower half or after 2 days; stop 2.5x ATR(20). Holds overnight - backtest only.")

    def _daily(self, m1):
        d = daily_bars(m1)
        prev = d["close"].shift()
        tr = np.maximum(d["high"], prev) - np.minimum(d["low"], prev)
        d["atr"] = tr.rolling(ATR_BARS).mean()
        rng = d["high"] - d["low"]
        d["ibs"] = ((d["close"] - d["low"]) / rng).where(rng > 0)
        return d

    def signals(self, symbol, m1):
        d = self._daily(m1)
        out, busy_until = [], None
        for t, row in d.iterrows():
            if busy_until is not None and t <= busy_until:
                continue                                   # one trade at a time (none on its exit day)
            if not (row["ibs"] > IBS_ENTRY) or not (row["atr"] > 0):
                continue
            stop_dist = STOP_ATR * row["atr"]
            # entry comes at the next open; hold for at most 2 daily bars -> out at the open after the 2nd close
            first_close = _next_session_close(t + timedelta(minutes=1))
            exit_at = _next_session_close(first_close)
            for _ in range(MAX_HOLD_BARS - 2):
                exit_at = _next_session_close(exit_at)
            out.append(Signal(t.to_pydatetime(), symbol, +1, row["close"], row["close"] - stop_dist,
                              row["close"] + 10 * stop_dist, self.name, note=f"ibs={row['ibs']:.2f}",
                              exit_at=exit_at, fill_within=timedelta(days=3)))
            early = d.index[(d.index >= first_close) & (d.index < exit_at) & (d["ibs"] < IBS_EXIT)]
            busy_until = min(exit_at, early[0].to_pydatetime()) if len(early) else exit_at
        return out

    def exit_times(self, symbol, m1):
        d = self._daily(m1)
        return [t.to_pydatetime() for t in d.index[d["ibs"] < IBS_EXIT]]
