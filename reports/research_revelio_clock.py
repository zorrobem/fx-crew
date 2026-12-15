"""Test of Revelio's "Claude" clock trades (ai-trading-contest, strategies/claude.py), rules as published.

Research only: no orders, no RiskManager (USDJPY is not an allowed market). Run from the repo root:
    python3 reports/research_revelio_clock.py

Rules copied from the published file (nothing tuned):
  yen_buy    USDJPY long  09:30 -> 09:55 Tokyo (00:30 -> 00:55 UTC), settlement days only
  yen_short  USDJPY short 09:55 -> 10:30 Tokyo (00:55 -> 01:30 UTC), settlement days only
  euro_short EURUSD short 09:00 -> 13:00 London (follows UK summer time), every weekday
  Settlement day = Tokyo date 5/10/15/20/25/30, or the Friday before one falling on Sat/Sun.
  Stop 0.5% (yen trades) / 1% (euro) from the last close before entry. No target.
  Skip the day if any 5-minute slot of the hour before entry has no data.
  Safety switch: take a trade only while the sum of its last 140 (yen) / 500 (euro) paper results
  after costs is > 0 (paper = open-to-open move, stop ignored), built from the start of the data.

Our execution model instead of the contest's: 1-minute BID data, longs pay the spread on entry,
shorts on exit, commission from config/instruments.toml, stop checked minute by minute (gaps fill
at the open). Results in R where 1R = the 0.5% / 1% stop distance, plus dollars at 1% risk of $2,000.
"""
from __future__ import annotations

import math
import sys
import tomllib
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
INST = tomllib.loads((ROOT / "config" / "instruments.toml").read_text())
BALANCE, RISK_PCT = 2000.0, 1.0
SETTLEMENT_DATES = (5, 10, 15, 20, 25, 30)

TRADES = [  # tag, pair, side, clock, entry (h, m), exit (h, m), stop %, switch window, settlement only
    ("yen_buy", "USDJPY", +1, "Asia/Tokyo", (9, 30), (9, 55), 0.5, 140, True),
    ("yen_short", "USDJPY", -1, "Asia/Tokyo", (9, 55), (10, 30), 0.5, 140, True),
    ("euro_short", "EURUSD", -1, "Europe/London", (9, 0), (13, 0), 1.0, 500, False),
]


def settlement_day(d: pd.Timestamp) -> bool:
    if d.day in SETTLEMENT_DATES:
        return True
    return d.weekday() == 4 and any((d + pd.Timedelta(days=k)).day in SETTLEMENT_DATES for k in (1, 2))


def simulate(tag, pair, side, clock, entry_hm, exit_hm, stop_pct, window, settle_only):
    m1 = pd.read_pickle(ROOT / "data" / "m1" / f"{pair}.pkl")
    idx = m1.index
    o, h, l, c = (m1[k].to_numpy() for k in ("open", "high", "low", "close"))
    spec = INST[pair]
    spread, comm = spec["spread"], spec["commission_per_lot_rt"] / spec["contract_size"]  # $ per unit
    rows = []
    days = pd.date_range(idx[0].normalize(), idx[-1].normalize(), freq="D")
    for d in days:
        if d.weekday() > 4 or (settle_only and not settlement_day(d)):
            continue
        t_in = (d + pd.Timedelta(hours=entry_hm[0], minutes=entry_hm[1])).tz_localize(clock).tz_convert("UTC").tz_localize(None)
        t_out = (d + pd.Timedelta(hours=exit_hm[0], minutes=exit_hm[1])).tz_localize(clock).tz_convert("UTC").tz_localize(None)
        i = idx.searchsorted(t_in)
        j = idx.searchsorted(t_out)
        if i >= len(idx) or idx[i] != t_in or j >= len(idx) or i == 0:
            continue
        before = idx[idx.searchsorted(t_in - pd.Timedelta(hours=1)):i]
        slots = set(((t_in - before) // pd.Timedelta(minutes=5)).tolist()) if len(before) else set()
        if len(slots) < 12:  # a 5-minute slot of the hour before is empty
            continue
        last = c[i - 1]
        # Paper result for the safety switch (their definition, our costs): open-to-open, stop ignored.
        usd_per_unit = 1.0 / o[i] if spec["quote"] == "JPY" else 1.0  # $ value of 1 quote-ccy unit
        notional_usd = 1.0 if pair == "USDJPY" else o[i]
        cost_bp = (spread * usd_per_unit + comm) / notional_usd * 1e4
        paper_bp = side * 1e4 * math.log(o[j] / o[i]) - cost_bp
        # Real execution on 1-minute bars.
        entry = o[i] + (spread if side > 0 else 0.0)
        stop = last * (1 - side * stop_pct / 100)
        exit_px, why = None, "time"
        for k in range(i, j):
            if side > 0:
                if k > i and o[k] <= stop:
                    exit_px, why = o[k], "stop (gap)"; break
                if l[k] <= stop:
                    exit_px, why = stop, "stop"; break
            else:
                if k > i and o[k] + spread >= stop:
                    exit_px, why = o[k] + spread, "stop (gap)"; break
                if h[k] + spread >= stop:
                    exit_px, why = stop, "stop"; break
        if exit_px is None:
            exit_px = o[j] + (spread if side < 0 else 0.0)
        # Size: 1% of $2,000 at risk over the stop distance (in units of the base currency).
        risk_usd = BALANCE * RISK_PCT / 100
        dist_usd = abs(entry - stop) * (1.0 / entry if spec["quote"] == "JPY" else 1.0)
        units = risk_usd / dist_usd
        pnl = side * (exit_px - entry) * units * (1.0 / exit_px if spec["quote"] == "JPY" else 1.0) - comm * units
        rows.append(dict(tag=tag, entry_time=idx[i], exit=why, r=pnl / risk_usd, pnl_usd=pnl, paper_bp=paper_bp))
    df = pd.DataFrame(rows)
    # Safety switch from the paper record (all past signals, taken or not).
    past = df.paper_bp.shift(1).fillna(0).rolling(window, min_periods=1).sum()
    enough = np.arange(len(df)) >= window
    df["switch_on"] = ~enough | (past.to_numpy() > 0)
    return df


def stats(r: pd.Series) -> dict:
    if len(r) == 0:
        return dict(trades=0)
    wins, losses = r[r > 0].sum(), -r[r < 0].sum()
    eq = r.cumsum()
    return dict(trades=len(r), win_pct=round(100 * (r > 0).mean(), 1), avg_r=round(r.mean(), 3),
                pf=round(wins / losses, 2) if losses else float("inf"), total_r=round(r.sum(), 2),
                max_dd_r=round((eq.cummax() - eq).max(), 2))


def report(df: pd.DataFrame, label: str) -> list[str]:
    out = [f"\n### {label}\n", "| trade | split | trades | win % | avg R | PF | total R | max DD (R) |",
           "|---|---|---|---|---|---|---|---|"]
    for tag, g in list(df.groupby("tag", sort=False)) + [("both yen", df[df.tag.str.startswith("yen")])]:
        g = g.sort_values("entry_time")
        cut = int(len(g) * 0.7)
        for name, part in (("all", g), ("first 70%", g.iloc[:cut]), ("last 30%", g.iloc[cut:])):
            s = stats(part.r)
            if s["trades"]:
                out.append(f"| {tag} | {name} | {s['trades']} | {s['win_pct']} | {s['avg_r']:+.3f} | {s['pf']} | "
                           f"{s['total_r']:+.2f} | {s['max_dd_r']} |")
    return out


def main():
    all_df = pd.concat([simulate(*t) for t in TRADES], ignore_index=True)
    lines = ["# Revelio clock trades on our data (rules as published, no tuning)", ""]
    lines += report(all_df, "Without the safety switch")
    lines += report(all_df[all_df.switch_on], "With the safety switch (140 / 500 paper signals)")
    lines.append("\n### Exits\n")
    lines.append(all_df.groupby(["tag", "exit"]).size().to_string())
    lines.append("\n### Per year, avg R (no switch)\n")
    all_df["year"] = all_df.entry_time.dt.year
    lines.append(all_df.pivot_table(index="year", columns="tag", values="r", aggfunc=["mean", "count"]).round(3).to_string())
    lines.append("\n### Paper record (open-to-open bp after our costs, stop ignored)\n")
    lines.append(all_df.groupby("tag").paper_bp.agg(["count", "mean", "sum"]).round(2).to_string())
    lines.append("\n### Switch off days\n")
    lines.append(all_df.groupby("tag").switch_on.apply(lambda s: int((~s).sum())).to_string())
    text = "\n".join(lines)
    print(text)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text + "\n")


if __name__ == "__main__":
    main()
