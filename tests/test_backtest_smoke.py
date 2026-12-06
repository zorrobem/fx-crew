"""End-to-end run of every strategy on synthetic data: no crashes, rules respected."""
import numpy as np
import pandas as pd
import pytest

from fxcrew import backtest as bt
from fxcrew.strategies.registry import all_strategies


def synthetic(start_price, vol, days=60, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-06", periods=days * 1440, freq="1min")
    idx = idx[idx.weekday < 5]
    steps = rng.standard_t(4, len(idx)) * vol
    close = start_price + np.cumsum(steps)
    open_ = np.concatenate([[start_price], close[:-1]])
    wick = np.abs(rng.normal(0, vol, len(idx)))
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + wick,
                         "low": np.minimum(open_, close) - wick, "close": close,
                         "volume": 1.0}, index=idx)


@pytest.fixture(scope="module")
def data():
    return {"EURUSD": synthetic(1.08, 0.00005, seed=1), "GBPUSD": synthetic(1.27, 0.00006, seed=2),
            "GBPJPY": synthetic(190, 0.012, seed=3), "XAUUSD": synthetic(2600, 0.25, seed=4),
            "XTIUSD": synthetic(70, 0.012, seed=5)}


@pytest.mark.parametrize("strat", all_strategies(), ids=lambda s: s.name)
def test_strategy_runs_and_obeys_rules(strat, data):
    res = bt.run([strat], data)
    for t in res.trades:
        assert t.risk_usd <= 0.015 * 4000            # never above 1.5% even after gains
        assert (t.entry - t.stop) * t.side > 0       # stop on the right side
        assert t.exit_time >= t.entry_time
        assert t.entry_time >= t.signal_time         # no look-ahead fills
        assert t.pnl_usd >= -t.risk_usd * 1.5 - 1    # losses bounded near planned risk (gaps aside)
    # daily stop respected: never more than 5 losses on a trading day
    losses = pd.Series([t.pnl_usd < 0 for t in res.trades],
                       index=[(pd.Timestamp(t.exit_time) - pd.Timedelta(hours=21)).date() for t in res.trades])
    if len(losses):
        assert losses.groupby(level=0).sum().max() <= 5
        daily = pd.Series([t.pnl_usd for t in res.trades], index=losses.index).groupby(level=0).sum()
        assert daily.min() >= -0.03 * 4000          # 3% daily cap (generous equity bound)
    bt.metrics(res)
