"""The risk manager: every order must pass here before it reaches a broker.

These checks are code, not AI judgement. A strategy or an agent cannot skip them.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional

from .config import Instrument, RiskConfig

LIVE_ENV_VAR = "FXCREW_ALLOW_LIVE"
LIVE_ENV_VALUE = "I_ACCEPT_REAL_MONEY_RISK"


@dataclass
class OrderRequest:
    symbol: str
    side: int                 # +1 buy, -1 sell
    entry: float
    stop: float
    target: Optional[float]
    time: datetime            # UTC, timezone-naive
    strategy: str
    risk_pct: Optional[float] = None
    note: str = ""


@dataclass
class RiskDecision:
    approved: bool
    reason: str
    lots: float = 0.0
    risk_usd: float = 0.0


@dataclass
class DayState:
    key: object = None
    start_equity: float = 0.0
    losses: int = 0
    realized: float = 0.0
    locked_reason: str = ""


class RiskManager:
    def __init__(
        self,
        cfg: RiskConfig,
        instruments: dict[str, Instrument],
        news_blackouts: Optional[Callable[[str, datetime], Optional[str]]] = None,
        approver: Optional[Callable[[OrderRequest, float], bool]] = None,
    ):
        self.cfg = cfg
        self.instruments = instruments
        self.news_blackouts = news_blackouts
        self.approver = approver
        self.day = DayState()
        self.lock_log: list[tuple[object, str]] = []

    # ---------- trading day bookkeeping ----------
    def trading_day(self, t: datetime):
        return (t - timedelta(hours=self.cfg.day_rollover_utc_hour)).date()

    def roll_day(self, t: datetime, equity: float) -> None:
        key = self.trading_day(t)
        if key != self.day.key:
            self.day = DayState(key=key, start_equity=equity)

    def record_closed_trade(self, pnl_usd: float, t: datetime, equity_after: float) -> None:
        self.roll_day(t, equity_after - pnl_usd)
        self.day.realized += pnl_usd
        if pnl_usd < 0:
            self.day.losses += 1
        if not self.day.locked_reason:
            if self.day.losses >= self.cfg.max_losses_per_day:
                self._lock(f"{self.day.losses} losing trades today")
            elif self.day.realized <= -self.day.start_equity * self.cfg.max_daily_loss_pct / 100:
                self._lock(f"daily loss {self.day.realized:.2f} hit {self.cfg.max_daily_loss_pct}% limit")

    def _lock(self, reason: str) -> None:
        self.day.locked_reason = reason
        self.lock_log.append((self.day.key, reason))

    # ---------- sizing ----------
    def per_lot_risk_usd(self, inst: Instrument, entry: float, stop: float, quote_to_usd: float) -> float:
        price_risk = abs(entry - stop) + inst.spread
        return price_risk * inst.contract_size * quote_to_usd + inst.commission_per_lot_rt

    # ---------- the gate ----------
    def check(
        self,
        order: OrderRequest,
        equity: float,
        open_symbols: list[str],
        quote_to_usd: float = 1.0,
        open_risk_usd: float = 0.0,
    ) -> RiskDecision:
        """open_risk_usd: total amount the currently open positions would lose if stopped."""
        cfg = self.cfg
        reject = lambda why: RiskDecision(False, why)

        if cfg.kill_switch_path.exists():
            return reject("kill switch is on")

        if cfg.mode == "live":
            if not cfg.live_enabled or os.environ.get(LIVE_ENV_VAR) != LIVE_ENV_VALUE:
                return reject("live trading is disabled")
        elif cfg.mode not in ("backtest", "paper", "demo"):
            return reject(f"unknown mode {cfg.mode!r}")

        if order.symbol not in cfg.allowed_symbols or order.symbol not in self.instruments:
            return reject(f"{order.symbol} is not an allowed market")

        self.roll_day(order.time, equity)
        if self.day.locked_reason:
            return reject(f"stopped for the day: {self.day.locked_reason}")

        if order.side not in (1, -1):
            return reject("side must be +1 or -1")
        if cfg.require_stop_loss and (order.stop is None or not math.isfinite(order.stop)):
            return reject("no stop-loss")
        if (order.entry - order.stop) * order.side <= 0:
            return reject("stop-loss is on the wrong side of entry")
        if order.target is not None:
            if (order.target - order.entry) * order.side <= 0:
                return reject("take-profit is on the wrong side of entry")
            rr = abs(order.target - order.entry) / abs(order.entry - order.stop)
            if rr < cfg.min_reward_risk:
                return reject(f"reward:risk {rr:.2f} below {cfg.min_reward_risk}")

        if self.news_blackouts:
            event = self.news_blackouts(order.symbol, order.time)
            if event:
                return reject(f"news blackout: {event}")

        # worst case: every open trade loses too - must not pass the 5-loss limit
        if self.day.losses + len(open_symbols) >= cfg.max_losses_per_day:
            return reject("open trades could reach the daily loss-count limit")
        if len(open_symbols) >= cfg.max_open_positions:
            return reject("max open positions reached")
        if cfg.one_position_per_symbol and order.symbol in open_symbols:
            return reject(f"already in a {order.symbol} position")

        pct = order.risk_pct if order.risk_pct is not None else cfg.risk_per_trade_pct
        if pct > cfg.max_risk_per_trade_pct:
            return reject(f"requested risk {pct}% above max {cfg.max_risk_per_trade_pct}%")
        if pct <= 0:
            return reject("risk must be positive")

        inst = self.instruments[order.symbol]
        risk_budget = equity * pct / 100
        # never let stop-outs (this trade + all open ones) break the daily loss limit
        daily_room = self.day.start_equity * cfg.max_daily_loss_pct / 100 + self.day.realized - open_risk_usd
        risk_budget = min(risk_budget, daily_room)
        per_lot = self.per_lot_risk_usd(inst, order.entry, order.stop, quote_to_usd)
        if risk_budget <= 0 or per_lot <= 0:
            return reject("no risk budget left today")
        lots = math.floor(risk_budget / per_lot / inst.lot_step + 1e-9) * inst.lot_step
        lots = round(lots, 8)
        if lots < inst.min_lot:
            return reject(
                f"stop too wide for the account: min lot risks ${per_lot * inst.min_lot:.2f}, budget ${risk_budget:.2f}"
            )
        risk_usd = lots * per_lot
        if risk_usd > equity * cfg.max_risk_per_trade_pct / 100 + 1e-6:
            return reject("sized risk above hard ceiling")

        if cfg.mode == "live" and cfg.live_requires_trade_approval:
            if not self.approver or not self.approver(order, lots):
                return reject("not approved by the account owner")

        return RiskDecision(True, "ok", lots=lots, risk_usd=risk_usd)
