"""Gold by the clock (intraday, fits a small account).

Research basis (not our invention, and not proven for our period):
- Blose, Gondhalekar & Kort (2018, Journal of Economics and Finance): gold's overnight returns
  (Asian hours) are positive and its day returns (London/New York) negative.
- A CBS thesis ("Gold price dynamics around the clock") describes the same "hat-shaped" pattern.

Rules written down BEFORE any test on our data, and not to be tuned afterwards:
  asia:   buy XAUUSD at 23:00 UTC, close at 07:00 UTC (before London opens).
  london: sell XAUUSD short at 08:00 UTC, close at 20:00 UTC (before the day rollover).
  Stop 0.5% from the entry reference (about $10-$20 per ounce: the smallest gold trade then fits
  the 1% risk of a $2,000 account). No profit target (a far one, 10x the stop, only because
  every order needs one). Monday to Friday; the Sunday-evening open counts as Monday's Asia session.
"""
from __future__ import annotations

from datetime import timedelta

import pandas as pd

from .base import Signal, Strategy

SESSIONS = {"asia": (+1, 23, 7), "london": (-1, 8, 20)}
STOP_PCT = 0.5


class GoldClock(Strategy):
    symbols = ("XAUUSD",)

    def __init__(self, session: str):
        self.session = session
        self.side, self.entry_hour, self.exit_hour = SESSIONS[session]
        self.name = f"gold_clock_{session}"
        side = "buy" if self.side > 0 else "short"
        self.description = (f"Gold by the clock: {side} at {self.entry_hour:02d}:00 UTC, close {self.exit_hour:02d}:00 "
                            f"UTC, stop {STOP_PCT}% (overnight-up / daytime-down pattern in the research).")

    def signals(self, symbol, m1):
        # signal at the close of the bar that ends at the entry hour: the bar opened at hh-1:59
        start = (m1.index.hour == (self.entry_hour - 1) % 24) & (m1.index.minute == 59)
        out = []
        for t in m1.index[start]:
            close_t = t + pd.Timedelta(minutes=1)
            # the session must start on Sunday-Thursday evening (asia) or Monday-Friday (london)
            trade_day = (close_t + timedelta(hours=1)).weekday() if self.entry_hour >= 21 else close_t.weekday()
            if trade_day > 4:
                continue
            px = float(m1.at[t, "close"])
            dist = px * STOP_PCT / 100
            exit_at = close_t.normalize() + pd.Timedelta(hours=self.exit_hour)
            if exit_at <= close_t:
                exit_at += pd.Timedelta(days=1)
            out.append(Signal(close_t.to_pydatetime(), symbol, self.side, px, px - self.side * dist,
                              px + self.side * 10 * dist, self.name, exit_at=exit_at.to_pydatetime()))
        return out
