"""Look-ahead check (idea from the Revelio Trading "ai-trading-contest" judge): cut the price data at a
few dates and re-run each strategy. Every signal and early exit before the cut must be exactly the same
as with the full data. If not, the strategy is reading bars that had not closed yet."""
import pandas as pd
import pytest

from fxcrew.strategies.registry import all_strategies
from test_backtest_smoke import synthetic

DATA = {"EURUSD": synthetic(1.08, 0.00005, days=45, seed=11), "GBPUSD": synthetic(1.27, 0.00006, days=45, seed=12),
        "GBPJPY": synthetic(190, 0.012, days=45, seed=13), "XAUUSD": synthetic(2600, 0.25, days=45, seed=14),
        "XTIUSD": synthetic(70, 0.012, days=45, seed=15)}
CUTS = (0.55, 0.75, 0.9)


def _sig(s):
    return (s.time, s.side, round(s.stop, 6), round(s.target, 6), s.exit_at)


@pytest.mark.parametrize("strat", all_strategies(), ids=lambda s: s.name)
def test_no_lookahead(strat):
    for sym in strat.symbols:
        full = DATA[sym]
        sigs = [_sig(s) for s in strat.signals(sym, full)]
        exits = list(strat.exit_times(sym, full))
        for frac in CUTS:
            cut = full.index[int(len(full) * frac)]
            part = full[full.index < cut]
            # a bar closing exactly at the cut is complete in the cut data
            want = [s for s in sigs if s[0] < cut]
            got = [_sig(s) for s in strat.signals(sym, part) if s.time < cut]
            assert got == want, f"{strat.name} {sym}: signals before {cut} change when later data is removed"
            assert [t for t in strat.exit_times(sym, part) if t < cut] == [t for t in exits if t < cut], \
                f"{strat.name} {sym}: early exits before {cut} change when later data is removed"
