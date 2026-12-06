"""fx-crew command line.

  python -m fxcrew download [--years 2] [--symbols ...]
  python -m fxcrew backtest [--strategies ...] [--symbols ...]
  python -m fxcrew kill "reason"     # stop everything
  python -m fxcrew unkill            # owner only
  python -m fxcrew status
  python -m fxcrew news [--hours 48]  # refresh calendar, list upcoming events
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone

from .config import ROOT, load_instruments, load_risk


def cmd_download(a):
    from .data import download
    inst = load_instruments()
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=int(365 * a.years))
    for s in a.symbols:
        print(f"{s}: {start} -> {end}", flush=True)
        df = download(inst[s], start, end, delay=a.delay, log=lambda m: print(m, flush=True))
        print(f"{s}: {len(df):,} one-minute bars", flush=True)


def cmd_backtest(a):
    import pandas as pd
    from . import backtest as bt
    from .data import load_m1
    from .strategies.registry import by_name

    data = {}
    for s in a.symbols:
        try:
            data[s] = load_m1(s)
        except FileNotFoundError as e:
            print(e)
    if not data:
        sys.exit("no data")
    strategies = by_name()
    chosen = a.strategies or list(strategies)
    rows, lines = [], []
    first = min(df.index[0] for df in data.values()).date()
    last = max(df.index[-1] for df in data.values()).date()
    for name in chosen:
        res = bt.run([strategies[name]], data)
        m = bt.metrics(res)
        ins, oos = bt.split_metrics(res)
        rows.append({"strategy": name, **m, "avg_R_first70%": ins.get("avg_R"), "avg_R_last30%": oos.get("avg_R"),
                     "days_stopped": res.lock_days})
        by_sym = {}
        for sym in data:
            ts = [t for t in res.trades if t.symbol == sym]
            if ts:
                mm = bt.metrics(res, ts)
                by_sym[sym] = {k: mm[k] for k in ("trades", "win_rate_%", "avg_R", "profit_factor", "net_usd")}
        lines.append((name, strategies[name].description, by_sym, res.rejected))
        pd.DataFrame([t.__dict__ | {"r": t.r} for t in res.trades]).to_csv(ROOT / "reports" / f"trades_{name}.csv", index=False)
        print(f"done {name}: {m.get('trades', 0)} trades, net ${m.get('net_usd', 0)}", flush=True)

    table = pd.DataFrame(rows).set_index("strategy")
    out = [f"# Backtest report\n", f"Data: {first} to {last}, markets: {', '.join(data)}. "
           f"Each strategy runs on its own simulated ${load_risk().starting_balance:,.0f} account with the live risk rules "
           f"(1% risk, 5 losses or 3% daily stop, max 2 positions). No news blackout (no historical calendar).\n",
           "## Summary\n", table.to_markdown(), "\n"]
    for name, desc, by_sym, rej in lines:
        out.append(f"\n## {name}\n{desc}\n")
        if by_sym:
            out.append(pd.DataFrame(by_sym).T.to_markdown())
        if rej:
            out.append("\n\nRejected by risk manager: " + ", ".join(f"{k}: {v}" for k, v in rej.items()))
    path = ROOT / "reports" / f"backtest_{datetime.now(timezone.utc).replace(tzinfo=None):%Y%m%d_%H%M}.md"
    path.write_text("\n".join(out) + "\n")
    print(table.to_string())
    print(f"\nreport: {path}")


def cmd_kill(a):
    p = load_risk().kill_switch_path
    p.parent.mkdir(exist_ok=True)
    p.write_text(f"{datetime.now(timezone.utc).replace(tzinfo=None).isoformat()} {a.reason}\n")
    print("KILL SWITCH ON - no new trades. The engine will close open positions on its next tick.")


def cmd_unkill(a):
    p = load_risk().kill_switch_path
    if p.exists():
        p.unlink()
    print("Kill switch off.")


def cmd_news(a):
    from . import news
    try:
        news.refresh()
    except Exception as e:  # keep the last good copy
        print(f"could not refresh calendar ({e}); using cached copy")
    b = news.Blackouts()
    up = b.upcoming(datetime.now(timezone.utc).replace(tzinfo=None), hours=a.hours)
    print("\n".join(up) or "no high-impact events in that window")


def cmd_status(a):
    cfg = load_risk()
    print(json.dumps({"mode": cfg.mode, "live_enabled": cfg.live_enabled,
                      "kill_switch": cfg.kill_switch_path.exists(),
                      "risk_per_trade_%": cfg.risk_per_trade_pct,
                      "daily_stop": f"{cfg.max_losses_per_day} losses or {cfg.max_daily_loss_pct}%",
                      "markets": cfg.allowed_symbols}, indent=2))


def main(argv=None):
    syms = list(load_risk().allowed_symbols)
    p = argparse.ArgumentParser(prog="fxcrew")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("download"); d.add_argument("--years", type=float, default=2)
    d.add_argument("--symbols", nargs="+", default=syms); d.add_argument("--delay", type=float, default=1.5)
    d.set_defaults(f=cmd_download)
    b = sub.add_parser("backtest"); b.add_argument("--strategies", nargs="*")
    b.add_argument("--symbols", nargs="+", default=syms); b.set_defaults(f=cmd_backtest)
    k = sub.add_parser("kill"); k.add_argument("reason", nargs="?", default="manual"); k.set_defaults(f=cmd_kill)
    sub.add_parser("unkill").set_defaults(f=cmd_unkill)
    sub.add_parser("status").set_defaults(f=cmd_status)
    n = sub.add_parser("news"); n.add_argument("--hours", type=int, default=48); n.set_defaults(f=cmd_news)
    a = p.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
