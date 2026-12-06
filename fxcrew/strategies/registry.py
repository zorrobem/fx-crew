"""All strategies available for backtesting, by name."""
from .classics import AsianBreakout, TrendPullback
from .consolidation_atr import ConsolidationATR
from .malaysian_snr import MalaysianSnR
from .session_liquidity import SessionLiquidity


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
    ]


def by_name():
    return {s.name: s for s in all_strategies()}
