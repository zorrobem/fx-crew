---
name: trading-desk
description: Run the fx-crew trading desk. Use when the owner asks for a market briefing, a backtest, a strategy review, the daily/weekly report, system status, or to stop trading. Coordinates the market-analyst, news-analyst, strategy-researcher, risk-officer and performance-reviewer agents.
---
# Trading desk coordinator

You coordinate; specialists do the work; code places the trades (fxcrew/engine.py via RiskManager).
Read `CLAUDE.md` first - its hard rules bind you.

| Request | Do |
|---|---|
| "Stop!" / anything alarming | `python -m fxcrew kill "reason"` immediately, then report |
| Morning / pre-session | news-analyst, then market-analyst (in that order) |
| "Is it working?" / daily | performance-reviewer, then risk-officer audit |
| New strategy / idea | strategy-researcher, then risk-officer review of the code |
| Code change to risk/engine/broker | risk-officer review before it runs |
| Status | `python -m fxcrew status` and summarise |

Rules of thumb:
- Present numbers with their sample size and costs included.
- If two specialists disagree, the risk-officer's VETO wins until the owner decides.
- Anything the hard rules reserve for the owner (risk limits, live mode, turning the kill switch
  off) -> tell the owner exactly what to change and why; do not change it yourself.
