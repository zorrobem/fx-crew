from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from fxcrew.config import load_instruments, load_risk
from fxcrew.risk import LIVE_ENV_VAR, LIVE_ENV_VALUE, OrderRequest, RiskManager

T = datetime(2025, 3, 4, 9, 0)


@pytest.fixture
def rm(tmp_path):
    cfg = replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"))
    return RiskManager(cfg, load_instruments())


def buy(symbol="EURUSD", entry=1.1000, stop=1.0980, target=1.1040, t=T, **kw):
    return OrderRequest(symbol, 1, entry, stop, target, t, "test", **kw)


def test_sizes_to_one_percent(rm):
    d = rm.check(buy(), 2000, [])
    assert d.approved
    assert d.risk_usd <= 20.0 + 1e-6          # 1% of $2,000
    assert d.risk_usd > 15                     # uses most of the budget
    assert d.lots == pytest.approx(0.09)       # 20 pips + costs


def test_rejects_risk_above_ceiling(rm):
    assert not rm.check(buy(risk_pct=2.0), 2000, []).approved
    assert rm.check(buy(risk_pct=1.5), 2000, []).approved


def test_requires_stop_on_correct_side(rm):
    assert "wrong side" in rm.check(buy(stop=1.1010), 2000, []).reason
    assert not rm.check(buy(stop=float("nan")), 2000, []).approved


def test_rejects_unlisted_symbol(rm):
    assert not rm.check(buy(symbol="USDCAD"), 2000, []).approved


def test_rejects_low_reward_risk(rm):
    assert "reward:risk" in rm.check(buy(target=1.1010), 2000, []).reason


def test_exposure_limits(rm):
    assert "already" in rm.check(buy(), 2000, ["EURUSD"]).reason
    assert "max open" in rm.check(buy(), 2000, ["GBPUSD", "XAUUSD"]).reason


def test_rejects_when_min_lot_too_risky(rm):
    # gold with a $50 stop: 0.01 lot risks ~$50 > $20 budget
    d = rm.check(OrderRequest("XAUUSD", 1, 2000, 1950, 2100, T, "t"), 2000, [])
    assert not d.approved and "stop too wide" in d.reason


def test_five_losses_stop_the_day(rm):
    eq = 100000.0  # big account so the 3% rule doesn't trigger first
    rm.roll_day(T, eq)
    for i in range(5):
        assert rm.check(buy(), eq, []).approved
        eq -= 10
        rm.record_closed_trade(-10, T, eq)
    d = rm.check(buy(), eq, [])
    assert not d.approved and "5 losing trades" in d.reason


def test_three_percent_daily_loss_stops_the_day(rm):
    rm.roll_day(T, 2000)
    rm.record_closed_trade(-30, T, 1970)
    rm.record_closed_trade(-20, T, 1950)
    assert rm.check(buy(), 1950, []).approved   # -50: $10 of room left
    rm.record_closed_trade(-10, T, 1940)   # -60 = 3% of 2000
    d = rm.check(buy(), 1940, [])
    assert not d.approved and "daily loss" in d.reason


def test_trade_sized_to_fit_remaining_daily_room(rm):
    rm.roll_day(T, 2000)
    rm.record_closed_trade(-50, T, 1950)   # $10 of daily room left
    d = rm.check(buy(), 1950, [])
    assert d.approved and d.risk_usd <= 10.0 + 1e-6


def test_lock_resets_next_trading_day(rm):
    rm.roll_day(T, 2000)
    for _ in range(5):
        rm.record_closed_trade(-1, T, 2000)
    assert not rm.check(buy(), 1995, []).approved
    tomorrow = datetime(2025, 3, 5, 9, 0)
    assert rm.check(buy(t=tomorrow), 1995, []).approved


def test_day_rolls_at_5pm_new_york(rm):
    rm.roll_day(datetime(2025, 3, 4, 20, 59), 2000)
    for _ in range(5):
        rm.record_closed_trade(-1, datetime(2025, 3, 4, 20, 59), 2000)
    assert not rm.check(buy(t=datetime(2025, 3, 4, 20, 59)), 1995, []).approved
    assert rm.check(buy(t=datetime(2025, 3, 4, 21, 0)), 1995, []).approved


def test_kill_switch(rm):
    rm.cfg.kill_switch_path.write_text("stop")
    assert "kill switch" in rm.check(buy(), 2000, []).reason


def test_news_blackout(tmp_path):
    cfg = replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"))
    rm = RiskManager(cfg, load_instruments(), news_blackouts=lambda s, t: "US CPI")
    assert "news blackout" in rm.check(buy(), 2000, []).reason


def test_live_mode_blocked_without_owner_switches(tmp_path, monkeypatch):
    base = replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"), mode="live")
    assert "disabled" in RiskManager(base, load_instruments()).check(buy(), 2000, []).reason
    enabled = replace(base, live_enabled=True)
    assert "disabled" in RiskManager(enabled, load_instruments()).check(buy(), 2000, []).reason
    monkeypatch.setenv(LIVE_ENV_VAR, LIVE_ENV_VALUE)
    no_ok = RiskManager(enabled, load_instruments(), approver=lambda o, l: False)
    assert "not approved" in no_ok.check(buy(), 2000, []).reason
    ok = RiskManager(enabled, load_instruments(), approver=lambda o, l: True)
    assert ok.check(buy(), 2000, []).approved


def test_jpy_conversion_sizes_correctly(rm):
    # GBPJPY 30-pip stop, USDJPY = 150 -> quote_to_usd = 1/150
    o = OrderRequest("GBPJPY", -1, 190.00, 190.30, 189.40, T, "t")
    d = rm.check(o, 2000, [], quote_to_usd=1 / 150)
    assert d.approved and 15 < d.risk_usd <= 20


def test_open_risk_counts_against_daily_limit(rm):
    rm.roll_day(T, 2000)
    rm.record_closed_trade(-30, T, 1970)          # $30 room left
    d = rm.check(buy(), 1970, ["XAUUSD"], open_risk_usd=25)
    assert d.approved and d.risk_usd <= 5 + 1e-6      # 60 - 30 - 25 = $5 room


def test_open_trades_count_toward_five_losses(rm):
    rm.roll_day(T, 100000)
    for _ in range(4):
        rm.record_closed_trade(-1, T, 100000)
    assert "loss-count" in rm.check(buy(), 100000, ["XAUUSD"]).reason


def test_news_blackouts_from_calendar():
    from fxcrew.news import Blackouts
    ev = [{"title": "Non-Farm Employment Change", "country": "USD", "impact": "High", "date": "2025-03-07T08:30:00-05:00"},
          {"title": "Crude Oil Inventories", "country": "USD", "impact": "Medium", "date": "2025-03-05T10:30:00-05:00"},
          {"title": "German Buba Speech", "country": "EUR", "impact": "Low", "date": "2025-03-07T09:00:00-05:00"}]
    ev.append({"title": "ISM Services PMI", "country": "USD", "impact": "High", "date": "2025-03-05T10:00:00-05:00"})
    b = Blackouts(ev)
    assert "Non-Farm" in b("EURUSD", datetime(2025, 3, 7, 13, 20))   # 13:30 UTC event, 10 min before
    # major release: 30 min before to 60 min after
    assert "major" in b("EURUSD", datetime(2025, 3, 7, 13, 1))
    assert "major" in b("EURUSD", datetime(2025, 3, 7, 14, 25))
    assert b("EURUSD", datetime(2025, 3, 7, 14, 35)) is None
    assert b("EURUSD", datetime(2025, 3, 7, 12, 55)) is None
    # ordinary high-impact: 15 / 15
    assert "ISM" in b("EURUSD", datetime(2025, 3, 5, 14, 50))
    assert b("EURUSD", datetime(2025, 3, 5, 15, 20)) is None
    # open trades are closed in the 5 minutes before a major release only
    assert "Non-Farm" in b.major_soon("XAUUSD", datetime(2025, 3, 7, 13, 26))
    assert b.major_soon("XAUUSD", datetime(2025, 3, 7, 13, 20)) is None
    assert b.major_soon("GBPJPY", datetime(2025, 3, 7, 13, 26)) is None
    assert b.major_soon("EURUSD", datetime(2025, 3, 5, 14, 58)) is None   # ISM is not major
    assert b("GBPJPY", datetime(2025, 3, 7, 13, 30)) is None          # USD news doesn't block GBPJPY
    assert "Crude" in b("XTIUSD", datetime(2025, 3, 5, 15, 35))       # medium but oil-specific
    assert b("EURUSD", datetime(2025, 3, 5, 15, 35)) is None


def test_engine_closes_trades_before_major_news(tmp_path):
    from dataclasses import replace as _replace
    from fxcrew.broker.paper import PaperBroker
    from fxcrew.engine import Engine, Journal
    from fxcrew.news import Blackouts
    from test_backtest_smoke import synthetic
    data = {"EURUSD": synthetic(1.08, 0.00005, days=3, seed=1)}
    start = data["EURUSD"].index[0] + timedelta(hours=30)
    broker = PaperBroker(data, start)
    cfg = _replace(load_risk(), kill_switch_file=str(tmp_path / "KILL"))
    release = start + timedelta(minutes=4)
    ev = [{"title": "Non-Farm Employment Change", "country": "USD", "impact": "High",
           "date": release.isoformat() + "+00:00"}]
    eng = Engine(broker, [], cfg=cfg, news=Blackouts(ev), journal=Journal(tmp_path / "j"))
    px = broker._price("EURUSD")
    broker.place("EURUSD", 1, 0.1, px - 0.01, px + 0.02, "t", 10)
    broker.advance(1)
    eng.tick()
    assert broker.positions() == []
    assert "major news" in (tmp_path / "j" / "trades.csv").read_text()
