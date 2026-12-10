"""Shared pieces for strategies.

Rules every strategy follows (no look-ahead):
- A bar is labelled by its OPEN time and is only usable after it CLOSES.
- A Signal's `time` is when the signal bar closed; the backtester fills it
  at the next available 1-minute open after that time.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from ..data import resample


@dataclass
class Signal:
    time: datetime        # when the order may be sent (signal bar close)
    symbol: str
    side: int             # +1 long, -1 short
    entry_ref: float      # price at signal (close of signal bar)
    stop: float
    target: float
    strategy: str
    note: str = ""
    # Planned exit time. None = close before the trading-day rollover (intraday, the default).
    # A later time means the trade holds overnight: backtest only; the live engine refuses it.
    exit_at: datetime | None = None
    # How long after `time` the fill may come (a daily strategy may have to wait for the market to reopen).
    fill_within: timedelta = timedelta(minutes=30)


class Strategy:
    name = "base"
    symbols: tuple[str, ...] = ()
    description = ""

    def signals(self, symbol: str, m1: pd.DataFrame) -> list[Signal]:
        raise NotImplementedError

    def exit_times(self, symbol: str, m1: pd.DataFrame) -> list[datetime]:
        """Times (bar closes) at which the strategy wants any open trade on `symbol` closed early.
        Must use closed bars only, like signals(). Default: none."""
        return []


# ---------- indicators ----------
def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def completed(htf: pd.Series, tf: str, index: pd.DatetimeIndex) -> pd.Series:
    """Value of a higher-timeframe series as known at each time in `index`
    (i.e. from the last higher-TF bar that had CLOSED by then)."""
    s = htf.copy()
    s.index = s.index + pd.Timedelta(tf)          # available at bar close
    s = s[~s.index.duplicated(keep="last")]
    return s.reindex(s.index.union(index)).ffill().reindex(index)


def local_time(index: pd.DatetimeIndex, tz: str) -> pd.DatetimeIndex:
    return index.tz_localize("UTC").tz_convert(tz)


def bars(m1: pd.DataFrame, tf: str) -> pd.DataFrame:
    return resample(m1, tf)


def close_time(df: pd.DataFrame, tf: str) -> pd.DatetimeIndex:
    return df.index + pd.Timedelta(tf)
