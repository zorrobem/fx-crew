# Research: why our strategies lose, crowd-psychology methods, and Larry Williams (14 Dec 2026)

Data: Dukascopy 1-minute, 14 Dec 2023 to 13 Dec 2026, XAUUSD EURUSD GBPUSD GBPJPY XTIUSD.
Costs included (spread, commission). $2,000 simulated account, 1% risk, live risk rules. No news blackout
in backtests (no historical calendar).

## Protocol (to avoid fooling ourselves)
1. All study and tweaking used data **before 15 Jan 2026 only**: "train" = to 30 Jun 2025,
   "check" = 1 Jul 2025 to 14 Jan 2026.
2. The 8 new strategies' rules were written with the crowd's standard numbers and **committed before
   any test** (commit a82beb3).
3. The last 30% (about Jan to Dec 2026) was run **once**, at the end, with the committed rules. Nothing was
   changed after seeing it.
4. Pass bar (unchanged): at least 100 trades, average R above 0 in both the first 70% and the last 30%,
   profit factor above 1.15.

## 1. Why the old strategies lose (first 70% only)
Most of them were slightly **positive before costs** but lost after costs. Their 15-minute stops were so
tight that spread + commission cost 0.06-0.11R on every trade, more than the edge.

| strategy | trades | win % | avg R after costs | avg R before costs | costs per trade (R) |
|---|---|---|---|---|---|
| supply_demand_breakout | 239 | 42.7 | +0.037 | +0.109 | 0.058 |
| trend_pullback_15m | 1433 | 38.3 | -0.013 | +0.064 | 0.065 |
| session_liquidity_15min | 649 | 33.9 | -0.113 | +0.014 | 0.110 |
| malaysian_snr | 738 | 33.1 | -0.117 | +0.007 | 0.111 |
| asian_breakout_15m | 636 | 38.5 | -0.097 | -0.023 | 0.066 |
| consolidation_atr_5m | 100 | 15.0 | -0.400 | -0.236 | 0.155 |

About 20% of losing trades had been +1R in profit first, but moving the stop to breakeven at +1R did
**not** help any strategy overall (it cut as many winners as it saved losers; table in section 3).

So the fix tried here: decide on **1-hour or daily candles** (wider stops, so costs are a smaller part of
each trade) and use levels that many traders watch.

## 2. The 8 new strategies (rules in fxcrew/strategies/crowd.py)
Crowd psychology: 50 EMA pullback, EMA 20/50 crossover, round-number break (Osler 2003), yesterday's
high/low trap, Elliott wave 2 -> 3 entry with Fibonacci. Larry Williams (our interpretation): volatility
breakout (his 1987 World Cup method, simplified), Williams %R (the indicator he created), Smash Day reversal.

## 3. Development results (before 15 Jan 2026), account trades
| strategy | train n | train avg R | train PF | check n | check avg R | check PF |
|---|---|---|---|---|---|---|
| ma_pullback_1h | 552 | +0.040 | 1.08 | 202 | -0.052 | 0.86 |
| ma_cross_1h | 181 | +0.045 | 1.11 | 62 | -0.203 | 0.57 |
| round_number_1h | 1122 | -0.082 | 0.87 | 333 | -0.126 | 0.77 |
| pdhl_trap_1h | 1011 | -0.065 | 0.85 | 330 | -0.118 | 0.78 |
| elliott_wave3_1h | 51 | +0.052 | 1.13 | 16 | +0.162 | 1.81 |
| lw_breakout | 877 | +0.047 | 1.09 | 308 | -0.077 | 0.83 |
| lw_willr_1h | 873 | -0.061 | 0.88 | 337 | -0.160 | 0.71 |
| lw_smash_day | 171 | +0.001 | 0.99 | 63 | +0.070 | 1.39 |

Tweaks tried on development data only (all results kept in the log, none hidden):
- Breakeven stop at +1R, on all 8 plus trend_pullback_15m, supply_demand_breakout and gold_clock_asia:
  no real improvement anywhere. **Rejected.**
- Larry Williams breakout only in the 50-day trend direction: train +0.057R, check -0.118R. **Rejected.**
- Elliott wave robustness (30min/1h/2h candles x wave 1 of 0.75/1.0/1.5 daily ATR): only the original
  1h / 1.0 setting was positive in train; most neighbours lose. **Its result looks like luck.**

## 4. Final one-time test on the full 3 years (committed rules, last 30% unseen until now)
Report: reports/backtest_20261214_0847.md

| strategy | trades | win % | avg R | PF | net $ | max DD % | avg R first 70% | avg R last 30% | pass? |
|---|---|---|---|---|---|---|---|---|---|
| **lw_breakout** | 1673 | 44.8 | +0.066 | 1.16 | +2,481 | 28.4 | +0.015 | +0.191 | **yes** |
| elliott_wave3_1h | 109 | 43.1 | +0.114 | 1.28 | +226 | 5.9 | +0.056 | +0.230 | on paper (see caveat) |
| lw_smash_day | 325 | 50.8 | +0.018 | 1.08 | +100 | 8.4 | +0.020 | +0.014 | no (PF) |
| ma_pullback_1h | 1074 | 41.2 | -0.001 | 0.99 | -99 | 42.9 | +0.011 | -0.032 | no |
| ma_cross_1h | 339 | 43.7 | -0.019 | 0.96 | -117 | 21.4 | -0.014 | -0.034 | no |
| lw_willr_1h | 1699 | 37.4 | -0.073 | 0.86 | -1,388 | 76.3 | -0.079 | -0.056 | no |
| round_number_1h | 2041 | 35.0 | -0.076 | 0.87 | -1,543 | 80.7 | -0.093 | -0.032 | no |
| pdhl_trap_1h | 1853 | 35.1 | -0.097 | 0.83 | -1,650 | 82.5 | -0.079 | -0.144 | no |

Larry Williams breakout by market: XTIUSD +0.146R (349 trades), XAUUSD +0.149R (188), GBPUSD +0.121R (357),
GBPJPY +0.006R (408), EURUSD -0.040R (371). By quarter: 9 of 13 quarters positive.

## Honest caveats
- **lw_breakout** passes the bar, but its first 70% was only just positive (+0.015R) and the Jul 2025 -
  Jan 2026 check period lost (-0.077R). Most of the profit came in 2026. It could be a real edge that
  likes the 2026 market, or luck: 8 strategies were tested, so one passing by chance is possible.
  Breakouts often fire on news; with the live news blackout some trades would be skipped, which this
  backtest cannot show. Max drawdown 28% is large for a $2,000 account.
- **elliott_wave3_1h** passes on paper, but it trades less than once a week and small changes to its
  settings turn it negative. Not trustworthy yet.
- Crowd methods built on popular indicators (moving averages, %R, round numbers, yesterday's high/low)
  did **not** have an edge after costs. If millions watch the same signal, the easy profit is usually gone.
- Nothing here is ready for real money. A sensible next step is a **watch-only (no orders) forward test**
  of lw_breakout on the server for 2-3 months. The owner decides.
