"""Bar-by-bar backtester on 1-minute data, using the real RiskManager.

Execution model (deliberately conservative):
- Signals fill at the OPEN of the first 1-minute bar after the signal bar closes.
- Data is BID. Longs buy at ask (bid + spread) and sell at bid; shorts the reverse.
- If stop and target are both inside the same 1-minute bar, the STOP is assumed.
- Gaps through the stop fill at the bar open (worse than the stop).
- All positions close 15 minutes before the trading-day rollover (intraday only).
- Commission per lot from config/instruments.toml.
- Historical news calendar is NOT available, so backtests do not apply news blackouts.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from .config import Instrument, RiskConfig, load_instruments, load_risk
from .risk import OrderRequest, RiskManager
from .strategies.base import Signal, Strategy


@dataclass
class Trade:
    strategy: str
    symbol: str
    side: int
    signal_time: datetime
    entry_time: datetime
    entry: float
    stop: float
    target: float
    lots: float
    risk_usd: float
    exit_time: datetime = None
    exit: float = None
    exit_reason: str = ""
    pnl_usd: float = 0.0
    note: str = ""

    @property
    def r(self) -> float:
        return self.pnl_usd / self.risk_usd if self.risk_usd else 0.0


@dataclass
class Result:
    name: str
    trades: list[Trade]
    rejected: dict[str, int]
    lock_days: int
    start_balance: float
    equity_curve: pd.Series = field(default=None)


class Arrays:
    def __init__(self, m1: pd.DataFrame):
        self.index = m1.index.to_numpy()
        self.o = m1["open"].to_numpy()
        self.h = m1["high"].to_numpy()
        self.l = m1["low"].to_numpy()
        self.c = m1["close"].to_numpy()


def _quote_to_usd_fn(data: dict[str, pd.DataFrame], inst: dict[str, Instrument]):
    usdjpy = None
    if "GBPJPY" in data and "GBPUSD" in data:
        gj = data["GBPJPY"]["close"].resample("1h").last()
        gu = data["GBPUSD"]["close"].resample("1h").last()
        usdjpy = (gj / gu).dropna()

    def f(symbol: str, t) -> float:
        if inst[symbol].quote == "USD":
            return 1.0
        if inst[symbol].quote == "JPY":
            if usdjpy is not None and len(usdjpy):
                pos = usdjpy.index.searchsorted(t, side="right") - 1
                if pos >= 0:
                    return 1.0 / float(usdjpy.iloc[pos])
            return 1.0 / 150.0
        raise ValueError(f"no conversion for {inst[symbol].quote}")

    return f


def _simulate_exit(arr: Arrays, k: int, trade: Trade, spread: float, deadline) -> None:
    """Walk forward from fill bar index k until stop, target or deadline."""
    end = np.searchsorted(arr.index, np.datetime64(deadline), side="left")
    end = max(end, k + 1)
    s = trade.side
    for j in range(k, min(end, len(arr.index))):
        if s > 0:  # long: exits at bid
            if j > k and arr.o[j] <= trade.stop:
                return _close(trade, arr.index[j], arr.o[j], "stop (gap)")
            hit_stop = arr.l[j] <= trade.stop
            hit_tgt = arr.h[j] >= trade.target
        else:      # short: exits at ask = bid + spread
            if j > k and arr.o[j] + spread >= trade.stop:
                return _close(trade, arr.index[j], arr.o[j] + spread, "stop (gap)")
            hit_stop = arr.h[j] + spread >= trade.stop
            hit_tgt = arr.l[j] + spread <= trade.target
        if hit_stop:
            return _close(trade, arr.index[j], trade.stop, "stop")
        if hit_tgt:
            return _close(trade, arr.index[j], trade.target, "target")
    j = min(end, len(arr.index) - 1)
    px = arr.o[j] if s > 0 else arr.o[j] + spread
    _close(trade, arr.index[j], px, "end of day")


def _close(trade: Trade, t, px: float, why: str) -> None:
    trade.exit_time, trade.exit, trade.exit_reason = pd.Timestamp(t).to_pydatetime(), float(px), why


def run(
    strategies: list[Strategy],
    data: dict[str, pd.DataFrame],
    name: str = "",
    cfg: RiskConfig | None = None,
    instruments: dict[str, Instrument] | None = None,
) -> Result:
    cfg = replace(cfg or load_risk(), mode="backtest", kill_switch_file="state/__never__")
    inst = instruments or load_instruments()
    rm = RiskManager(cfg, inst)
    q2u = _quote_to_usd_fn(data, inst)
    arrays = {s: Arrays(df) for s, df in data.items()}

    signals: list[Signal] = []
    for strat in strategies:
        for sym in strat.symbols:
            if sym in data:
                signals.extend(strat.signals(sym, data[sym]))
    signals.sort(key=lambda s: s.time)

    equity = cfg.starting_balance
    open_trades: list[Trade] = []
    closed: list[Trade] = []
    rejected: dict[str, int] = {}
    curve = {}

    def settle(until):
        nonlocal equity, open_trades
        due = sorted([t for t in open_trades if t.exit_time <= until], key=lambda t: t.exit_time)
        for t in due:
            i = inst[t.symbol]
            gross = t.side * (t.exit - t.entry) * i.contract_size * t.lots * q2u(t.symbol, t.exit_time)
            t.pnl_usd = gross - i.commission_per_lot_rt * t.lots
            equity += t.pnl_usd
            rm.record_closed_trade(t.pnl_usd, t.exit_time, equity)
            curve[t.exit_time] = equity
            closed.append(t)
        open_trades = [t for t in open_trades if t.exit_time > until]

    for sig in signals:
        settle(sig.time)
        arr = arrays[sig.symbol]
        k = np.searchsorted(arr.index, np.datetime64(sig.time), side="left")
        if k >= len(arr.index) or arr.index[k] - np.datetime64(sig.time) > np.timedelta64(30, "m"):
            continue  # market closed / data gap
        i = inst[sig.symbol]
        fill = arr.o[k] + (i.spread if sig.side > 0 else 0.0)
        if (fill - sig.stop) * sig.side <= 0:
            rejected["price moved past stop"] = rejected.get("price moved past stop", 0) + 1
            continue
        t_fill = pd.Timestamp(arr.index[k]).to_pydatetime()
        order = OrderRequest(sig.symbol, sig.side, fill, sig.stop, sig.target, t_fill, sig.strategy)
        d = rm.check(order, equity, [t.symbol for t in open_trades], q2u(sig.symbol, t_fill),
                     open_risk_usd=sum(t.risk_usd for t in open_trades))
        if not d.approved:
            key = d.reason.split(":")[0]
            rejected[key] = rejected.get(key, 0) + 1
            continue
        day_end = datetime.combine(rm.trading_day(t_fill) + timedelta(days=1), datetime.min.time()) + timedelta(
            hours=cfg.day_rollover_utc_hour, minutes=-15)
        tr = Trade(sig.strategy, sig.symbol, sig.side, sig.time, t_fill, fill, sig.stop, sig.target,
                   d.lots, d.risk_usd, note=sig.note)
        _simulate_exit(arr, k, tr, i.spread, day_end)
        open_trades.append(tr)

    settle(datetime.max)
    eq = pd.Series(curve, dtype=float).sort_index()
    return Result(name or "+".join(s.name for s in strategies), closed, rejected,
                  len(rm.lock_log), cfg.starting_balance, eq)


# ---------------- metrics ----------------
def metrics(res: Result, trades: list[Trade] | None = None) -> dict:
    tr = res.trades if trades is None else trades
    if not tr:
        return {"trades": 0}
    pnl = np.array([t.pnl_usd for t in tr])
    rs = np.array([t.r for t in tr])
    eq = res.start_balance + np.cumsum(pnl)
    peak = np.maximum.accumulate(np.concatenate([[res.start_balance], eq]))[1:]
    dd = ((peak - eq) / peak).max() * 100
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    streak = cur = 0
    for p in pnl:
        cur = cur + 1 if p <= 0 else 0
        streak = max(streak, cur)
    days = pd.Series(pnl, index=[t.exit_time.date() for t in tr]).groupby(level=0).sum()
    span_days = max((tr[-1].exit_time - tr[0].entry_time).days, 1)
    return {
        "trades": len(tr),
        "trades_per_week": round(len(tr) / span_days * 7, 1),
        "win_rate_%": round(len(wins) / len(tr) * 100, 1),
        "avg_R": round(rs.mean(), 3),
        "profit_factor": round(wins.sum() / -losses.sum(), 2) if losses.sum() < 0 else float("inf"),
        "net_usd": round(pnl.sum(), 2),
        "return_%": round(pnl.sum() / res.start_balance * 100, 1),
        "max_drawdown_%": round(dd, 1),
        "worst_day_usd": round(days.min(), 2),
        "max_losing_streak": streak,
    }


def split_metrics(res: Result, in_sample: float = 0.7) -> tuple[dict, dict]:
    """Performance on the first 70% of the period vs the last 30% (unseen)."""
    if not res.trades:
        return {"trades": 0}, {"trades": 0}
    t0, t1 = res.trades[0].entry_time, res.trades[-1].exit_time
    cut = t0 + (t1 - t0) * in_sample
    a = [t for t in res.trades if t.entry_time < cut]
    b = [t for t in res.trades if t.entry_time >= cut]
    return metrics(res, a), metrics(res, b)
