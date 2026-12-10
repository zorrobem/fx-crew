"""Load the TOML configuration files."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


@dataclass(frozen=True)
class RiskConfig:
    mode: str
    live_enabled: bool
    live_requires_trade_approval: bool
    starting_balance: float
    account_currency: str
    risk_per_trade_pct: float
    max_risk_per_trade_pct: float
    max_losses_per_day: int
    max_daily_loss_pct: float
    day_rollover_utc_hour: int
    max_open_positions: int
    one_position_per_symbol: bool
    require_stop_loss: bool
    min_reward_risk: float
    allowed_symbols: tuple[str, ...]
    news_blackout_minutes_before: int
    news_blackout_minutes_after: int
    kill_switch_file: str
    major_news_minutes_before: int = 30
    major_news_minutes_after: int = 60
    close_before_major_news_minutes: int = 5

    @property
    def kill_switch_path(self) -> Path:
        return ROOT / self.kill_switch_file


@dataclass(frozen=True)
class Instrument:
    symbol: str
    contract_size: float
    pip: float
    quote: str
    spread: float
    commission_per_lot_rt: float
    min_lot: float
    lot_step: float
    dukascopy: str
    price_divisor: int
    # overnight financing ("swap"), % of the position's value charged per night held (triple on Wednesday)
    swap_long_pct_per_night: float = 0.0
    swap_short_pct_per_night: float = 0.0


def load_risk(path: Path | None = None) -> RiskConfig:
    data = tomllib.loads((path or CONFIG_DIR / "risk.toml").read_text())
    data["allowed_symbols"] = tuple(data["allowed_symbols"])
    return RiskConfig(**data)


def load_instruments(path: Path | None = None) -> dict[str, Instrument]:
    data = tomllib.loads((path or CONFIG_DIR / "instruments.toml").read_text())
    return {sym: Instrument(symbol=sym, **spec) for sym, spec in data.items()}
