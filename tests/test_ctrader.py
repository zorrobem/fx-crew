"""cTrader broker against a local fake Open API server (no network, no real account)."""
import os
import time
from dataclasses import replace
from datetime import timedelta

import pytest

from fake_ctrader import FakeCTrader
from fxcrew.broker import ctrader_protocol as P
from fxcrew.broker.ctrader import CTraderBroker, CTraderError, Credentials, WatchOnly
from fxcrew.config import load_risk
from fxcrew.engine import Engine, Journal
from fxcrew.strategies.base import Signal, Strategy


def creds(token="good", path=None):
    return Credentials("cid", "secret", token, "refresh1", 5551234, path)


@pytest.fixture
def fake():
    f = FakeCTrader()
    yield f
    f.stop()


def broker(fake, **kw):
    b = CTraderBroker(creds(kw.pop("token", "good"), kw.pop("path", None)), url=fake.url, history_days=1, **kw)
    for _ in range(100):  # spot prices arrive asynchronously
        if len(b.bid) == len(b.specs):
            break
        time.sleep(0.02)
    return b


def wait_until(cond, timeout=3):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_protocol_helpers():
    t, o, h, l, c, v = P.decode_trendbar({"utcTimestampInMinutes": 29_000_000, "low": 110000,
                                          "deltaOpen": 5, "deltaHigh": 20, "deltaClose": 12, "volume": 7})
    assert (o, h, l, c) == (1.10005, 1.1002, 1.1, 1.10012)
    assert P.relative_distance(0.00213, 5) == 213
    assert P.relative_distance(3.456, 2) == 346000      # gold: rounded to whole cents
    assert P.relative_distance(0.0, 5) == 1             # never zero


def test_refuses_live_account():
    f = FakeCTrader(is_live=True)
    try:
        with pytest.raises(CTraderError, match="LIVE"):
            CTraderBroker(creds(), url=f.url)
    finally:
        f.stop()


def test_refuses_live_endpoint():
    with pytest.raises(CTraderError, match="demo endpoint only"):
        CTraderBroker(creds(), url="wss://live.ctraderapi.com:5036")


def test_refuses_non_usd_account():
    f = FakeCTrader(currency="EUR")
    try:
        with pytest.raises(CTraderError, match="currency"):
            CTraderBroker(creds(), url=f.url)
    finally:
        f.stop()


def test_connects_reads_specs_and_closed_bars_only():
    f = FakeCTrader(lot_sizes={"XTIUSD": 100_000})  # broker says 1,000 barrels per lot
    try:
        b = broker(f)
        assert b.balance == 2000.0 and b.acct == 99
        assert b.specs["EURUSD"].tradable and b.specs["XAUUSD"].tradable
        assert not b.specs["XTIUSD"].tradable           # contract size differs from instruments.toml
        df = b.m1_bars("EURUSD", 1)
        assert len(df) > 100
        assert (df.index + timedelta(minutes=1) <= b.now()).all()   # no unfinished bar
        assert df["close"].iloc[-1] == pytest.approx(1.10002)
        assert b.quote_to_usd("GBPJPY") == pytest.approx(1.27 / 190, rel=1e-6)
        with pytest.raises(CTraderError, match="contract size"):
            b.place("XTIUSD", 1, 0.01, 69.0, 72.0, "t", 10)
        b.close()
    finally:
        f.stop()


def test_place_buy_then_stop_hit(fake):
    b = broker(fake)
    pos = b.place("EURUSD", 1, 0.10, 1.09800, 1.10400, "trend_pullback_15m", 21.0)
    o = fake.orders[-1]
    assert o["volume"] == 1_000_000 and o["label"] == "fxcrew" and o["orderType"] == P.ORDER_TYPE_MARKET
    assert o["relativeStopLoss"] == 202 and o["relativeTakeProfit"] == 398   # measured from the ask 1.10002
    assert pos.strategy == "trend_pullback_15m" and pos.stop and pos.target
    assert pos.risk_usd == pytest.approx(0.00202 * 100000 * 0.1 + 0.7)
    fake.hit_stop(int(pos.id))
    assert wait_until(lambda: not b.positions())
    closed = b.poll_closed()
    assert len(closed) == 1 and closed[0].reason == "stop"
    # gross + closing commission + opening commission
    assert closed[0].pnl_usd == pytest.approx(round((pos.stop - pos.entry) * 10000, 2) - 3.5 - 3.5, abs=0.02)
    b.close()


def test_refuses_order_when_price_past_stop_or_risk_too_big(fake):
    b = broker(fake)
    with pytest.raises(CTraderError, match="beyond"):
        b.place("EURUSD", 1, 0.10, 1.10100, 1.10400, "t", 20)
    with pytest.raises(CTraderError, match="ceiling"):       # 0.5 lot with a 100-pip stop = $500
        b.place("EURUSD", 1, 0.50, 1.09000, 1.12000, "t", 20)
    assert fake.orders == []
    b.close()


def test_watch_only_never_sends(fake):
    b = broker(fake, watch_only=True)
    with pytest.raises(WatchOnly):
        b.place("EURUSD", 1, 0.10, 1.09800, 1.10400, "t", 21)
    assert not any(m["payloadType"] == P.NEW_ORDER_REQ for m in fake.received)
    b.close()


def test_position_without_stop_is_closed():
    f = FakeCTrader(no_stop=True)
    try:
        b = broker(f)
        with pytest.raises(CTraderError, match="no stop-loss"):
            b.place("EURUSD", 1, 0.10, 1.09800, 1.10400, "t", 21)
        assert wait_until(lambda: not b.positions())
        assert f.positions == {}
        b.close()
    finally:
        f.stop()


def test_close_all_leaves_manual_trades(fake):
    manual = fake.add_manual_position()
    b = broker(fake)
    assert [p.strategy for p in b.positions()] == ["manual"]     # counted for limits
    b.place("EURUSD", -1, 0.10, 1.10200, 1.09600, "t", 21)
    closed = b.close_all("kill switch")
    assert [c.reason for c in closed] == ["kill switch"]
    assert list(fake.positions) == [manual]
    b.close()


def test_expired_token_is_refreshed_and_saved(tmp_path):
    f = FakeCTrader(token="fresh")
    path = tmp_path / "ctrader.env"
    path.write_text("CTRADER_CLIENT_ID=cid\nCTRADER_CLIENT_SECRET=secret\nCTRADER_ACCESS_TOKEN=old\n"
                    "CTRADER_REFRESH_TOKEN=refresh1\nCTRADER_ACCOUNT_ID=5551234\n")
    path.chmod(0o600)
    try:
        b = CTraderBroker(Credentials.load(path), url=f.url, history_days=1)
        assert "CTRADER_ACCESS_TOKEN=fresh" in path.read_text()
        assert "CTRADER_REFRESH_TOKEN=refresh2" in path.read_text()
        assert oct(path.stat().st_mode & 0o777) == "0o600"
        b.close()
    finally:
        f.stop()


def test_credentials_file_must_be_private(tmp_path, monkeypatch):
    for k in ("CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET", "CTRADER_ACCESS_TOKEN", "CTRADER_REFRESH_TOKEN",
              "CTRADER_ACCOUNT_ID", "FXCREW_CTRADER_ENV"):
        monkeypatch.delenv(k, raising=False)
    path = tmp_path / "ctrader.env"
    path.write_text("CTRADER_CLIENT_ID=x\n")
    path.chmod(0o644)
    with pytest.raises(CTraderError, match="chmod 600"):
        Credentials.load(path)
    path.chmod(0o600)
    with pytest.raises(CTraderError, match="missing"):
        Credentials.load(path)


class OneSignal(Strategy):
    name = "one_signal"
    symbols = ("EURUSD",)

    def signals(self, symbol, m1):
        t = m1.index[-1] + timedelta(minutes=1)   # the bar that just closed
        return [Signal(t, symbol, 1, 1.10000, 1.09800, 1.10400, self.name)]


def test_engine_journals_watch_only_signal(fake, tmp_path):
    b = broker(fake, watch_only=True)
    if b.now().hour == 20 and b.now().minute >= 45:
        pytest.skip("end-of-day flat window")
    cfg = replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"))
    eng = Engine(b, [OneSignal()], cfg=cfg, journal=Journal(tmp_path / "journal"))
    eng.tick()
    text = (tmp_path / "journal" / "decisions.csv").read_text()
    assert "not sent: watch-only" in text
    assert fake.orders == []
    b.close()


def test_restart_keeps_todays_losses(fake, tmp_path):
    from fxcrew.live import restore_today
    b = broker(fake, watch_only=True)
    cfg = replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"))
    j = Journal(tmp_path / "journal")
    now = b.now()
    if now.hour == 20 and now.minute >= 45 or now.hour == 21 and now.minute < 10:
        pytest.skip("too close to the trading-day rollover")
    for k in range(5):
        j._append(j.trades, dict(opened=now, closed=now - timedelta(minutes=5 - k), strategy="t", symbol="EURUSD",
                                 side=1, lots=0.1, entry=1.1, stop=1.098, target=1.104, exit=1.098,
                                 reason="stop", pnl_usd=-5.0, r=-0.25))
    eng = Engine(b, [OneSignal()], cfg=cfg, journal=j)
    assert restore_today(eng) == 5
    assert "5 losing trades" in eng.rm.day.locked_reason
    eng.tick()
    assert "stopped for the day" in (tmp_path / "journal" / "decisions.csv").read_text()
    b.close()


def test_sizes_as_2000_when_demo_holds_3000(tmp_path):
    f = FakeCTrader()
    f.balance_cents = 300_000
    state = tmp_path / "sizing.json"
    try:
        b = CTraderBroker(creds(), url=f.url, history_days=1, sizing_balance=2000.0, sizing_state=state)
        assert b.balance == 3000.0 and b.equity() == pytest.approx(2000.0)
        assert wait_until(lambda: "EURUSD" in b.ask)
        # risk ceiling uses the $2,000: 0.5 lot with a 60-pip stop = $300 + costs > 1.5% of 2000
        with pytest.raises(CTraderError, match="ceiling"):
            b.place("EURUSD", 1, 0.5, 1.09400, 1.11200, "t", 20)
        b.close()
        f.balance_cents = 290_000                     # bot lost $100 since the start
        b2 = CTraderBroker(creds(), url=f.url, history_days=1, sizing_balance=2000.0, sizing_state=state)
        assert b2.equity() == pytest.approx(1900.0)   # offset kept across restarts
        b2.close()
    finally:
        f.stop()


# ---------------------------------------------------------------- price-feed watchdog
from datetime import datetime

from fxcrew.broker import ctrader as C


def auths(fake):
    return sum(1 for m in fake.received if m["payloadType"] == P.APPLICATION_AUTH_REQ)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def watched(fake, when):
    b = broker(fake)
    clock = Clock()
    b._mono = clock
    b._last_spot = clock.t
    b._spot_at = {}
    b.now = lambda: when
    return b, clock


MONDAY = datetime(2026, 12, 21, 10, 0)
SATURDAY = datetime(2026, 12, 19, 10, 0)


def test_market_hours():
    assert C.market_open(MONDAY)
    assert not C.market_open(SATURDAY)
    assert not C.market_open(datetime(2026, 12, 18, 21, 0))    # Friday after the close
    assert not C.market_open(datetime(2026, 12, 20, 22, 30))   # Sunday before the open settles
    assert C.market_open(datetime(2026, 12, 20, 23, 30))
    assert not C.market_open(datetime(2026, 12, 22, 21, 30))   # daily roll
    assert not C.market_open(datetime(2026, 12, 25, 10, 0))    # Christmas Day


def test_frozen_feed_reconnects_when_market_open(fake):
    b, clock = watched(fake, MONDAY)
    b.sync()
    assert auths(fake) == 1                   # prices are fresh: nothing to do
    clock.t += C.FEED_QUIET_LIMIT + 1
    assert "no prices" in b.feed_problem()
    b.sync()
    assert auths(fake) == 2                   # rebuilt the connection
    assert b._quiet_reconnects == 1 or wait_until(lambda: b._quiet_reconnects == 0)
    b.close()


def test_no_reconnect_while_market_closed(fake):
    b, clock = watched(fake, SATURDAY)
    clock.t += 10 * C.FEED_QUIET_MAX
    assert b.feed_problem() is None
    b.sync()
    assert auths(fake) == 1
    b.close()


def test_quiet_market_backs_off():
    b = CTraderBroker.__new__(CTraderBroker)
    b._quiet_reconnects = 0
    assert b._quiet_limit() == C.FEED_QUIET_LIMIT
    b._quiet_reconnects = 2
    assert b._quiet_limit() == 4 * C.FEED_QUIET_LIMIT
    b._quiet_reconnects = 10
    assert b._quiet_limit() == C.FEED_QUIET_MAX


def test_stale_bars_with_moving_prices_is_a_problem(fake):
    b, clock = watched(fake, MONDAY)
    import pandas as pd
    idx = pd.date_range(MONDAY - timedelta(minutes=40), periods=10, freq="1min")
    b._bars["EURUSD"] = pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1, "volume": 1}, index=idx)
    b._spot_at["EURUSD"] = clock.t
    assert "EURUSD" in b.feed_problem()
    b._feed_reconnect_at = clock.t - 60         # just reconnected for this: give it 15 minutes
    assert b.feed_problem() is None
    b._feed_reconnect_at = float("-inf")
    b._spot_at["EURUSD"] = clock.t - 600       # this symbol is not quoting: no verdict from its bars
    assert b.feed_problem() is None
    b.close()


def test_unanswered_request_drops_connection_then_reconnects(fake):
    b = broker(fake)
    fake.silent.add(P.TRADER_REQ)
    with pytest.raises(CTraderError, match="no answer"):
        b.client.request(P.TRADER_REQ, {"ctidTraderAccountId": b.acct}, timeout=0.3)
    assert b.client.closed.is_set()
    fake.silent.clear()
    b.sync()
    assert auths(fake) == 2 and not b.client.closed.is_set()
    b.close()
