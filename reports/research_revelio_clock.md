# Revelio "Claude" clock trades on our data

Date: 15 Dec 2026 (Bangkok). Research only: USDJPY is not an allowed market in `config/risk.toml`.

**Result: do not trade it.** The main idea (the dollar rises before the 09:55 Tokyo fixing on
settlement days) lost money on our 2023-12 to 2026-12 data. The other two trades made almost
nothing after costs. Together they come to about +$100 over three years at our risk size.

## What was tested

These are the rules from `strategies/claude.py` in the Revelio-Trading/ai-trading-contest repo, as
published. Nothing was tuned. The script is `reports/research_revelio_clock.py`.

| Trade | Market | Direction | Time window | Which days | Stop |
|---|---|---|---|---|---|
| yen_buy | USDJPY | buy | 09:30 to 09:55 Tokyo (07:30 to 07:55 ICT) | Tokyo date 5/10/15/20/25/30, or the Friday before one on a weekend | 0.5% |
| yen_short | USDJPY | sell | 09:55 to 10:30 Tokyo (07:55 to 08:30 ICT) | same days | 0.5% |
| euro_short | EURUSD | sell | 09:00 to 13:00 London | every weekday | 1% |

- **Safety switch:** a trade is skipped while the sum of its last 140 paper results is not above 0 (500 for the euro trade).
  - Paper results are open to open, after costs.
  - The paper record is built from the start of the data.
- **Execution and costs differ from Revelio's contest; we use ours:**
  - prices: 1-minute BID data;
  - spread and commission: from `config/instruments.toml` (USDJPY spread 0.3 pip, $7 per lot round trip);
  - stop: checked every minute.
- **Size:** 1% of $2,000 is risked over the stop distance. 1R is the full 0.5% or 1% stop.
- **Data:** Dukascopy, 15 Dec 2023 to 14 Dec 2026. Revelio built the rules on 2012 to 2020, so all of our data is new to these rules.

## Results without the safety switch

| Trade | Split | Trades | Win % | Avg R | PF | Total R |
|---|---|---|---|---|---|---|
| yen_buy | first 70% | 146 | 50.0 | -0.009 | 0.87 | -1.39 |
| yen_buy | last 30% | 63 | 41.3 | -0.040 | 0.49 | -2.50 |
| yen_short | first 70% | 147 | 55.8 | +0.048 | 1.84 | +7.09 |
| yen_short | last 30% | 64 | 48.4 | +0.000 | 1.00 | +0.02 |
| euro_short | first 70% | 543 | 52.3 | +0.002 | 1.03 | +1.02 |
| euro_short | last 30% | 233 | 52.4 | +0.002 | 1.04 | +0.53 |
| both yen | first 70% | 294 | 52.7 | +0.019 | 1.29 | +5.70 |
| both yen | last 30% | 126 | 45.2 | -0.020 | 0.71 | -2.48 |

## Results with the safety switch

| Trade | Split | Trades | Win % | Avg R | PF | Total R |
|---|---|---|---|---|---|---|
| yen_buy | all | 140 | 49.3 | -0.014 | 0.82 | -1.92 |
| yen_short | all | 211 | 53.6 | +0.034 | 1.59 | +7.11 |
| euro_short | all | 762 | 52.2 | +0.001 | 1.03 | +1.11 |
| both yen | first 70% | 245 | 51.4 | +0.019 | 1.27 | +4.61 |
| both yen | last 30% | 106 | 52.8 | +0.006 | 1.09 | +0.58 |

- **How the switch acted:**
  - It turned yen_buy off once it had 140 paper results. Their sum was negative, so it stayed off for the last 69 days.
  - It never turned yen_short off.
  - It turned euro_short off on 14 days.
- **The combined yen result with the switch narrowly fails our pass bar.** We need avg R above 0 in both splits and PF above 1.15 over all trades.
  - Avg R was above 0 in both splits.
  - PF over all 351 trades was 1.23, which clears 1.15.
  - But PF fell to 1.09 in the last 30%.
  - Nearly all of the profit comes from yen_short in 2024 and 2025.

## Average R by year (no switch)

| Year | yen_buy | yen_short | euro_short |
|---|---|---|---|
| 2024 | +0.001 | +0.053 | -0.002 |
| 2025 | -0.025 | +0.044 | +0.007 |
| 2026 | -0.035 | +0.001 | +0.003 |

## Dollars at our size (1% of $2,000 per trade, no switch)

| Trade | Net over 3 years |
|---|---|
| yen_buy | -$78 |
| yen_short | +$142 |
| euro_short | +$31 |
| Both yen trades, with the switch | +$104 |

- Per trade, the edge is tiny: yen_short's paper result was +1.7 basis points after costs.
- The moves inside a 25 to 35 minute window are far smaller than the 0.5% stop. Only 1 of 1,196 trades hit its stop.
- So at 1% risk each trade earns or loses cents. To matter, it would need much larger, leveraged positions. Revelio's file uses about 1.7 lots per $10,000, and our risk rules do not allow that size.

## Caveats

- No Japanese bank holidays were removed; Revelio's code does not remove them either.
- No news blackout was applied, because we have no historical news calendar.
- Our costs are higher than the contest's: 0.3 pip spread against 0.1 pip, and $7 per lot against $3.50.
- One data source and three years of data, with about 210 trades for each yen trade.
- Strategies "inspired by" a public trader or project are our interpretation, not their official method. Here we copied the published code's rules as closely as our data allows.
