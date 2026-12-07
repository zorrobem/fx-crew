"""Guards the owner's rules. If this fails, someone loosened a limit."""
from fxcrew.config import load_risk


def test_owner_risk_rules_unchanged_or_stricter():
    cfg = load_risk()
    assert cfg.live_enabled is False, "live trading must stay off until the owner enables it"
    assert cfg.live_requires_trade_approval is True
    assert cfg.mode in ("backtest", "paper", "demo")
    assert cfg.max_risk_per_trade_pct <= 1.5
    assert 0 < cfg.risk_per_trade_pct <= cfg.max_risk_per_trade_pct
    assert cfg.max_losses_per_day <= 5
    assert cfg.max_daily_loss_pct <= 3.0
    assert cfg.require_stop_loss is True
    assert set(cfg.allowed_symbols) <= {"XAUUSD", "EURUSD", "GBPUSD", "GBPJPY", "XTIUSD"}
    assert cfg.max_open_positions <= 2
    assert cfg.news_blackout_minutes_before >= 15 and cfg.news_blackout_minutes_after >= 15
    assert cfg.major_news_minutes_before >= 30 and cfg.major_news_minutes_after >= 60
    assert cfg.close_before_major_news_minutes >= 5
