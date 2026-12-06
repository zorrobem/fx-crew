from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from fxcrew.broker.paper import PaperBroker
from fxcrew.config import load_risk
from fxcrew.engine import Engine, Journal
from fxcrew.strategies.classics import TrendPullback
from fxcrew.strategies.session_liquidity import SessionLiquidity
from test_backtest_smoke import synthetic


@pytest.fixture
def setup(tmp_path):
    data = {"EURUSD": synthetic(1.08, 0.00005, days=30, seed=1), "GBPUSD": synthetic(1.27, 0.00006, days=30, seed=2),
            "GBPJPY": synthetic(190, 0.012, days=30, seed=3), "XAUUSD": synthetic(2600, 0.25, days=30, seed=4),
            "XTIUSD": synthetic(70, 0.012, days=30, seed=5)}
    cfg = replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"))
    broker = PaperBroker(data, datetime(2025, 1, 22, 0, 0))
    eng = Engine(broker, [TrendPullback(), SessionLiquidity("15min", trend_filter=False)], cfg=cfg,
                 journal=Journal(tmp_path / "journal"))
    return eng, broker, cfg, tmp_path


def run(eng, broker, hours):
    for _ in range(hours * 12):
        broker.advance(5)
        eng.tick()


def test_engine_trades_and_journals(setup):
    eng, broker, cfg, tmp = setup
    run(eng, broker, 72)
    assert (tmp / "journal" / "decisions.csv").exists()
    assert len(broker.positions()) <= cfg.max_open_positions
    for p in broker.positions():
        assert p.risk_usd <= broker.equity() * 0.015 + 1


def test_kill_switch_closes_everything(setup):
    eng, broker, cfg, tmp = setup
    for _ in range(200):
        broker.advance(5); eng.tick()
        if broker.positions():
            break
    cfg.kill_switch_path.write_text("test")
    eng.tick()
    assert broker.positions() == []
    run(eng, broker, 24)
    assert broker.positions() == []


def test_refuses_live_account_in_paper_mode(setup):
    eng, broker, cfg, _ = setup
    broker.is_demo = False
    with pytest.raises(ValueError):
        Engine(broker, [], cfg=cfg)
