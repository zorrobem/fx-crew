"""Forward-test report: how the watch-only (simulated) trades are doing versus the backtest.

  python -m fxcrew forward            # prints the report and saves journal/watch/forward_report.md
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from .live import WATCH_JOURNAL

# What the 3-year backtest showed (reports/research_crowd_williams.md), to compare against.
BACKTEST = {"lw_breakout": {"trades/week": 10.7, "win %": 44.8, "avg R": 0.066, "PF": 1.16}}


def _stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"trades": 0}
    pnl, r = t["pnl_usd"].astype(float), t["r"].astype(float)
    win, loss = pnl[pnl > 0].sum(), -pnl[pnl <= 0].sum()
    return {"trades": len(t), "win %": round((pnl > 0).mean() * 100, 1), "avg R": round(r.mean(), 3),
            "PF": round(win / loss, 2) if loss else float("inf"), "net $": round(pnl.sum(), 2)}


def report() -> str:
    trades_p, dec_p = WATCH_JOURNAL / "trades.csv", WATCH_JOURNAL / "decisions.csv"
    out = ["# Forward test (watch-only, simulated trades - no orders sent)\n",
           f"Made {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC.\n"]
    if not trades_p.exists() and not dec_p.exists():
        return "\n".join(out + ["No signals yet."])
    t = pd.read_csv(trades_p, parse_dates=["opened", "closed"]) if trades_p.exists() else pd.DataFrame()
    d = pd.read_csv(dec_p) if dec_p.exists() else pd.DataFrame()
    strategies = sorted(set(t.get("strategy", pd.Series(dtype=str))) | set(d.get("strategy", pd.Series(dtype=str))))
    for s in strategies:
        ts = t[t.strategy == s] if len(t) else t
        out.append(f"\n## {s}\n")
        st = _stats(ts)
        if len(ts):
            weeks = max((ts.closed.max() - ts.opened.min()).days / 7, 1)
            st["trades/week"] = round(len(ts) / weeks, 1)
        out.append("Forward: " + ", ".join(f"{k} {v}" for k, v in st.items()))
        if s in BACKTEST:
            out.append("Backtest: " + ", ".join(f"{k} {v}" for k, v in BACKTEST[s].items()))
        if len(ts):
            out.append("\n" + pd.DataFrame({sym: _stats(g) for sym, g in ts.groupby("symbol")}).T.to_markdown())
            out.append("\nExits: " + ", ".join(f"{k} {v}" for k, v in ts.reason.value_counts().items()))
        ds = d[(d.strategy == s) & (d.approved.astype(str) != "True")] if len(d) else d
        if len(ds):
            reasons = ds.reason.astype(str).str.split(":").str[0].value_counts()
            out.append("\nSkipped signals: " + ", ".join(f"{k} {v}" for k, v in reasons.items()))
    out.append("\nJudge only after about 100 trades; a few weeks can look good or bad by chance.")
    return "\n".join(out)


def main() -> None:
    text = report()
    WATCH_JOURNAL.mkdir(parents=True, exist_ok=True)
    (WATCH_JOURNAL / "forward_report.md").write_text(text + "\n")
    print(text)
