"""The trading engine: one tick per closed minute.

Each tick:
1. Kill switch on?  -> close everything, stop.
2. Collect trades the broker closed (stops/targets) -> tell the risk manager.
3. Ask each enabled strategy for signals on the latest data; keep only signals
   from the bar that just closed.
4. Every signal goes through the RiskManager; approved orders are sent with
   the stop-loss and take-profit attached at the broker.
5. Everything is written to the journal (journal/decisions.csv, journal/trades.csv).
"""
from __future__ import annotations

import csv
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from .broker.base import Broker
from .config import ROOT, RiskConfig, load_instruments, load_risk
from .risk import OrderRequest, RiskManager
from .safety import SafetySwitch
from .strategies.base import Strategy

JOURNAL = ROOT / "journal"


class Journal:
    def __init__(self, folder: Path = JOURNAL):
        folder.mkdir(exist_ok=True)
        self.decisions = folder / "decisions.csv"
        self.trades = folder / "trades.csv"

    def _append(self, path: Path, row: dict):
        new = not path.exists()
        with path.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)

    def decision(self, t, strategy, symbol, side, approved, reason, lots=0.0, risk_usd=0.0, note=""):
        self._append(self.decisions, dict(time=t, strategy=strategy, symbol=symbol, side=side,
                                          approved=approved, reason=reason, lots=lots,
                                          risk_usd=round(risk_usd, 2), note=note))

    def closed(self, ct):
        p = ct.position
        self._append(self.trades, dict(opened=p.opened, closed=ct.closed, strategy=p.strategy, symbol=p.symbol,
                                       side=p.side, lots=p.lots, entry=p.entry, stop=p.stop, target=p.target,
                                       exit=ct.exit, reason=ct.reason, pnl_usd=round(ct.pnl_usd, 2),
                                       r=round(ct.pnl_usd / p.risk_usd, 2) if p.risk_usd else 0))


class Engine:
    def __init__(self, broker: Broker, strategies: list[Strategy], cfg: RiskConfig | None = None,
                 news=None, approver=None, journal: Journal | None = None, lookback_days: int = 15,
                 safety: SafetySwitch | None = None):
        self.cfg = cfg or load_risk()
        if self.cfg.mode == "live" and broker.is_demo:
            raise ValueError("risk config says live but broker is demo - refusing ambiguous setup")
        if self.cfg.mode != "live" and not broker.is_demo:
            raise ValueError("broker is a LIVE account but mode is not live - refusing")
        self.broker = broker
        self.strategies = strategies
        self.rm = RiskManager(self.cfg, load_instruments(), news_blackouts=news, approver=approver)
        self.journal = journal or Journal()
        self.lookback = lookback_days
        self.seen: set = set()
        # paper-record safety switch (fxcrew/safety.py); filled by whoever runs the engine (see live.py)
        self.safety = safety
        self.halted = False

    def tick(self) -> None:
        now = self.broker.now()
        if self.cfg.kill_switch_path.exists():
            if not self.halted:
                for ct in self.broker.close_all("kill switch"):
                    self.journal.closed(ct)
                self.halted = True
            return
        self.halted = False

        for ct in self.broker.poll_closed():
            self.rm.record_closed_trade(ct.pnl_usd, ct.closed, self.broker.equity())
            self.journal.closed(ct)

        self.rm.roll_day(now, self.broker.equity())
        # flat before the trading day rolls over (intraday only)
        day_end = datetime.combine(self.rm.trading_day(now) + timedelta(days=1), datetime.min.time()) \
            + timedelta(hours=self.cfg.day_rollover_utc_hour, minutes=-15)
        if now >= day_end:
            for ct in self.broker.close_all("end of day"):
                self.rm.record_closed_trade(ct.pnl_usd, ct.closed, self.broker.equity())
                self.journal.closed(ct)
            return

        major_soon = getattr(self.rm.news_blackouts, "major_soon", None)
        if major_soon:
            for sym in {p.symbol for p in self.broker.positions()}:
                event = major_soon(sym, now)
                if event:
                    for ct in self.broker.close_symbol(sym, f"major news: {event}"):
                        self.rm.record_closed_trade(ct.pnl_usd, ct.closed, self.broker.equity())
                        self.journal.closed(ct)

        for strat in self.strategies:
            for sym in strat.symbols:
                m1 = self.broker.m1_bars(sym, self.lookback)
                if m1.empty:
                    continue
                for sig in strat.signals(sym, m1):
                    key = (sig.strategy, sig.symbol, sig.time)
                    # only act on a signal from the bar that just closed
                    if key in self.seen or not (now - timedelta(minutes=2) < sig.time <= now):
                        continue
                    self.seen.add(key)
                    if sig.exit_at is not None and sig.exit_at > day_end:
                        self.journal.decision(now, sig.strategy, sig.symbol, sig.side, False,
                                              "holds overnight - backtest only, not allowed live", note=sig.note)
                        continue
                    if self.safety and not self.safety.allows(sig.strategy, sig.symbol, now):
                        self.journal.decision(now, sig.strategy, sig.symbol, sig.side, False,
                                              "safety switch: this setup's recent paper results are negative",
                                              note=sig.note)
                        continue
                    self._try(sig, now)

    def _try(self, sig, now):
        positions = self.broker.positions()
        order = OrderRequest(sig.symbol, sig.side, sig.entry_ref, sig.stop, sig.target, now, sig.strategy,
                             note=sig.note)
        d = self.rm.check(order, self.broker.equity(), [p.symbol for p in positions],
                          self.broker.quote_to_usd(sig.symbol), open_risk_usd=sum(p.risk_usd for p in positions))
        if d.approved:
            try:
                self.broker.place(sig.symbol, sig.side, d.lots, sig.stop, sig.target, sig.strategy, d.risk_usd)
            except Exception as e:  # broker refused / watch-only / connection problem: journal it, keep running
                self.journal.decision(now, sig.strategy, sig.symbol, sig.side, False, f"not sent: {e}",
                                      d.lots, d.risk_usd, sig.note)
                return
        self.journal.decision(now, sig.strategy, sig.symbol, sig.side, d.approved, d.reason, d.lots, d.risk_usd, sig.note)
