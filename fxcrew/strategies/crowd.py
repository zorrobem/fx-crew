"""Crowd-psychology strategies and Larry Williams methods (our interpretation, not anyone's official method).

Why these: the loss study (reports/research_crowd_williams.md) showed most of our losing strategies were
slightly positive BEFORE costs, but their 15-minute stops were so tight that spread + commission ate
0.06-0.11R per trade. So every strategy here decides on 1-hour (or daily) candles, which gives wider
stops and makes costs a much smaller share of each trade. All are intraday: they close 15 minutes
before the 21:00 UTC rollover, like the rest of the bot.

The rules and numbers below were written down BEFORE any test, using the values the crowd uses
(20/50/200 averages, 50-61.8-78.6% Fibonacci, round numbers, yesterday's high/low, %R 14 with -20/-80).
They are developed on data before 2026-01-15 only; the last 30% is checked once at the end.

Shared: trend = last CLOSED daily candle vs its 50-day simple average (the "50-day" everyone watches).
Entries only on 1H candles that close between 07:00 and 17:00 UTC (London + New York), at most one
signal per strategy, market and day.

Crowd psychology
- ma_pullback_1h     Trend traders buy the dip to the 50 EMA. Uptrend (daily and 1H EMA50 > EMA200);
                     a 1H candle dips to the EMA50 and closes back above it as a green candle. Stop below
                     the last 6 candles' low; target 2R. Shorts mirror.
- ma_cross_1h        The classic moving-average crossover. 1H EMA20 crosses EMA50 in the daily trend
                     direction. Stop 1.5 x ATR(1H); target 2R.
- round_number_1h    Osler (2003, NY Fed): stop orders cluster just beyond round numbers, so a break of
                     one tends to run. A 1H candle closes through a round number (EURUSD/GBPUSD 0.0100,
                     GBPJPY 1.00, gold $50, oil $1.00). Stop 0.5 x ATR beyond the level; target 2R.
- pdhl_trap_1h       Stops sit just beyond yesterday's high/low; when price runs them and fails, the
                     breakout buyers are trapped. A 1H candle trades above yesterday's high but closes back
                     below it -> short (mirror for the low). Stop 0.1 ATR beyond the candle; target 2R.
- elliott_wave3_1h   Elliott wave 2 -> wave 3 entry with Fibonacci. Wave 1 = a 1H swing of at least one
                     daily ATR between 5-candle fractal pivots; wave 2 = a pullback that holds between
                     50% and 78.6% of wave 1. Enter when the wave-2 pivot is confirmed (2 candles later),
                     stop just beyond it, target the 161.8% extension of wave 1 from there (skipped if
                     that is under 1.5R).

Larry Williams
- lw_breakout        Volatility breakout (his 1987 World Cup method, simplified): trading day starts at
                     21:00 UTC; buy when price rises 60% of yesterday's range above today's open (sell
                     60% below). Stop 50% of yesterday's range; out at the end of the day (far 3R target).
                     First trigger of the day only, none after 20:00 UTC.
- lw_willr_1h        Williams %R(14) on 1H: in an uptrend, %R was below -80 (oversold) and closes back
                     above -80 -> buy (mirror at -20 in a downtrend). Stop below the last 5 candles;
                     target 2R.
- lw_smash_day       Smash Day reversal: yesterday closed below the day before's low (a "smash" down);
                     today, buy when price trades above yesterday's high. Stop at yesterday's low; out at
                     the end of the day (far 3R target). Mirror for shorts.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Signal, Strategy, atr, bars, completed, ema

SYMBOLS = ("XAUUSD", "EURUSD", "GBPUSD", "GBPJPY", "XTIUSD")
ROUND_STEP = {"EURUSD": 0.01, "GBPUSD": 0.01, "GBPJPY": 1.0, "XAUUSD": 50.0, "XTIUSD": 1.0, "USDJPY": 1.0}
H = pd.Timedelta("1h")


def _daily_trend(m1: pd.DataFrame, index: pd.DatetimeIndex) -> np.ndarray:
    d = bars(m1, "1D")
    d = d[d.index.dayofweek < 5]
    sign = np.sign(d["close"] - d["close"].rolling(50).mean())
    return completed(sign, "1D", index).fillna(0).to_numpy()


def _session_ok(close_times: pd.DatetimeIndex) -> np.ndarray:
    m = close_times.hour * 60 + close_times.minute
    return np.asarray((m >= 7 * 60) & (m <= 17 * 60) & (close_times.dayofweek < 5))


class _H1Strategy(Strategy):
    symbols = SYMBOLS
    rr = 2.0

    def setup(self, symbol, h1, m1):
        """Return per-candle side (+1/-1/0) and stop arrays."""
        raise NotImplementedError

    def signals(self, symbol, m1):
        h1 = bars(m1, "1h")
        if len(h1) < 300:
            return []
        ct = h1.index + H
        ok = _session_ok(ct)
        side, stop, target = self.setup(symbol, h1, m1)
        c = h1["close"].to_numpy()
        out, used = [], set()
        for i in np.flatnonzero(ok & (side != 0)):
            day = ct[i].date()
            if day in used or not np.isfinite(stop[i]):
                continue
            s = int(side[i])
            risk = (c[i] - stop[i]) * s
            if risk <= 0:
                continue
            tgt = target[i] if target is not None else c[i] + s * self.rr * risk
            if not np.isfinite(tgt):
                continue
            used.add(day)
            out.append(Signal(ct[i].to_pydatetime(), symbol, s, float(c[i]), float(stop[i]), float(tgt), self.name))
        return out


class MAPullback(_H1Strategy):
    name = "ma_pullback_1h"
    description = "Dip to the 1H EMA50 in a daily + 1H uptrend (mirror for shorts), 2R"

    def setup(self, symbol, h1, m1):
        o, h, l, c = (h1[k].to_numpy() for k in ("open", "high", "low", "close"))
        e50, e200 = ema(h1["close"], 50).to_numpy(), ema(h1["close"], 200).to_numpy()
        a = atr(h1, 14).to_numpy()
        tr = _daily_trend(m1, h1.index + H)
        lo6 = pd.Series(l).rolling(6).min().to_numpy()
        hi6 = pd.Series(h).rolling(6).max().to_numpy()
        up = (tr > 0) & (e50 > e200) & (l <= e50) & (c > e50) & (c > o)
        dn = (tr < 0) & (e50 < e200) & (h >= e50) & (c < e50) & (c < o)
        side = np.where(up, 1, np.where(dn, -1, 0))
        side[:200] = 0
        stop = np.where(up, lo6 - 0.1 * a, hi6 + 0.1 * a)
        return side, stop, None


class MACross(_H1Strategy):
    name = "ma_cross_1h"
    description = "1H EMA20/EMA50 crossover in the daily trend direction, stop 1.5 ATR, 2R"

    def setup(self, symbol, h1, m1):
        c = h1["close"].to_numpy()
        d = (ema(h1["close"], 20) - ema(h1["close"], 50)).to_numpy()
        a = atr(h1, 14).to_numpy()
        tr = _daily_trend(m1, h1.index + H)
        prev = np.concatenate([[np.nan], d[:-1]])
        up = (prev <= 0) & (d > 0) & (tr > 0)
        dn = (prev >= 0) & (d < 0) & (tr < 0)
        side = np.where(up, 1, np.where(dn, -1, 0))
        side[:60] = 0
        stop = c - side * 1.5 * a
        return side, stop, None


class RoundNumber(_H1Strategy):
    name = "round_number_1h"
    description = "1H close through a round number (Osler 2003: stops cluster beyond them), 2R"

    def setup(self, symbol, h1, m1):
        c = h1["close"].to_numpy()
        a = atr(h1, 14).to_numpy()
        step = ROUND_STEP[symbol]
        prev = np.concatenate([[np.nan], c[:-1]])
        lvl_up = np.floor(c / step) * step          # highest round number at or below the close
        lvl_dn = np.ceil(c / step) * step           # lowest round number at or above the close
        up = (prev < lvl_up) & (c >= lvl_up)
        dn = (prev > lvl_dn) & (c <= lvl_dn)
        side = np.where(up, 1, np.where(dn, -1, 0))
        side[:20] = 0
        stop = np.where(up, lvl_up - 0.5 * a, lvl_dn + 0.5 * a)
        return side, stop, None


class PDHLTrap(_H1Strategy):
    name = "pdhl_trap_1h"
    description = "Failed break of yesterday's high/low on 1H (trapped breakout traders), 2R"

    def setup(self, symbol, h1, m1):
        h, l, c = (h1[k].to_numpy() for k in ("high", "low", "close"))
        a = atr(h1, 14).to_numpy()
        d = bars(m1, "1D")
        d = d[d.index.dayofweek < 5]
        idx = h1.index + H
        pdh = completed(d["high"], "1D", idx).to_numpy()
        pdl = completed(d["low"], "1D", idx).to_numpy()
        dn = (h > pdh) & (c < pdh)
        up = (l < pdl) & (c > pdl)
        side = np.where(dn & ~up, -1, np.where(up & ~dn, 1, 0))
        side[:20] = 0
        stop = np.where(side < 0, h + 0.1 * a, l - 0.1 * a)
        return side, stop, None


class ElliottWave3(Strategy):
    symbols = SYMBOLS
    name = "elliott_wave3_1h"
    description = "Wave-2 pullback (50-78.6% Fibonacci) after a 1-daily-ATR wave 1; target 161.8% extension"

    def __init__(self, tf: str = "1h", wave1_datr: float = 1.0):
        self.tf, self.wave1_datr = tf, wave1_datr
        if (tf, wave1_datr) != ("1h", 1.0):
            self.name = f"elliott_wave3_{tf}_{wave1_datr:g}"

    def signals(self, symbol, m1):
        h1 = bars(m1, self.tf)
        if len(h1) < 300:
            return []
        h, l, c = (h1[k].to_numpy() for k in ("high", "low", "close"))
        a = atr(h1, 14).to_numpy()
        d = bars(m1, "1D")
        d = d[d.index.dayofweek < 5]
        ct = h1.index + pd.Timedelta(self.tf)
        datr = completed(atr(d, 14), "1D", ct).to_numpy()
        ok = _session_ok(ct)
        out, used = [], set()
        # Walk the pivots in the order they become known; only pivots confirmed by candle i+2 are used.
        seq: list[list] = []
        for i in range(2, len(h) - 2):
            for kind, px, is_piv in ((1, h[i], h[i] == h[i - 2:i + 3].max()),
                                     (-1, l[i], l[i] == l[i - 2:i + 3].min())):
                if not is_piv:
                    continue
                if seq and seq[-1][1] == kind:
                    if (kind == 1 and px > seq[-1][2]) or (kind == -1 and px < seq[-1][2]):
                        seq[-1] = [i, kind, px]
                    continue
                seq.append([i, kind, px])
                if len(seq) < 3:
                    continue
                k = i + 2                               # confirmation candle
                (_, _, p0), (_, _, p1), (_, k2, p2) = seq[-3], seq[-2], seq[-1]
                s = -k2                                 # wave-2 low -> buy, wave-2 high -> sell
                w1 = (p1 - p0) * s
                if not (ok[k] and np.isfinite(datr[k]) and w1 >= self.wave1_datr * datr[k]) or ct[k].date() in used:
                    continue
                retr = (p1 - p2) * s / w1
                if not (0.5 <= retr <= 0.786) or (c[k] - p2) * s <= 0:
                    continue
                stop = p2 - s * 0.1 * a[k]
                risk = (c[k] - stop) * s
                target = p2 + s * 1.618 * w1
                if risk <= 0 or (target - c[k]) * s < 1.5 * risk:
                    continue
                used.add(ct[k].date())
                out.append(Signal(ct[k].to_pydatetime(), symbol, s, float(c[k]), float(stop), float(target),
                                  self.name, f"wave1 {w1:.5g}, wave2 {retr:.0%}"))
        return out


def _trading_days(m1: pd.DataFrame):
    """Trading day = 21:00 UTC to 21:00 UTC, labelled by the day it ends (Sunday evening -> Monday)."""
    key = (m1.index + pd.Timedelta(hours=3)).normalize()
    keep = key.dayofweek < 5
    m = m1[keep]
    k = key[keep]
    day = m.groupby(k).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"))
    return m, np.asarray(k), day


class LWBreakout(Strategy):
    symbols = SYMBOLS
    name = "lw_breakout"
    description = "Larry Williams volatility breakout: open +/- 60% of yesterday's range, stop 50% of range, out at day end"
    K, STOP = 0.6, 0.5

    def signals(self, symbol, m1):
        m, key, day = _trading_days(m1)
        rng_prev = (day["high"] - day["low"]).shift(1)
        up_lvl = (day["open"] + self.K * rng_prev).reindex(key).to_numpy()
        dn_lvl = (day["open"] - self.K * rng_prev).reindex(key).to_numpy()
        rp = rng_prev.reindex(key).to_numpy()
        hi, lo = m["high"].to_numpy(), m["low"].to_numpy()
        ct = m.index + pd.Timedelta(minutes=1)
        late = np.asarray((ct.hour >= 20) & (ct.hour < 21))
        hit_up, hit_dn = hi >= up_lvl, lo <= dn_lvl
        trig = (hit_up ^ hit_dn) & ~late & np.isfinite(rp)
        out, seen = [], set()
        for i in np.flatnonzero(trig):
            if key[i] in seen:
                continue
            seen.add(key[i])
            s = 1 if hit_up[i] else -1
            ref = up_lvl[i] if s > 0 else dn_lvl[i]
            stop = ref - s * self.STOP * rp[i]
            out.append(Signal(ct[i].to_pydatetime(), symbol, s, float(ref), float(stop),
                              float(ref + s * 3 * self.STOP * rp[i]), self.name))
        return out


class LWSmashDay(Strategy):
    symbols = SYMBOLS
    name = "lw_smash_day"
    description = "Larry Williams Smash Day reversal: after a close beyond the prior day's range, trade the reversal through yesterday's extreme"

    def signals(self, symbol, m1):
        m, key, day = _trading_days(m1)
        smash_dn = (day["close"] < day["low"].shift(1)).shift(1, fill_value=False)   # yesterday smashed down
        smash_up = (day["close"] > day["high"].shift(1)).shift(1, fill_value=False)
        y_hi, y_lo = day["high"].shift(1), day["low"].shift(1)
        long_lvl = y_hi.where(smash_dn).reindex(key).to_numpy()
        short_lvl = y_lo.where(smash_up).reindex(key).to_numpy()
        stop_l = y_lo.reindex(key).to_numpy()
        stop_s = y_hi.reindex(key).to_numpy()
        hi, lo = m["high"].to_numpy(), m["low"].to_numpy()
        ct = m.index + pd.Timedelta(minutes=1)
        late = np.asarray((ct.hour >= 20) & (ct.hour < 21))
        with np.errstate(invalid="ignore"):
            hit_l, hit_s = hi > long_lvl, lo < short_lvl
        trig = (hit_l ^ hit_s) & ~late
        out, seen = [], set()
        for i in np.flatnonzero(trig):
            if key[i] in seen:
                continue
            seen.add(key[i])
            s = 1 if hit_l[i] else -1
            ref = long_lvl[i] if s > 0 else short_lvl[i]
            stop = stop_l[i] if s > 0 else stop_s[i]
            risk = (ref - stop) * s
            if not risk > 0:
                continue
            out.append(Signal(ct[i].to_pydatetime(), symbol, s, float(ref), float(stop), float(ref + s * 3 * risk), self.name))
        return out


class LWWilliamsR(_H1Strategy):
    name = "lw_willr_1h"
    description = "Williams %R(14) on 1H leaving oversold (-80) in an uptrend / overbought (-20) in a downtrend, 2R"

    def setup(self, symbol, h1, m1):
        h, l, c = (h1[k].to_numpy() for k in ("high", "low", "close"))
        a = atr(h1, 14).to_numpy()
        hh = pd.Series(h).rolling(14).max().to_numpy()
        ll = pd.Series(l).rolling(14).min().to_numpy()
        with np.errstate(invalid="ignore", divide="ignore"):
            wr = (hh - c) / (hh - ll) * -100
        prev = np.concatenate([[np.nan], wr[:-1]])
        tr = _daily_trend(m1, h1.index + H)
        up = (tr > 0) & (prev < -80) & (wr >= -80)
        dn = (tr < 0) & (prev > -20) & (wr <= -20)
        side = np.where(up, 1, np.where(dn, -1, 0))
        side[:20] = 0
        lo5 = pd.Series(l).rolling(5).min().to_numpy()
        hi5 = pd.Series(h).rolling(5).max().to_numpy()
        stop = np.where(up, lo5 - 0.1 * a, hi5 + 0.1 * a)
        return side, stop, None


def crowd_strategies():
    return [MAPullback(), MACross(), RoundNumber(), PDHLTrap(), ElliottWave3(), LWBreakout(), LWWilliamsR(), LWSmashDay()]
