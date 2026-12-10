from dataclasses import replace
from datetime import datetime, timedelta

import pandas as pd

from fxcrew import backtest as bt
from fxcrew.broker.paper import PaperBroker
from fxcrew.config import load_risk
from fxcrew.engine import Engine, Journal
from fxcrew.safety import SafetySwitch
from fxcrew.strategies.base import Signal, Strategy
from test_backtest_smoke import synthetic

T0 = datetime(2025, 1, 1)


def test_switch_needs_full_window_then_follows_sum():
    sw = SafetySwitch(window=3)
    for i, r in enumerate([-1.0, -1.0]):
        sw.record("s", "EURUSD", T0 + timedelta(hours=i), r)
    assert sw.allows("s", "EURUSD", T0 + timedelta(days=1))          # only 2 results: not enough evidence
    sw.record("s", "EURUSD", T0 + timedelta(hours=2), 1.5)
    assert not sw.allows("s", "EURUSD", T0 + timedelta(days=1))      # -0.5 over last 3 -> paused
    sw.record("s", "EURUSD", T0 + timedelta(hours=3), 1.0)
    assert sw.allows("s", "EURUSD", T0 + timedelta(days=1))          # -1 +1.5 +1 = +1.5 -> on again
    assert not sw.allows("s", "EURUSD", T0 + timedelta(hours=2, minutes=30))  # only results known by then
    assert sw.allows("s", "GBPUSD", T0)                               # per setup


class Always(Strategy):
    """Buys every hour with a tight stop, so most paper trades lose."""
    name, symbols = "always", ("EURUSD",)

    def signals(self, symbol, m1):
        out = []
        for t in m1.index[m1.index.minute == 0][24:]:
            px = float(m1.loc[t, "close"])
            out.append(Signal(t.to_pydatetime(), symbol, 1, px, px - 0.0002, px + 0.0002, self.name))
        return out


def test_backtest_switch_only_ever_removes_trades():
    data = {"EURUSD": synthetic(1.08, 0.00005, days=20, seed=3)}
    off = bt.run([Always()], data)
    on = bt.run([Always()], data, safety_window=20)
    assert len(off.paper) == len(on.paper)                 # the paper record does not depend on the switch
    assert len(on.trades) <= len(off.trades)
    if sum(r for _, r in off.paper[:20]) <= 0:
        assert on.rejected.get("safety switch", 0) > 0


class Overnight(Strategy):
    name, symbols = "overnight", ("EURUSD",)

    def signals(self, symbol, m1):
        out = []
        for t in m1.index[(m1.index.hour == 9) & (m1.index.minute == 59)]:   # signal at the 10:00 bar close
            px = float(m1.loc[t, "close"])
            close = t.to_pydatetime() + timedelta(minutes=1)
            out.append(Signal(close, symbol, 1, px, px - 0.002, px + 0.004, self.name,
                              exit_at=close + timedelta(days=2)))
        return out


def test_engine_refuses_overnight_holds(tmp_path):
    data = {"EURUSD": synthetic(1.08, 0.00005, days=10, seed=1)}
    cfg = replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"))
    broker = PaperBroker(data, datetime(2025, 1, 7, 9, 0))
    eng = Engine(broker, [Overnight()], cfg=cfg, journal=Journal(tmp_path / "j"))
    for _ in range(12 * 3):
        broker.advance(5); eng.tick()
    assert broker.positions() == []
    dec = pd.read_csv(tmp_path / "j" / "decisions.csv")
    assert (dec.reason.str.contains("overnight")).any() and not dec.approved.any()


def test_overnight_backtest_pays_swap():
    assert bt.nights_held(datetime(2025, 1, 6, 10), datetime(2025, 1, 6, 20), 21) == 0
    assert bt.nights_held(datetime(2025, 1, 6, 10), datetime(2025, 1, 7, 10), 21) == 1
    assert bt.nights_held(datetime(2025, 1, 8, 10), datetime(2025, 1, 9, 10), 21) == 3   # Wednesday triple
    assert bt.nights_held(datetime(2025, 1, 10, 10), datetime(2025, 1, 13, 10), 21) == 1  # Fri night only
