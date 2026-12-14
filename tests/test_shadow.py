"""Watch-only forward test: the shadow broker must never send an order to the real broker, and its
simulated trades must follow stops/targets and be journaled."""
from dataclasses import replace
from datetime import datetime

import pandas as pd

from fxcrew.broker.paper import PaperBroker
from fxcrew.broker.shadow import ShadowBroker
from fxcrew.config import load_risk
from fxcrew.engine import Engine, Journal
from fxcrew.strategies.classics import TrendPullback
from fxcrew.strategies.crowd import LWBreakout
from test_backtest_smoke import synthetic


def _setup(tmp_path):
    data = {"EURUSD": synthetic(1.08, 0.00005, days=20, seed=1), "GBPUSD": synthetic(1.27, 0.00006, days=20, seed=2),
            "GBPJPY": synthetic(190, 0.012, days=20, seed=3), "XAUUSD": synthetic(2600, 0.25, days=20, seed=4),
            "XTIUSD": synthetic(70, 0.012, days=20, seed=5)}
    real = PaperBroker(data, datetime(2025, 1, 8, 0, 0))
    real.place = lambda *a, **k: (_ for _ in ()).throw(AssertionError("an order reached the real broker"))
    state = tmp_path / "shadow.json"
    shadow = ShadowBroker(real, 2000.0, state)
    cfg = replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"))
    eng = Engine(shadow, [LWBreakout(), TrendPullback()], cfg=cfg, journal=Journal(tmp_path / "watch"))
    return real, shadow, eng, state


def test_shadow_trades_without_orders(tmp_path):
    real, shadow, eng, state = _setup(tmp_path)
    reloaded = False
    for _ in range(5 * 24 * 12):
        real.advance(5)
        shadow.sync()
        eng.tick()
        if shadow.positions() and not reloaded:
            # a restart must not lose open simulated positions
            again = ShadowBroker(real, 2000.0, state)
            assert [p.id for p in again.positions()] == [p.id for p in shadow.positions()]
            reloaded = True
    assert real.positions() == []
    trades = pd.read_csv(tmp_path / "watch" / "trades.csv")
    assert len(trades) > 0
    assert set(trades.reason) <= {"stop", "target", "end of day"}
    assert abs(shadow.equity() - (2000 + trades.pnl_usd.sum() + 0)) < 1.0 or shadow.positions()
    for r in trades.itertuples():
        if r.reason == "stop":
            assert r.r < 0
        if r.reason == "target":
            assert r.r > 0
