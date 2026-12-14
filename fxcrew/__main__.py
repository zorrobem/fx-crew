"""fx-crew command line.

  python -m fxcrew download [--years 2] [--symbols ...] [--source dukascopy|ctrader]
  python -m fxcrew ctrader-check     # connect to the cTrader demo account, no trading
  python -m fxcrew run --strategies NAME [...] [--watch-only]   # demo trading loop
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
    if a.source == "ctrader":
        return _download_ctrader(a.symbols, start, end)
    for s in a.symbols:
        print(f"{s}: {start} -> {end}", flush=True)
        df = download(inst[s], start, end, delay=a.delay, log=lambda m: print(m, flush=True))
        print(f"{s}: {len(df):,} one-minute bars", flush=True)


def _download_ctrader(symbols, start, end):
    from .broker.ctrader import CTraderBroker
    from .data import M1_DIR
    b = CTraderBroker(watch_only=True, subscribe=False, symbols=tuple(symbols))
    try:
        M1_DIR.mkdir(parents=True, exist_ok=True)
        t0, t1 = datetime.combine(start, datetime.min.time()), datetime.combine(end + timedelta(days=1), datetime.min.time())
        for s in symbols:
            if s not in b.specs:
                print(f"{s}: not available at broker, skipped", flush=True)
                continue
            print(f"{s}: {start} -> {end} from cTrader", flush=True)
            df = b.history(s, t0, t1)
            if len(df):
                df.to_pickle(M1_DIR / f"{s}.pkl")
            print(f"{s}: {len(df):,} one-minute bars", flush=True)
    finally:
        b.close()


def cmd_ctrader_check(a):
    from .live import check, setup_logging
    setup_logging()
    check()


def cmd_run(a):
    from .live import run, setup_logging
    setup_logging()
    run(a.strategies, a.watch_only, a.minutes)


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
        res = bt.run([strategies[name]], data, safety_window=a.safety_switch)
        m = bt.metrics(res)
        ins, oos = bt.split_metrics(res)
        rows.append({"strategy": name, **m, "avg_R_first70%": ins.get("avg_R"), "avg_R_last30%": oos.get("avg_R"),
                     "days_stopped": res.lock_days, **bt.paper_metrics(res)})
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
           f"(1% risk, 5 losses or 3% daily stop, max 2 positions). No news blackout (no historical calendar). "
           f"Safety switch: {f'on (last {a.safety_switch} paper results)' if a.safety_switch else 'off'}. "
           f"paper_* columns = every signal in R after costs, whether the account could take it or not.\n",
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
    d.add_argument("--source", choices=["dukascopy", "ctrader"], default="dukascopy")
    d.set_defaults(f=cmd_download)
    b = sub.add_parser("backtest"); b.add_argument("--strategies", nargs="*")
    b.add_argument("--symbols", nargs="+", default=syms)
    b.add_argument("--safety-switch", type=int, nargs="?", const=100, default=None,
                   help="skip a setup while its last N paper results sum <= 0 (default N=100)")
    b.set_defaults(f=cmd_backtest)
    k = sub.add_parser("kill"); k.add_argument("reason", nargs="?", default="manual"); k.set_defaults(f=cmd_kill)
    sub.add_parser("unkill").set_defaults(f=cmd_unkill)
    sub.add_parser("status").set_defaults(f=cmd_status)
    sub.add_parser("ctrader-check").set_defaults(f=cmd_ctrader_check)
    r = sub.add_parser("run"); r.add_argument("--strategies", nargs="+", required=True)
    r.add_argument("--watch-only", action="store_true"); r.add_argument("--minutes", type=int)
    r.set_defaults(f=cmd_run)
    fw = sub.add_parser("forward", help="forward-test report from the watch-only journal")
    fw.set_defaults(f=lambda a: __import__("fxcrew.forward", fromlist=["main"]).main())
    n = sub.add_parser("news"); n.add_argument("--hours", type=int, default=48); n.set_defaults(f=cmd_news)
    a = p.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()
