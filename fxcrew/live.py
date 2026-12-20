"""Run the engine against the cTrader demo account, one tick per minute.

  python -m fxcrew ctrader-check                       # connect, show account + symbols, no trading
  python -m fxcrew run --strategies NAME [...] --watch-only   # forward test: no orders, simulated trades
  python -m fxcrew forward                                     # forward-test report from journal/watch/
  python -m fxcrew run --strategies NAME [...]                # demo trading

Strategies must be named explicitly: only ones that passed the backtest bar
should run. Everything is logged to journal/live.log.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from .config import ROOT, load_risk

log = logging.getLogger("fxcrew.live")
SIZING_STATE = ROOT / "state" / "ctrader_sizing.json"
WATCH_JOURNAL = ROOT / "journal" / "watch"


def watch_pnl() -> float:
    """Total result of the watch-only forward test so far (its simulated account starts at the sizing balance)."""
    import csv
    path = WATCH_JOURNAL / "trades.csv"
    if not path.exists():
        return 0.0
    with path.open() as f:
        return sum(float(r["pnl_usd"]) for r in csv.DictReader(f) if r.get("pnl_usd"))


def setup_logging() -> None:
    (ROOT / "journal").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(ROOT / "journal" / "live.log"), logging.StreamHandler()])


def check() -> None:
    from .broker.ctrader import CTraderBroker
    cfg = load_risk()
    b = CTraderBroker(watch_only=True, sizing_balance=cfg.starting_balance, sizing_state=SIZING_STATE)
    try:
        time.sleep(3)  # let spot prices arrive
        print(f"Connected: demo account {b.account_login} (id {b.acct}), balance {b.balance:,.2f} "
              f"{b.cfg.account_currency}")
        print(f"Trades are sized as a {b.sizing_balance:,.2f} account: sizing equity {b.equity():,.2f} "
              f"(1% = {b.equity() * b.cfg.risk_per_trade_pct / 100:,.2f})")
        print("\nSymbols:")
        for name in b.symbols:
            s = b.specs.get(name)
            if not s:
                print(f"  {name:7} NOT FOUND at broker")
                continue
            lots = lambda v: v / s.lot_size if s.lot_size else 0
            state = "OK" if s.tradable else f"NOT TRADABLE: {s.problem}"
            print(f"  {name:7} bid {b.bid.get(name)} ask {b.ask.get(name)}  contract {s.lot_size / 100:g}  "
                  f"min {lots(s.min_volume):g} lot, step {lots(s.step_volume):g}  {state}")
        bars = {n: b.m1_bars(n, 1) for n in b.specs}
        print("\nLast 1-minute bar: " + ", ".join(f"{n} {df.index[-1]:%Y-%m-%d %H:%M}" if len(df) else f"{n} none"
                                                  for n, df in bars.items()))
        pos = b.positions()
        print(f"\nOpen positions: {len(pos)}")
        for p in pos:
            print(f"  {p.id} {p.symbol} {'BUY' if p.side > 0 else 'SELL'} {p.lots} lots @ {p.entry} "
                  f"sl {p.stop} tp {p.target} ({p.strategy})")
        print("\nNo orders were sent.")
    finally:
        b.close()


def restore_today(engine) -> int:
    """After a restart, replay today's closed trades from the journal so the daily
    loss limits (5 losses / 3%) cannot be reset by restarting the program."""
    import csv
    path = engine.journal.trades
    now = engine.broker.now()
    day = engine.rm.trading_day(now)
    rows = []
    if path.exists():
        with path.open() as f:
            for r in csv.DictReader(f):
                try:
                    t = datetime.fromisoformat(r["closed"])
                except (KeyError, ValueError):
                    continue
                if engine.rm.trading_day(t) == day:
                    rows.append((t, float(r["pnl_usd"])))
    equity = engine.broker.equity()
    engine.rm.roll_day(now, equity - sum(p for _, p in rows))
    for t, pnl in sorted(rows):
        engine.rm.record_closed_trade(pnl, t, equity)
    if rows:
        log.info("restored %d trades closed earlier today (%s)", len(rows),
                 engine.rm.day.locked_reason or "not locked")
    return len(rows)


def build_safety(engine) -> None:
    """Rebuild the safety switch's paper record: every past signal of each running strategy, on the price
    history on disk (data/m1, if downloaded on this machine) plus the broker's recent bars."""
    import pandas as pd

    from . import backtest as bt
    from .data import load_m1
    from .safety import SafetySwitch

    sw = engine.safety or SafetySwitch()
    sw.clear()
    for strat in engine.strategies:
        for sym in strat.symbols:
            parts = []
            try:
                parts.append(load_m1(sym))
            except FileNotFoundError:
                pass
            recent = engine.broker.m1_bars(sym, engine.lookback)
            if len(recent):
                parts.append(recent)
            if not parts:
                continue
            m1 = pd.concat(parts)
            m1 = m1[~m1.index.duplicated(keep="last")].sort_index()
            res = bt.run([strat], {sym: m1}, cfg=engine.cfg)
            for t, r in res.paper:
                sw.record(strat.name, sym, t, r)
            last = sw.recent(strat.name, sym, engine.broker.now())
            log.info("safety switch %s %s: %d paper results, last %d sum %+.1fR -> %s", strat.name, sym,
                     len(res.paper), len(last), sum(last),
                     "on" if sw.allows(strat.name, sym, engine.broker.now()) else "PAUSED")
    engine.safety = sw


def run(strategy_names: list[str], watch_only: bool, minutes: int | None = None) -> None:
    from . import news
    from .broker.ctrader import CTraderBroker
    from .engine import Engine
    from .strategies.registry import by_name

    cfg = load_risk()
    reg = by_name()
    unknown = [n for n in strategy_names if n not in reg]
    if unknown:
        raise SystemExit(f"unknown strategies: {', '.join(unknown)} (choose from {', '.join(reg)})")
    strategies = [reg[n] for n in strategy_names]
    broker = CTraderBroker(watch_only=watch_only, sizing_balance=cfg.starting_balance, sizing_state=SIZING_STATE)
    journal = None
    if watch_only:
        # forward test: no orders; approved signals become simulated trades on live prices (journal/watch/)
        from .broker.shadow import ShadowBroker
        from .engine import Journal
        journal = Journal(WATCH_JOURNAL)
        broker = ShadowBroker(broker, cfg.starting_balance + watch_pnl(), ROOT / "state" / "shadow_positions.json")
    blackouts = news.Blackouts()
    engine = Engine(broker, strategies, cfg=cfg, news=blackouts, journal=journal)
    restore_today(engine)
    log.info("running %s on demo account %s (%s)", ", ".join(strategy_names), broker.account_login,
             "WATCH ONLY - no orders" if watch_only else "demo trading")
    last_news = None
    failures = 0
    tick_times: list[float] = []
    ticks = 0
    while minutes is None or ticks < minutes:
        # wake 5 seconds after each minute so the bar that just closed is available
        now = broker.now()
        nxt = now.replace(second=5, microsecond=0) + timedelta(minutes=1)
        time.sleep(max(0.0, (nxt - broker.now()).total_seconds()))
        ticks += 1
        try:
            day = broker.now().date()
            if last_news != day:
                try:
                    news.refresh()
                except Exception as e:
                    log.warning("calendar refresh failed (%s); using cached copy", e)
                engine.rm.news_blackouts = news.Blackouts()
                try:
                    build_safety(engine)
                except Exception:
                    log.exception("safety switch rebuild failed; keeping the previous record")
                last_news = day
            t0 = time.monotonic()
            broker.sync()
            engine.tick()
            took = time.monotonic() - t0
            tick_times.append(took)
            if took > 45:
                log.warning("tick took %.0fs - the server is too slow for 1-minute checks", took)
            if ticks == 1:
                log.info("first check done in %.1fs - next status line in about an hour", took)
            if len(tick_times) >= 60:
                pos = broker.positions()
                feed = getattr(broker, "feed_status", None)
                log.info("alive: last hour %d checks, avg %.1fs, max %.1fs; sizing equity %.2f; open positions %d%s%s",
                         len(tick_times), sum(tick_times) / len(tick_times), max(tick_times), broker.equity(),
                         len(pos), f"; {feed()}" if feed else "", f"; stopped for the day: {engine.rm.day.locked_reason}"
                         if engine.rm.day.locked_reason else "")
                tick_times.clear()
            failures = 0
        except Exception:
            failures += 1
            log.exception("tick failed (%d in a row) - stops/targets stay active at the broker", failures)
            time.sleep(min(300, 10 * failures))
