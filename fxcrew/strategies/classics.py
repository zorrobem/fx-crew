"""Two widely documented intraday strategies, added as benchmarks.

AsianBreakout: the opposite bet to the liquidity sweep - trade the London
breakout of a quiet Asian range. If sweeps work, this should not (and vice versa),
which makes the pair a useful sanity check.

TrendPullback: trade with the 1H trend (EMA50 vs EMA200) when a 15M pullback to
the EMA20 is rejected. A classic, lower-frequency intraday approach.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Signal, Strategy, atr, bars, completed, ema, local_time


class AsianBreakout(Strategy):
    symbols = ("XAUUSD", "EURUSD", "GBPUSD", "GBPJPY", "XTIUSD")
    description = "Breakout of a compressed Asian range at the London open"

    def __init__(self, rr: float = 1.5, max_range_datr: float = 0.6):
        self.rr, self.max_range = rr, max_range_datr
        self.name = "asian_breakout_15m"

    def signals(self, symbol, m1):
        df = bars(m1, "15min")
        if len(df) < 200:
            return []
        a = atr(df, 14).to_numpy()
        datr = completed(atr(bars(m1, "1D"), 14), "1D", df.index).to_numpy()
        lon = local_time(df.index, "Europe/London")
        lon_min = (lon.hour * 60 + lon.minute).to_numpy()
        day = np.asarray(lon.date)
        asian_mask = lon_min < 7 * 60
        asian = df[asian_mask].groupby(day[asian_mask]).agg({"high": "max", "low": "min"})
        c = df["close"].to_numpy()
        out, used = [], set()
        for i in range(len(df)):
            if not (7 * 60 <= lon_min[i] < 9 * 60) or day[i] in used or day[i] not in asian.index:
                continue
            hi, lo = asian.at[day[i], "high"], asian.at[day[i], "low"]
            if not (np.isfinite(datr[i]) and np.isfinite(a[i])) or (hi - lo) > self.max_range * datr[i]:
                continue
            side = 1 if c[i] > hi + 0.05 * a[i] else -1 if c[i] < lo - 0.05 * a[i] else 0
            if not side:
                continue
            stop = (hi + lo) / 2
            risk = abs(c[i] - stop)
            if risk <= 0:
                continue
            used.add(day[i])
            out.append(Signal(df.index[i] + pd.Timedelta("15min"), symbol, side, c[i], stop,
                              c[i] + side * self.rr * risk, self.name, "asian range breakout"))
        return out


class TrendPullback(Strategy):
    symbols = ("XAUUSD", "EURUSD", "GBPUSD", "GBPJPY", "XTIUSD")
    description = "1H EMA50/200 trend, 15M pullback to EMA20 rejection"

    def __init__(self, rr: float = 2.0, cooldown_bars: int = 8):
        self.rr, self.cooldown = rr, cooldown_bars
        self.name = "trend_pullback_15m"

    def signals(self, symbol, m1):
        df = bars(m1, "15min")
        h1 = bars(m1, "1h")
        if len(h1) < 250:
            return []
        trend = np.sign(completed(ema(h1["close"], 50) - ema(h1["close"], 200), "1h", df.index)).fillna(0).to_numpy()
        e20 = ema(df["close"], 20).to_numpy()
        a = atr(df, 14).to_numpy()
        lon = local_time(df.index, "Europe/London")
        lon_min = (lon.hour * 60 + lon.minute).to_numpy()
        o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
        out, last = [], -10**9
        for i in range(20, len(df)):
            if not (7 * 60 <= lon_min[i] < 16 * 60) or i - last < self.cooldown or not np.isfinite(a[i]):
                continue
            side = int(trend[i])
            if side == 1 and l[i] <= e20[i] < c[i] and c[i] > o[i]:
                stop = l[i - 5:i + 1].min() - 0.1 * a[i]
            elif side == -1 and h[i] >= e20[i] > c[i] and c[i] < o[i]:
                stop = h[i - 5:i + 1].max() + 0.1 * a[i]
            else:
                continue
            risk = abs(c[i] - stop)
            if risk <= 0:
                continue
            last = i
            out.append(Signal(df.index[i] + pd.Timedelta("15min"), symbol, side, c[i], stop,
                              c[i] + side * self.rr * risk, self.name, "EMA20 pullback in 1H trend"))
        return out
