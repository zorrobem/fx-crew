"""Consolidation breakout with ATR targets - inspired by publicly described ideas
of Shawn Lucas (Apiary Fund). EURUSD only, as he reportedly trades almost only EURUSD.

Not his official rules. Idea:
- On the 1-minute chart, find a tight consolidation: the last `box_bars` minutes
  have a range smaller than `box_atr` x the 5-minute ATR.
- On the 5-minute chart, enter when a candle CLOSES outside that box
  (continuation of the break).
- Stop on the far side of the box. Target = one third of the daily ATR
  ("one third of the price cycle"); skip if that gives less than `min_rr`.
- London and New York morning hours only; cooldown between trades.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Signal, Strategy, atr, bars, completed, local_time


class ConsolidationATR(Strategy):
    symbols = ("EURUSD",)
    description = "1m consolidation box, 5m breakout close, ATR/3 target (Shawn Lucas-inspired)"

    def __init__(self, box_bars: int = 20, box_atr: float = 1.0, min_rr: float = 1.2, cooldown_min: int = 60):
        self.box_bars, self.box_atr, self.min_rr, self.cooldown = box_bars, box_atr, min_rr, cooldown_min
        self.name = "consolidation_atr_5m"

    def signals(self, symbol, m1):
        if symbol not in self.symbols:
            return []
        m5 = bars(m1, "5min")
        a5 = atr(m5, 14)
        d1 = bars(m1, "1D")
        datr = completed(atr(d1, 14), "1D", m5.index).to_numpy()

        # box from the 1m bars that closed before each 5m bar opened
        box_hi = m1["high"].rolling(self.box_bars).max()
        box_lo = m1["low"].rolling(self.box_bars).min()
        prev = m5.index - pd.Timedelta("1min")
        bh = box_hi.reindex(prev, method="ffill").to_numpy()
        bl = box_lo.reindex(prev, method="ffill").to_numpy()
        a5_prev = a5.shift(1).to_numpy()

        lon = local_time(m5.index, "Europe/London")
        ny = local_time(m5.index, "America/New_York")
        lon_min = (lon.hour * 60 + lon.minute).to_numpy()
        ny_min = (ny.hour * 60 + ny.minute).to_numpy()
        in_hours = ((lon_min >= 7 * 60) & (lon_min < 11 * 60)) | ((ny_min >= 8 * 60) & (ny_min < 11 * 60))

        c = m5["close"].to_numpy()
        out, last = [], None
        for i in range(30, len(m5)):
            if not in_hours[i] or not (np.isfinite(bh[i]) and np.isfinite(a5_prev[i]) and np.isfinite(datr[i])):
                continue
            t = m5.index[i] + pd.Timedelta("5min")
            if last is not None and t - last < pd.Timedelta(minutes=self.cooldown):
                continue
            width = bh[i] - bl[i]
            if width <= 0 or width > self.box_atr * a5_prev[i]:
                continue
            side = 1 if c[i] > bh[i] else -1 if c[i] < bl[i] else 0
            if not side:
                continue
            stop = bl[i] if side > 0 else bh[i]
            risk = abs(c[i] - stop)
            reward = datr[i] / 3
            if risk <= 0 or reward / risk < self.min_rr:
                continue
            last = t
            out.append(Signal(t, symbol, side, c[i], stop, c[i] + side * reward, self.name,
                              f"box {width / 0.0001:.1f} pips"))
        return out
