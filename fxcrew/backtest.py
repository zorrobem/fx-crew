"""Bar-by-bar backtester on 1-minute data, using the real RiskManager.

Execution model (deliberately conservative):
- Signals fill at the OPEN of the first 1-minute bar after the signal bar closes.
- Data is BID. Longs buy at ask (bid + spread) and sell at bid; shorts the reverse.
- If stop and target are both inside the same 1-minute bar, the STOP is assumed.
- Gaps through the stop fill at the bar open (worse than the stop).
- Positions close 15 minutes before the trading-day rollover (intraday), unless the signal sets
  `exit_at` (overnight hold: backtest only, the live engine refuses it). Overnight holds pay swap
  (instruments.toml, triple on Wednesday).
- A strategy can ask for an early exit with `exit_times()`; the trade closes at the next open.
- Commission per lot from config/instruments.toml.
- Optional safety switch (fxcrew/safety.py): a setup is skipped while its last paper results sum <= 0.
- Historical news calendar is NOT available, so backtests do not apply news blackouts.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from .config import Instrument, RiskConfig, load_instruments, load_risk
from .risk import OrderRequest, RiskManager
from .safety import SafetySwitch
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
    # every signal's paper result (exit time, R), taken or not - what the safety switch reads
    paper: list[tuple[datetime, float]] = field(default_factory=list)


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


def _simulate_exit(arr: Arrays, k: int, trade: Trade, spread: float, deadline, breakeven_r: float | None = None) -> None:
    """Walk forward from fill bar index k until stop, target or deadline.
    breakeven_r: once price has gone this many R in favour (bar high/low), the stop moves to the entry
    price from the NEXT bar on (research option; the live engine does not do this yet)."""
    end = np.searchsorted(arr.index, np.datetime64(deadline), side="left")
    end = max(end, k + 1)
    s = trade.side
    trigger = trade.entry + s * breakeven_r * abs(trade.entry - trade.stop) if breakeven_r else None
    for j in range(k, min(end, len(arr.index))):
        if trigger is not None and j > k and (s > 0 and arr.h[j - 1] >= trigger or s < 0 and arr.l[j - 1] + spread <= trigger):
            trade.stop, trigger = trade.entry, None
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


def nights_held(entry: datetime, exit_: datetime, rollover_hour: int) -> int:
    """Swap nights between entry and exit: one per weekday rollover passed, three on Wednesday."""
    n = 0
    t = datetime.combine(entry.date(), datetime.min.time()) + timedelta(hours=rollover_hour)
    if t <= entry:
        t += timedelta(days=1)
    while t <= exit_:
        if t.weekday() < 5:
            n += 3 if t.weekday() == 2 else 1
        t += timedelta(days=1)
    return n


def _swap_per_unit(i: Instrument, side: int, entry: float, nights: int) -> float:
    pct = i.swap_long_pct_per_night if side > 0 else i.swap_short_pct_per_night
    return entry * pct / 100.0 * nights


def _close(trade: Trade, t, px: float, why: str) -> None:
    trade.exit_time, trade.exit, trade.exit_reason = pd.Timestamp(t).to_pydatetime(), float(px), why


def run(
    strategies: list[Strategy],
    data: dict[str, pd.DataFrame],
    name: str = "",
    cfg: RiskConfig | None = None,
    instruments: dict[str, Instrument] | None = None,
    safety_window: int | None = None,
    breakeven_r: float | None = None,
) -> Result:
    cfg = replace(cfg or load_risk(), mode="backtest", kill_switch_file="state/__never__")
    inst = instruments or load_instruments()
    rm = RiskManager(cfg, inst)
    q2u = _quote_to_usd_fn(data, inst)
    arrays = {s: Arrays(df) for s, df in data.items()}

    signals: list[Signal] = []
    exits: dict[tuple[str, str], np.ndarray] = {}
    for strat in strategies:
        for sym in strat.symbols:
            if sym in data:
                sigs = strat.signals(sym, data[sym])
                signals.extend(sigs)
                ex = np.array(sorted(strat.exit_times(sym, data[sym])), dtype="datetime64[ns]")
                for name in {x.strategy for x in sigs}:
                    exits[(name, sym)] = ex
    signals.sort(key=lambda s: s.time)

    def deadline(sig: Signal, t_fill: datetime):
        if sig.exit_at is not None:
            end = sig.exit_at
        else:
            end = datetime.combine(rm.trading_day(t_fill) + timedelta(days=1), datetime.min.time()) + timedelta(
                hours=cfg.day_rollover_utc_hour, minutes=-15)
        ex = exits.get((sig.strategy, sig.symbol))
        if ex is not None and len(ex):
            p = np.searchsorted(ex, np.datetime64(t_fill), side="right")
            if p < len(ex):
                end = min(end, pd.Timestamp(ex[p]).to_pydatetime())
        return end

    def fill_index(sig: Signal):
        arr = arrays[sig.symbol]
        k = np.searchsorted(arr.index, np.datetime64(sig.time), side="left")
        if k >= len(arr.index) or arr.index[k] - np.datetime64(sig.time) > np.timedelta64(sig.fill_within):
            return None  # market closed / data gap
        return k

    # Paper record: what every signal would have made in R (after costs), taken or not.
    paper: list[tuple[datetime, float]] = []
    switch = SafetySwitch(safety_window) if safety_window else None
    for sig in signals:
        k = fill_index(sig)
        if k is None:
            continue
        arr, i = arrays[sig.symbol], inst[sig.symbol]
        fill = arr.o[k] + (i.spread if sig.side > 0 else 0.0)
        risk = (fill - sig.stop) * sig.side
        if risk <= 0:
            continue
        t_fill = pd.Timestamp(arr.index[k]).to_pydatetime()
        pt = Trade(sig.strategy, sig.symbol, sig.side, sig.time, t_fill, fill, sig.stop, sig.target, 1.0, 0.0)
        _simulate_exit(arr, k, pt, i.spread, deadline(sig, t_fill), breakeven_r)
        cost = i.commission_per_lot_rt / (i.contract_size * q2u(sig.symbol, t_fill)) + _swap_per_unit(
            i, sig.side, fill, nights_held(t_fill, pt.exit_time, cfg.day_rollover_utc_hour))
        r = (sig.side * (pt.exit - fill) - cost) / risk
        paper.append((pt.exit_time, r))
        if switch:
            switch.record(sig.strategy, sig.symbol, pt.exit_time, r)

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
            move = t.side * (t.exit - t.entry) - _swap_per_unit(
                i, t.side, t.entry, nights_held(t.entry_time, t.exit_time, cfg.day_rollover_utc_hour))
            gross = move * i.contract_size * t.lots * q2u(t.symbol, t.exit_time)
            t.pnl_usd = gross - i.commission_per_lot_rt * t.lots
            equity += t.pnl_usd
            rm.record_closed_trade(t.pnl_usd, t.exit_time, equity)
            curve[t.exit_time] = equity
            closed.append(t)
        open_trades = [t for t in open_trades if t.exit_time > until]

    for sig in signals:
        settle(sig.time)
        arr = arrays[sig.symbol]
        k = fill_index(sig)
        if k is None:
            continue
        if switch and not switch.allows(sig.strategy, sig.symbol, sig.time):
            rejected["safety switch"] = rejected.get("safety switch", 0) + 1
            continue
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
        tr = Trade(sig.strategy, sig.symbol, sig.side, sig.time, t_fill, fill, sig.stop, sig.target,
                   d.lots, d.risk_usd, note=sig.note)
        _simulate_exit(arr, k, tr, i.spread, deadline(sig, t_fill), breakeven_r)
        open_trades.append(tr)

    settle(datetime.max)
    eq = pd.Series(curve, dtype=float).sort_index()
    return Result(name or "+".join(s.name for s in strategies), closed, rejected,
                  len(rm.lock_log), cfg.starting_balance, eq, sorted(paper))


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


def paper_metrics(res: Result) -> dict:
    """Every signal in R after costs, whether the account could take it or not (ignores account size)."""
    if not res.paper:
        return {"paper_trades": 0}
    rs = np.array([r for _, r in res.paper])
    cut = int(len(rs) * 0.7)
    win, loss = rs[rs > 0].sum(), -rs[rs < 0].sum()
    return {"paper_trades": len(rs), "paper_avg_R": round(float(rs.mean()), 3),
            "paper_PF": round(float(win / loss), 2) if loss else float("inf"),
            "paper_avg_R_first70%": round(float(rs[:cut].mean()), 3) if cut else None,
            "paper_avg_R_last30%": round(float(rs[cut:].mean()), 3) if len(rs) > cut else None}


def split_metrics(res: Result, in_sample: float = 0.7) -> tuple[dict, dict]:
    """Performance on the first 70% of the period vs the last 30% (unseen)."""
    if not res.trades:
        return {"trades": 0}, {"trades": 0}
    t0, t1 = res.trades[0].entry_time, res.trades[-1].exit_time
    cut = t0 + (t1 - t0) * in_sample
    a = [t for t in res.trades if t.entry_time < cut]
    b = [t for t in res.trades if t.entry_time >= cut]
    return metrics(res, a), metrics(res, b)
