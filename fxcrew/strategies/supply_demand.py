"""Supply & demand zones, mechanical version (our interpretation of the common
supply/demand books - Frank Miller, Sam Seiden / OTA style - not anyone's official method).

Zone (drawn on 1H candles):
- Base: 1-3 small candles (body <= 50% of the candle's range).
- Leg-out: the candle right after the base is strong - body >= 1.2 x ATR(14)
  and >= 60% of its range - and closes beyond the whole base ("strength of departure").
- Demand zone (leg-out up): proximal = highest base body, distal = lowest base low.
  Supply zone (leg-out down): proximal = lowest base body, distal = highest base high.
- Usable from the leg-out candle's close. Zones taller than 1.5 x ATR are skipped
  (too wide to trade with 1% risk). Zones expire after `max_age_hours`.

Decision on a 15-minute candle CLOSE when price reaches a zone:
- reversal (first touch of a fresh zone only): the candle dips into the zone but
  closes back outside it, as a bullish candle or with a long rejection wick
  (pin bar). Stop beyond the distal line; target rr x risk.
- breakout: a strong candle (body >= 60% of range and >= 1 x ATR15) closes beyond
  the distal line. Trade in the break direction; stop back above/below the zone's
  proximal line; target rr x risk.
- Odds enhancers used as filters: fresh zones only, strong departure, short base
  (<= 3 candles), room to the nearest opposing zone >= the target ("profit margin"),
  and trade with the 4H trend (EMA50).
Trades only between 07:00 and 20:00 London time.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Signal, Strategy, atr, bars, completed, ema, local_time

DEMAND, SUPPLY = 1, -1


def find_zones(h1: pd.DataFrame, max_base: int = 3, departure_atr: float = 1.2,
               max_height_atr: float = 1.5) -> list[tuple]:
    """(available_time, kind, proximal, distal) for each zone, in time order."""
    o, h, l, c = (h1[k].to_numpy() for k in ("open", "high", "low", "close"))
    a = atr(h1, 14).to_numpy()
    rng = h - l
    body = np.abs(c - o)
    small = (rng > 0) & (body <= 0.5 * rng)
    zones = []
    for j in range(15, len(h1)):           # j = leg-out candle
        if not np.isfinite(a[j - 1]) or rng[j] <= 0:
            continue
        strong = body[j] >= departure_atr * a[j - 1] and body[j] >= 0.6 * rng[j]
        if not strong:
            continue
        n = 0
        while n < max_base and small[j - 1 - n]:
            n += 1
        if n == 0:
            continue
        b = slice(j - n, j)
        if c[j] > o[j] and c[j] > h[b].max():
            kind, prox, dist = DEMAND, np.maximum(o[b], c[b]).max(), l[b].min()
        elif c[j] < o[j] and c[j] < l[b].min():
            kind, prox, dist = SUPPLY, np.minimum(o[b], c[b]).min(), h[b].max()
        else:
            continue
        if abs(prox - dist) <= 0 or abs(prox - dist) > max_height_atr * a[j - 1]:
            continue
        zones.append((h1.index[j] + pd.Timedelta("1h"), kind, float(prox), float(dist)))
    return zones


class SupplyDemand(Strategy):
    symbols = ("XAUUSD", "EURUSD", "GBPUSD", "GBPJPY", "XTIUSD")

    def __init__(self, mode: str = "both", rr: float = 2.0, max_age_hours: int = 240,
                 trend_filter: bool = True):
        assert mode in ("reversal", "breakout", "both")
        self.mode, self.rr, self.max_age, self.trend_filter = mode, rr, max_age_hours, trend_filter
        self.name = f"supply_demand_{mode}"
        self.description = f"1H supply/demand zones, 15M candle-close decision ({mode})"

    def signals(self, symbol, m1):
        h1 = bars(m1, "1h")
        m15 = bars(m1, "15min")
        if len(h1) < 100:
            return []
        zones = find_zones(h1)
        a15 = atr(m15, 14).to_numpy()
        h4 = bars(m1, "4h")
        trend = np.sign(completed(h4["close"] - ema(h4["close"], 50), "4h", m15.index)).fillna(0).to_numpy()
        lon = local_time(m15.index, "Europe/London")
        lon_min = (lon.hour * 60 + lon.minute).to_numpy()
        in_hours = (lon_min >= 7 * 60) & (lon_min < 20 * 60)

        o, h, l, c = (m15[k].to_numpy() for k in ("open", "high", "low", "close"))
        idx = m15.index
        max_age = pd.Timedelta(hours=self.max_age)
        out, active, zi = [], [], 0      # active: [avail, kind, prox, dist, fresh]
        for j in range(1, len(m15)):
            t = idx[j]
            while zi < len(zones) and zones[zi][0] <= t:
                active.append(list(zones[zi]) + [True])
                zi += 1
            active = [z for z in active if t - z[0] <= max_age]
            if not active:
                continue
            still = []
            for z in active:
                avail, kind, prox, dist, fresh = z
                # demand: price comes down to prox; supply: price comes up to prox
                inside = l[j] <= prox if kind == DEMAND else h[j] >= prox
                broke = c[j] < dist if kind == DEMAND else c[j] > dist
                sig = None
                ok_time = in_hours[j] and np.isfinite(a15[j])
                if broke:
                    rngj = h[j] - l[j]
                    strong = rngj > 0 and abs(c[j] - o[j]) >= 0.6 * rngj and abs(c[j] - o[j]) >= a15[j]
                    if ok_time and strong and self.mode in ("breakout", "both"):
                        side = -kind
                        stop = prox + 0.1 * a15[j] if side < 0 else prox - 0.1 * a15[j]
                        sig = (side, stop, "breakout through")
                    # zone is gone once price closes through it
                elif inside and fresh:
                    z[4] = False             # first touch: zone is no longer fresh
                    approached = c[j - 1] > prox if kind == DEMAND else c[j - 1] < prox
                    rngj = h[j] - l[j]
                    if kind == DEMAND:
                        closed_out = c[j] > prox
                        reject = c[j] > o[j] or (rngj > 0 and (min(o[j], c[j]) - l[j]) >= 0.5 * rngj)
                    else:
                        closed_out = c[j] < prox
                        reject = c[j] < o[j] or (rngj > 0 and (h[j] - max(o[j], c[j])) >= 0.5 * rngj)
                    if ok_time and approached and closed_out and reject and self.mode in ("reversal", "both"):
                        side = kind
                        stop = (min(dist, l[j]) - 0.1 * a15[j]) if side > 0 else (max(dist, h[j]) + 0.1 * a15[j])
                        sig = (side, stop, "rejection at fresh")
                    still.append(z)
                else:
                    still.append(z)
                if sig is None:
                    continue
                side, stop, why = sig
                if self.trend_filter and trend[j] != side:
                    continue
                risk = abs(c[j] - stop)
                if risk <= 0 or (c[j] - stop) * side <= 0:
                    continue
                target = c[j] + side * self.rr * risk
                # profit margin: no opposing zone between entry and target
                blocked = any(oz is not z and oz[1] == -side and
                              (c[j] < oz[2] < target if side > 0 else target < oz[2] < c[j])
                              for oz in active)
                if blocked:
                    continue
                out.append(Signal(t + pd.Timedelta("15min"), symbol, side, c[j], stop, target, self.name,
                                  f"{why} {'demand' if kind == DEMAND else 'supply'} zone {prox:g}-{dist:g}"))
            active = still
        return out
