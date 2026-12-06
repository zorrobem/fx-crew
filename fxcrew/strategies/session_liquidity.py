"""Session liquidity sweep - inspired by publicly described ideas of Raja Banks.

Not his official rules (none are published). Idea:
- Mark the Asian session range (00:00-07:00 London time) and the London
  morning range (07:00-12:00 London time).
- During the London open (07:00-10:00 London) watch the Asian high/low;
  during the New York open (08:00-11:00 New York) watch the London high/low.
- A "sweep" is a candle that trades through the level and CLOSES back inside
  with a rejection body -> trade the reversal on the next candle.
- Stop beyond the sweep wick; target 2R. One setup per session per day.
- Optional 4H trend filter (higher-timeframe alignment).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Signal, Strategy, atr, bars, completed, ema, local_time


class SessionLiquidity(Strategy):
    symbols = ("XAUUSD", "EURUSD", "GBPUSD", "GBPJPY", "XTIUSD")
    description = "Asian/London range liquidity sweep, reversal entry (Raja Banks-inspired)"

    def __init__(self, tf: str = "15min", rr: float = 2.0, trend_filter: bool = True):
        self.tf, self.rr, self.trend_filter = tf, rr, trend_filter
        self.name = f"session_liquidity_{tf}" + ("" if trend_filter else "_nofilter")

    def signals(self, symbol, m1):
        df = bars(m1, self.tf)
        if len(df) < 200:
            return []
        a = atr(df, 14).to_numpy()
        h4 = bars(m1, "4h")
        trend = np.sign(completed(h4["close"] - ema(h4["close"], 50), "4h", df.index)).fillna(0).to_numpy()

        lon = local_time(df.index, "Europe/London")
        ny = local_time(df.index, "America/New_York")
        lon_min = (lon.hour * 60 + lon.minute).to_numpy()
        ny_min = (ny.hour * 60 + ny.minute).to_numpy()
        lon_day = lon.date
        ny_day = ny.date

        # session ranges keyed by London date
        asian = df[(lon_min < 7 * 60)].groupby(np.asarray(lon_day)[lon_min < 7 * 60]).agg({"high": "max", "low": "min"})
        mask_lm = (lon_min >= 7 * 60) & (lon_min < 12 * 60)
        london = df[mask_lm].groupby(np.asarray(lon_day)[mask_lm]).agg({"high": "max", "low": "min"})

        o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
        tf_delta = pd.Timedelta(self.tf)
        out, used = [], set()
        for i in range(50, len(df)):
            # bar must END inside the window
            if 7 * 60 <= lon_min[i] < 10 * 60:
                sess, day = "london", lon_day[i]
                if day not in asian.index:
                    continue
                hi, lo = asian.at[day, "high"], asian.at[day, "low"]
            elif 8 * 60 <= ny_min[i] < 11 * 60:
                sess, day = "ny", ny_day[i]
                if day not in london.index or lon_min[i] < 12 * 60:
                    continue  # London range must be complete
                hi, lo = london.at[day, "high"], london.at[day, "low"]
            else:
                continue
            if (sess, day) in used or not np.isfinite(a[i]):
                continue
            side = 0
            if h[i] > hi and c[i] < hi and c[i] < o[i]:
                side, stop = -1, h[i] + 0.1 * a[i]
            elif l[i] < lo and c[i] > lo and c[i] > o[i]:
                side, stop = 1, l[i] - 0.1 * a[i]
            if not side:
                continue
            if self.trend_filter and trend[i] != side:
                continue
            risk = abs(c[i] - stop)
            if risk <= 0:
                continue
            used.add((sess, day))
            out.append(Signal(df.index[i] + tf_delta, symbol, side, c[i], stop, c[i] + side * self.rr * risk,
                              self.name, f"{sess} sweep of {'high' if side < 0 else 'low'}"))
        return out
