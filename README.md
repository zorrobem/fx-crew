# fx-crew

An AI trading desk for **XAUUSD, EURUSD, GBPUSD, GBPJPY and XTIUSD (WTI crude)**, built for an
IC Markets cTrader account. **Paper/demo only** until the owner deliberately enables live trading.

> Trading is risky and most retail traders lose money. Backtests are not guarantees.
> The strategies "inspired by" Raja Banks and Shawn Lucas are our interpretation of their
> publicly described ideas, not their official methods.

## How it works
- **Code trades, AI thinks.** A Python engine checks strategy rules on each closed candle and
  sends orders, with the stop-loss and take-profit attached at the broker. Claude agents brief,
  research, audit and report. They cannot place trades directly.
- **Every order passes the risk manager** (`fxcrew/risk.py`), which enforces the owner's rules in code.

## Owner's risk rules (`config/risk.toml`)
| Rule | Value |
|---|---|
| Risk per trade | 1% (hard max 1.5%), sized from the stop distance incl. spread + commission |
| Daily stop | 5 losing trades **or** -3% for the day, whichever first; open trades count toward both |
| Positions | max 2 open, one per market |
| Stop-loss | required on every order |
| Markets | XAUUSD, EURUSD, GBPUSD, GBPJPY, XTIUSD only |
| News | no new trades 15 min before/after high-impact events (USD/EUR/GBP/JPY + oil inventories) |
| Major news | US jobs report, US CPI, Fed/ECB/BoE/BoJ rate decisions: no new trades 30 min before to 60 min after; the bot's open trades on that market closed 5 min before |
| Trading day | resets 21:00 UTC (5pm New York); all positions closed 15 min before |
| Live trading | off; needs `live_enabled`, an env var, and per-trade owner approval |
| Kill switch | `python -m fxcrew kill "reason"` closes everything and blocks new trades |

`tests/test_risk_config.py` fails if anyone loosens these.

## Strategies (`fxcrew/strategies/`)
| Name | Idea | Markets | Timeframe |
|---|---|---|---|
| `session_liquidity_15min` / `_30min` | Raja Banks-inspired: sweep of Asian (London open) or London (NY open) range, reversal entry, 2R, 4H trend filter | all 5 | 15m / 30m |
| `consolidation_atr_5m` | Shawn Lucas-inspired: tight 1m consolidation, 5m breakout close, target = daily ATR / 3 | EURUSD | 1m + 5m |
| `malaysian_snr` | Malaysian SnR: first touch of a fresh 1H A/V body level, 15m rejection entry, 2R | all 5 | 1H + 15m |
| `asian_breakout_15m` | Classic London breakout of a compressed Asian range (control vs. sweeps) | all 5 | 15m |
| `trend_pullback_15m` | 1H EMA50/200 trend, 15m pullback to EMA20 | all 5 | 1H + 15m |

Only strategies that pass the bar in `.claude/agents/strategy-researcher.md` (>= 100 trades,
positive average R in both the first 70% and the unseen last 30%, profit factor > 1.15 after costs)
go to demo.

## Agents (`.claude/agents/`, coordinated by the `trading-desk` skill)
market-analyst - news-analyst - strategy-researcher - risk-officer (veto) - performance-reviewer

## Usage
```bash
pip install -r requirements.txt
python -m pytest -q
python -m fxcrew download --years 1        # Dukascopy 1-minute history (slow: rate-limited)
python -m fxcrew backtest                  # all strategies -> reports/backtest_*.md
python -m fxcrew news                      # this week's high-impact events
python -m fxcrew status
python -m fxcrew kill "reason"
```

## Connecting the cTrader demo account (`fxcrew/broker/ctrader.py`)
Demo accounts only: the connector refuses a live account, a non-USD account, the live
endpoint, and any symbol whose contract size differs from `config/instruments.toml`.
Orders are market orders with stop-loss and take-profit attached at the broker.

1. In the Open API portal: **Credentials** gives the client id and secret; **Sandbox** with
   scope "Account info and trading" gives an access token and refresh token. Grant the
   demo account only.
2. On the machine that will run the bot (never in this repo or in chat):
   ```bash
   mkdir -p ~/.config/fxcrew && nano ~/.config/fxcrew/ctrader.env && chmod 600 ~/.config/fxcrew/ctrader.env
   ```
   with the lines `CTRADER_CLIENT_ID=`, `CTRADER_CLIENT_SECRET=`, `CTRADER_ACCESS_TOKEN=`,
   `CTRADER_REFRESH_TOKEN=`, `CTRADER_ACCOUNT_ID=` (the demo account number, digits only).
   Never put the real values in this README or anywhere in the repo.
   Refreshed tokens are saved back to that file automatically.
3. `pip install -r requirements.txt`, then:
   ```bash
   python -m fxcrew ctrader-check                                  # connect and look, no trading
   python -m fxcrew download --source ctrader --years 0.5          # price history from the broker
   python -m fxcrew run --strategies NAME --watch-only             # forward test: no orders, simulated trades (journal/watch/)
   python -m fxcrew forward                                        # forward-test report
   python -m fxcrew run --strategies NAME                          # demo trading
   ```
   Logs: `journal/live.log`, `journal/decisions.csv`, `journal/trades.csv`. A restart keeps
   today's losses, so the daily stop cannot be reset by restarting.

## Status / roadmap
- [x] Risk manager, backtester, paper broker, engine, news blackouts, agents
- [ ] Backtest results on real data
- [x] cTrader Open API connector, tested against a simulated server
- [ ] First real connection (`ctrader-check`), then watch-only, then demo trading with $2,000
- [ ] 4+ weeks on demo, compared with the backtest, before any discussion of live money
