"""Malaysian Support & Resistance (MSNR), mechanical version.

MSNR draws levels from candle BODIES (closes/opens), not wicks:
- A-level (resistance): a bullish candle followed by a bearish candle; the level
  is the bullish candle's close (where price turned down). Shape of an "A".
- V-level (support): a bearish candle followed by a bullish candle; the level
  is the bearish candle's close. Shape of a "V".
- A level is "fresh" until a wick touches it. MSNR trades the FIRST touch of a
  fresh level; after that it is "unfresh" and ignored.
- Storyline: trade in the direction of the higher-timeframe trend.

Mechanical rules here: levels on 1H, entries on 15M. On the first touch of a
fresh level, if the 15M candle rejects (closes back on the near side), enter
at its close. Stop beyond the touch wick or level (+0.1 ATR); target 2R.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Signal, Strategy, atr, bars, completed, ema, local_time


class MalaysianSnR(Strategy):
    symbols = ("XAUUSD", "EURUSD", "GBPUSD", "GBPJPY", "XTIUSD")
    description = "Fresh A/V body levels on 1H, rejection entry on 15M (Malaysian SnR)"

    def __init__(self, rr: float = 2.0, max_age_hours: int = 120, trend_filter: bool = True):
        self.rr, self.max_age, self.trend_filter = rr, max_age_hours, trend_filter
        self.name = "malaysian_snr" + ("" if trend_filter else "_nofilter")

    def signals(self, symbol, m1):
        h1 = bars(m1, "1h")
        m15 = bars(m1, "15min")
        if len(h1) < 100:
            return []
        a15 = atr(m15, 14).to_numpy()
        h4 = bars(m1, "4h")
        trend = np.sign(completed(h4["close"] - ema(h4["close"], 50), "4h", m15.index)).fillna(0).to_numpy()

        # Build levels: known at close of the second candle (index i+1 open + 1h)
        ho, hc = h1["open"].to_numpy(), h1["close"].to_numpy()
        levels = []  # (available_time, price, kind)  kind -1 = A/resistance, +1 = V/support
        for i in range(len(h1) - 1):
            bull_i, bear_i = hc[i] > ho[i], hc[i] < ho[i]
            bull_n, bear_n = hc[i + 1] > ho[i + 1], hc[i + 1] < ho[i + 1]
            if bull_i and bear_n:
                levels.append((h1.index[i + 1] + pd.Timedelta("1h"), hc[i], -1))
            elif bear_i and bull_n:
                levels.append((h1.index[i + 1] + pd.Timedelta("1h"), hc[i], 1))

        lon = local_time(m15.index, "Europe/London")
        lon_min = (lon.hour * 60 + lon.minute).to_numpy()
        in_hours = (lon_min >= 7 * 60) & (lon_min < 17 * 60)

        o, h, l, c = (m15[k].to_numpy() for k in ("open", "high", "low", "close"))
        idx = m15.index
        out, active, li = [], [], 0
        max_age = pd.Timedelta(hours=self.max_age)
        for j in range(1, len(m15)):
            t_open = idx[j]
            while li < len(levels) and levels[li][0] <= t_open:
                active.append(list(levels[li]))
                li += 1
            if not active:
                continue
            active = [lv for lv in active if t_open - lv[0] <= max_age]
            still = []
            for avail, price, kind in active:
                touched = l[j] <= price <= h[j]
                if not touched:
                    still.append([avail, price, kind])
                    continue
                # first touch: level becomes unfresh either way
                if not in_hours[j] or not np.isfinite(a15[j]):
                    continue
                side = kind  # A (resistance, -1) -> short; V (support, +1) -> long
                approached_ok = (c[j - 1] < price) if kind == -1 else (c[j - 1] > price)
                rejected = (c[j] < price and c[j] < o[j]) if kind == -1 else (c[j] > price and c[j] > o[j])
                if not (approached_ok and rejected):
                    continue
                if self.trend_filter and trend[j] != side:
                    continue
                stop = (max(h[j], price) + 0.1 * a15[j]) if side < 0 else (min(l[j], price) - 0.1 * a15[j])
                risk = abs(c[j] - stop)
                if risk <= 0:
                    continue
                out.append(Signal(t_open + pd.Timedelta("15min"), symbol, side, c[j], stop,
                                  c[j] + side * self.rr * risk, self.name,
                                  f"first touch of fresh {'A' if kind < 0 else 'V'} level {price}"))
            active = still
        return out
