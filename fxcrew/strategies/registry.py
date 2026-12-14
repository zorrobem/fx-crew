"""All strategies available for backtesting, by name."""
from .classics import AsianBreakout, TrendPullback
from .consolidation_atr import ConsolidationATR
from .crowd import crowd_strategies
from .gold_clock import GoldClock
from .gold_ibs import GoldIBS
from .malaysian_snr import MalaysianSnR
from .session_liquidity import SessionLiquidity
from .supply_demand import SupplyDemand


def _variant(strategy, suffix):
    strategy.name += suffix
    return strategy


def rr_variants():
    """Same rules, different profit target (R multiple). Compare them on the FIRST 70% of
    the data only; the last 30% then confirms or rejects the choice (never tune on it)."""
    return [
        _variant(SessionLiquidity("15min", rr=1.5), "_1.5R"),
        _variant(SessionLiquidity("15min", rr=3.0), "_3R"),
        _variant(MalaysianSnR(rr=1.5), "_1.5R"),
        _variant(MalaysianSnR(rr=3.0), "_3R"),
        _variant(TrendPullback(rr=1.5), "_1.5R"),
        _variant(TrendPullback(rr=3.0), "_3R"),
        _variant(AsianBreakout(rr=2.0), "_2R"),
        _variant(AsianBreakout(rr=3.0), "_3R"),
    ]


def all_strategies():
    return [
        SessionLiquidity("15min"),
        SessionLiquidity("30min"),
        SessionLiquidity("15min", trend_filter=False),
        ConsolidationATR(),
        MalaysianSnR(),
        MalaysianSnR(trend_filter=False),
        AsianBreakout(),
        TrendPullback(),
    ] + rr_variants() + [
        SupplyDemand("reversal"),
        SupplyDemand("breakout"),
        SupplyDemand("both"),
        GoldIBS(),
        GoldClock("asia"),
        GoldClock("london"),
    ] + crowd_strategies()


def by_name():
    return {s.name: s for s in all_strategies()}
