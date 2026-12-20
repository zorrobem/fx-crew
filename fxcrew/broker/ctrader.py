"""cTrader Open API broker (IC Markets) - DEMO ACCOUNTS ONLY.

Safety rules built into this class:
- Connects to the demo endpoint only, and refuses to start if the account id is a
  live account (the Open API reports `isLive` for every account on the token).
- Refuses an account whose deposit currency is not USD (all risk maths is in USD).
- Compares each symbol's live contract size with config/instruments.toml and will
  not trade a symbol that differs (the risk sizing would be wrong).
- Every order is a market order with stop-loss and take-profit attached at the
  broker, so protection stays in place even if this program stops. A position that
  comes back without a stop-loss is closed immediately.
- Before sending, re-measures the risk from the current price; refuses the order
  if price is already past the stop or the risk would exceed max_risk_per_trade_pct.
- `watch_only=True` connects and reads prices but never sends an order.
- Positions opened by hand (without the "fxcrew" label) are counted for the
  position limits but never closed by the bot.

Credentials are read from environment variables or a private file outside the
repo (default ~/.config/fxcrew/ctrader.env, must be chmod 600):
  CTRADER_CLIENT_ID, CTRADER_CLIENT_SECRET, CTRADER_ACCESS_TOKEN,
  CTRADER_REFRESH_TOKEN, CTRADER_ACCOUNT_ID   (the demo account's ctidTraderAccountId
  or its login number). Refreshed tokens are written back to that file.
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import stat
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from ..config import Instrument, RiskConfig, load_instruments, load_risk
from . import ctrader_protocol as P
from .base import Broker, ClosedTrade, Position

log = logging.getLogger("fxcrew.ctrader")

LABEL = "fxcrew"
DEFAULT_CREDENTIALS = Path.home() / ".config" / "fxcrew" / "ctrader.env"
KEYS = ("CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET", "CTRADER_ACCESS_TOKEN",
        "CTRADER_REFRESH_TOKEN", "CTRADER_ACCOUNT_ID")


class CTraderError(RuntimeError):
    pass


class WatchOnly(RuntimeError):
    pass


# Price-feed watchdog: if no prices arrive for this long while markets are open, the connection is
# treated as frozen and rebuilt. After a reconnect that brings no prices (e.g. a holiday), the wait
# doubles each time, up to an hour, so a quiet market does not cause a reconnect every few minutes.
FEED_QUIET_LIMIT = 300.0
FEED_QUIET_MAX = 3600.0
BARS_STALE_MINUTES = 10   # spot prices are moving but the newest 1-minute bar is older than this
BARS_RECONNECT_GAP = 900  # at most one reconnect per 15 minutes for stale bars


def market_open(t: datetime) -> bool:
    """Rough FX/metals/oil hours in UTC, erring towards 'closed' so the watchdog never reconnects
    for a market that is simply shut: weekend Fri 20:55 - Sun 23:10, the daily roll 20:55 - 23:10,
    and Christmas Day / New Year's Day."""
    if (t.month, t.day) in ((12, 25), (1, 1)):
        return False
    hm = t.hour * 60 + t.minute
    if t.weekday() == 5 or (t.weekday() == 4 and hm >= 20 * 60 + 55) or (t.weekday() == 6 and hm < 23 * 60 + 10):
        return False
    return not (20 * 60 + 55 <= hm < 23 * 60 + 10)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- credentials
@dataclass
class Credentials:
    client_id: str
    client_secret: str
    access_token: str
    refresh_token: str
    account_id: int
    path: Path | None = None

    @classmethod
    def load(cls, path: Path | None = None) -> "Credentials":
        path = Path(os.environ.get("FXCREW_CTRADER_ENV", path or DEFAULT_CREDENTIALS))
        vals: dict[str, str] = {}
        if path.exists():
            mode = path.stat().st_mode
            if mode & (stat.S_IRWXG | stat.S_IRWXO):
                raise CTraderError(f"{path} can be read by other users - run: chmod 600 {path}")
            for line in path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    vals[k.strip()] = v.strip().strip('"').strip("'")
        for k in KEYS:
            if os.environ.get(k):
                vals[k] = os.environ[k]
        missing = [k for k in KEYS if not vals.get(k)]
        if missing:
            raise CTraderError(f"missing {', '.join(missing)} (set them in {path} or the environment)")
        digits = "".join(ch for ch in vals["CTRADER_ACCOUNT_ID"] if ch.isdigit())
        if not digits:
            raise CTraderError("CTRADER_ACCOUNT_ID must be the demo account number (digits only)")
        return cls(vals["CTRADER_CLIENT_ID"], vals["CTRADER_CLIENT_SECRET"], vals["CTRADER_ACCESS_TOKEN"],
                   vals["CTRADER_REFRESH_TOKEN"], int(digits), path if path.exists() else None)

    def save_tokens(self, access: str, refresh: str) -> None:
        self.access_token, self.refresh_token = access, refresh
        if not self.path:
            log.warning("token refreshed but no credentials file to save it in")
            return
        lines, seen = [], set()
        for line in self.path.read_text().splitlines():
            k = line.split("=", 1)[0].strip()
            if k == "CTRADER_ACCESS_TOKEN":
                line, _ = f"CTRADER_ACCESS_TOKEN={access}", seen.add(k)
            elif k == "CTRADER_REFRESH_TOKEN":
                line, _ = f"CTRADER_REFRESH_TOKEN={refresh}", seen.add(k)
            lines.append(line)
        for k, v in (("CTRADER_ACCESS_TOKEN", access), ("CTRADER_REFRESH_TOKEN", refresh)):
            if k not in seen:
                lines.append(f"{k}={v}")
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n")
        tmp.chmod(0o600)
        tmp.replace(self.path)


# ---------------------------------------------------------------- connection
class CTraderClient:
    """One WebSocket connection: request/response matching, events, heartbeats."""

    def __init__(self, url: str = P.DEMO_URL, timeout: float = 20.0):
        from websockets.sync.client import connect
        self.url = url
        try:  # websockets >= 17 wants this flag for a long-lived connection used outside a `with` block
            self.ws = connect(url, open_timeout=timeout, max_size=2 ** 25, legacy=True)
        except TypeError:
            self.ws = connect(url, open_timeout=timeout, max_size=2 ** 25)
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._waiters: list[tuple] = []
        self.handlers: list = []
        self.closed = threading.Event()
        threading.Thread(target=self._reader, daemon=True, name="ctrader-reader").start()
        threading.Thread(target=self._heartbeat, daemon=True, name="ctrader-heartbeat").start()

    def send(self, m: dict) -> None:
        with self._send_lock:
            self.ws.send(json.dumps(m))

    def _reader(self):
        try:
            for raw in self.ws:
                m = json.loads(raw)
                if m.get("payloadType") == P.HEARTBEAT_EVENT:
                    continue
                with self._lock:
                    for w in list(self._waiters):
                        pred, ev, slot = w
                        if not ev.is_set() and pred(m):
                            slot["msg"] = m
                            ev.set()
                for h in list(self.handlers):
                    try:
                        h(m)
                    except Exception:  # a bad handler must not kill the connection
                        log.exception("event handler failed")
        except Exception as e:
            log.warning("connection closed: %s", e)
        finally:
            self.closed.set()

    def _heartbeat(self):
        while not self.closed.wait(10):
            try:
                self.send({"payloadType": P.HEARTBEAT_EVENT, "payload": {}})
            except Exception:
                self.closed.set()

    def waiter(self, pred):
        ev, slot = threading.Event(), {}
        w = (pred, ev, slot)
        with self._lock:
            self._waiters.append(w)
        return w

    def wait(self, w, timeout: float) -> dict:
        pred, ev, slot = w
        try:
            if not ev.wait(timeout):
                raise TimeoutError("no answer from cTrader")
            return slot["msg"]
        finally:
            with self._lock:
                if w in self._waiters:
                    self._waiters.remove(w)

    def request(self, payload_type: int, payload: dict, timeout: float = 30.0) -> dict:
        if self.closed.is_set():
            raise CTraderError("not connected")
        mid = f"fx{next(self._ids)}"
        w = self.waiter(lambda m: m.get("clientMsgId") == mid)
        try:
            self.send(P.msg(payload_type, payload, mid))
            m = self.wait(w, timeout)
        except Exception as e:
            # A connection that stops answering is dead even if the socket never reported it closed
            # (a "half-open" connection). Close it so the next engine tick reconnects.
            log.warning("cTrader did not answer (%s) - dropping the connection", e or type(e).__name__)
            self.close()
            raise CTraderError(f"no answer from cTrader: {e or type(e).__name__}") from e
        if m.get("payloadType") in P.ERROR_TYPES:
            pl = m.get("payload", {})
            raise CTraderError(f"{pl.get('errorCode', 'error')}: {pl.get('description', '')}".strip())
        return m.get("payload", {})

    def close(self):
        self.closed.set()
        try:
            self.ws.close()
        except Exception:
            pass


# ---------------------------------------------------------------- broker
@dataclass
class SymbolSpec:
    symbol: str
    symbol_id: int
    digits: int
    lot_size: int          # volume units (cents) per 1.0 lot
    min_volume: int
    step_volume: int
    max_volume: int
    tradable: bool = True
    problem: str = ""


@dataclass
class _Meta:
    volume: int
    symbol_id: int
    open_commission: float = 0.0
    ours: bool = True
    close_reason: str = ""


class CTraderBroker(Broker):
    is_demo = True

    def __init__(self, creds: Credentials | None = None, url: str = P.DEMO_URL, watch_only: bool = False,
                 cfg: RiskConfig | None = None, instruments: dict[str, Instrument] | None = None,
                 symbols: tuple[str, ...] | None = None, history_days: int = 15, subscribe: bool = True,
                 sizing_balance: float | None = None, sizing_state: Path | None = None):
        if url != P.DEMO_URL and not url.startswith(("ws://localhost", "ws://127.0.0.1")):
            raise CTraderError("demo endpoint only - live trading is not enabled in fx-crew")
        self.creds = creds or Credentials.load()
        self.url = url
        self.watch_only = watch_only
        self.cfg = cfg or load_risk()
        self.inst = instruments or load_instruments()
        self.symbols = tuple(symbols or self.cfg.allowed_symbols)
        self.history_days = history_days
        self.subscribe = subscribe
        self.client: CTraderClient | None = None
        self.specs: dict[str, SymbolSpec] = {}
        self.by_id: dict[int, str] = {}
        self.bid: dict[str, float] = {}
        self.ask: dict[str, float] = {}
        self.balance = 0.0
        self.money_digits = 2
        self.account_login = None
        self._pos: dict[str, Position] = {}
        self._meta: dict[str, _Meta] = {}
        self._closed: list[ClosedTrade] = []
        self._bars: dict[str, pd.DataFrame] = {}
        self._bars_minute: dict[str, datetime] = {}
        self._lock = threading.RLock()
        self._mono = time.monotonic            # clock for the watchdog (replaced in tests)
        self._last_spot = self._mono()         # newest price of any symbol
        self._spot_at: dict[str, float] = {}   # newest price per symbol
        self._quiet_reconnects = 0
        self._feed_reconnect_at = float("-inf")
        # Size trades as if the account held `sizing_balance` (e.g. the owner's real $2,000)
        # plus the bot's own P&L since the start; the rest of the demo balance is ignored.
        self.sizing_balance = sizing_balance
        self.sizing_state = sizing_state
        self.offset = 0.0
        self.connect()
        if sizing_balance is not None:
            self._load_offset()

    def _load_offset(self) -> None:
        st = {}
        if self.sizing_state and self.sizing_state.exists():
            st = json.loads(self.sizing_state.read_text())
        key = str(self.acct)
        if key not in st or st[key].get("sizing_balance") != self.sizing_balance:
            st[key] = {"sizing_balance": self.sizing_balance, "offset": round(self.balance - self.sizing_balance, 2),
                       "since": utcnow().isoformat(timespec="seconds")}
            if self.sizing_state:
                self.sizing_state.parent.mkdir(parents=True, exist_ok=True)
                self.sizing_state.write_text(json.dumps(st, indent=1))
        self.offset = float(st[key]["offset"])
        log.info("sizing trades as a %.2f account (demo balance %.2f, ignoring %.2f)",
                 self.sizing_balance, self.balance, self.offset)

    # ---------------- connection / setup
    @property
    def acct(self) -> int:
        return self.creds.account_id

    def connect(self) -> None:
        if self.client:
            self.client.close()
        self._last_spot = self._mono()
        self._spot_at.clear()
        self._bars_minute.clear()      # fetch bars afresh on the new connection
        c = self.client = CTraderClient(self.url)
        c.handlers.append(self._on_event)
        c.request(P.APPLICATION_AUTH_REQ, {"clientId": self.creds.client_id, "clientSecret": self.creds.client_secret})
        accounts = self._accounts_for_token()
        match = [a for a in accounts if self.acct in (int(a.get("ctidTraderAccountId", 0)), int(a.get("traderLogin", 0) or 0))]
        if not match:
            raise CTraderError(f"account {self.acct} is not on this access token - grant it in the Open API Sandbox")
        a = match[0]
        if a.get("isLive"):
            c.close()
            raise CTraderError(f"account {self.acct} is a LIVE account - fx-crew only connects demo accounts")
        self.creds.account_id = int(a["ctidTraderAccountId"])
        self.account_login = a.get("traderLogin")
        c.request(P.ACCOUNT_AUTH_REQ, {"ctidTraderAccountId": self.acct, "accessToken": self.creds.access_token})
        self._load_trader(check_currency=True)
        self._load_symbols()
        self._reconcile()
        if self.subscribe:
            ids = [s.symbol_id for s in self.specs.values()]
            if ids:
                c.request(P.SUBSCRIBE_SPOTS_REQ, {"ctidTraderAccountId": self.acct, "symbolId": ids})
        log.info("connected to cTrader demo account %s, balance %.2f", self.account_login, self.balance)

    def _accounts_for_token(self) -> list[dict]:
        try:
            r = self.client.request(P.GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ, {"accessToken": self.creds.access_token})
        except CTraderError as e:
            if "TOKEN" not in str(e).upper():
                raise
            self.refresh_token()
            r = self.client.request(P.GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ, {"accessToken": self.creds.access_token})
        return r.get("ctidTraderAccount", [])

    def refresh_token(self) -> None:
        r = self.client.request(P.REFRESH_TOKEN_REQ, {"refreshToken": self.creds.refresh_token})
        self.creds.save_tokens(r["accessToken"], r.get("refreshToken", self.creds.refresh_token))
        log.info("access token refreshed")

    def _load_trader(self, check_currency=False) -> None:
        t = self.client.request(P.TRADER_REQ, {"ctidTraderAccountId": self.acct})["trader"]
        self.money_digits = int(t.get("moneyDigits", 2))
        self.balance = P.money(t.get("balance"), self.money_digits)
        if check_currency:
            assets = self.client.request(P.ASSET_LIST_REQ, {"ctidTraderAccountId": self.acct}).get("asset", [])
            names = {int(x["assetId"]): x.get("name") for x in assets}
            cur = names.get(int(t.get("depositAssetId", -1)))
            if cur != self.cfg.account_currency:
                raise CTraderError(f"account currency is {cur}, expected {self.cfg.account_currency}")

    def _load_symbols(self) -> None:
        lst = self.client.request(P.SYMBOLS_LIST_REQ, {"ctidTraderAccountId": self.acct}).get("symbol", [])
        ids = {}
        for s in lst:
            name = s.get("symbolName", "")
            if name in self.symbols:
                ids[name] = int(s["symbolId"])
        missing = set(self.symbols) - set(ids)
        if missing:
            log.warning("symbols not found at broker: %s", ", ".join(sorted(missing)))
        if not ids:
            return
        full = self.client.request(P.SYMBOL_BY_ID_REQ, {"ctidTraderAccountId": self.acct,
                                                         "symbolId": list(ids.values())}).get("symbol", [])
        for s in full:
            sid = int(s["symbolId"])
            name = next(n for n, i in ids.items() if i == sid)
            spec = SymbolSpec(name, sid, int(s.get("digits", 5)), int(s.get("lotSize", 0)),
                              int(s.get("minVolume", 0)), int(s.get("stepVolume", 1) or 1), int(s.get("maxVolume", 0)))
            units_per_lot = spec.lot_size / 100
            if abs(units_per_lot - self.inst[name].contract_size) > 1e-9:
                spec.tradable = False
                spec.problem = (f"broker contract size {units_per_lot:g} != instruments.toml "
                                f"{self.inst[name].contract_size:g} - not trading {name}")
                log.error(spec.problem)
            self.specs[name] = spec
            self.by_id[sid] = name

    def _reconcile(self) -> None:
        r = self.client.request(P.RECONCILE_REQ, {"ctidTraderAccountId": self.acct})
        live_ids = set()
        for p in r.get("position", []):
            pid = str(p["positionId"])
            live_ids.add(pid)
            if pid not in self._pos:
                self._register_position(p, commission=0.0)
        gone = [pid for pid in self._pos if pid not in live_ids]
        if gone:
            self._recover_closes(gone)

    def _recover_closes(self, gone: list[str]) -> None:
        """Positions that closed while we were disconnected: find their closing deals."""
        start = min(self._pos[g].opened for g in gone) - timedelta(minutes=5)
        deals = self.client.request(P.DEAL_LIST_REQ, {"ctidTraderAccountId": self.acct,
                                                      "fromTimestamp": P.epoch_ms(start),
                                                      "toTimestamp": P.epoch_ms(utcnow() + timedelta(minutes=1))}).get("deal", [])
        for g in gone:
            closing = [d for d in deals if str(d.get("positionId")) == g and d.get("closePositionDetail")]
            if closing:
                self._closed_from_deal(g, closing[-1], order_type=None)
            else:
                with self._lock:
                    p = self._pos.pop(g)
                    self._meta.pop(g, None)
                log.error("position %s %s disappeared and no closing deal was found", g, p.symbol)

    def ensure_connected(self) -> None:
        if self.client is None or self.client.closed.is_set():
            log.warning("reconnecting to cTrader")
            self.connect()
            return
        problem = self.feed_problem()
        if problem:
            self._quiet_reconnects += 1
            self._feed_reconnect_at = self._mono()
            log.warning("price feed looks frozen (%s) - reconnecting to cTrader", problem)
            self.connect()

    def _quiet_limit(self) -> float:
        return min(FEED_QUIET_MAX, FEED_QUIET_LIMIT * 2 ** self._quiet_reconnects)

    def feed_problem(self) -> str | None:
        """Why the price feed looks frozen, or None if it looks healthy (or markets are closed)."""
        if not self.subscribe or not market_open(self.now()):
            return None
        mono = self._mono()
        quiet = mono - self._last_spot
        if quiet > self._quiet_limit():
            return f"no prices for {quiet / 60:.0f} min"
        if mono - self._feed_reconnect_at < BARS_RECONNECT_GAP:
            return None
        now = self.now()
        for name, at in list(self._spot_at.items()):
            df = self._bars.get(name)
            if mono - at > 120 or df is None or not len(df):
                continue
            last = df.index[-1].to_pydatetime() if hasattr(df.index[-1], "to_pydatetime") else df.index[-1]
            if now - last > timedelta(minutes=BARS_STALE_MINUTES):
                return f"{name} prices are moving but its newest 1-minute bar is {last:%H:%M} UTC"
        return None

    def feed_status(self) -> str:
        """Short health note for the hourly log line."""
        return f"last price {self._mono() - self._last_spot:.0f}s ago"

    def sync(self) -> None:
        """Call once per engine tick: reconnect if needed and refresh the balance."""
        self.ensure_connected()
        self._load_trader()

    # ---------------- events
    def _on_event(self, m: dict) -> None:
        t, pl = m.get("payloadType"), m.get("payload", {})
        if t == P.SPOT_EVENT:
            name = self.by_id.get(int(pl.get("symbolId", -1)))
            if name:
                self._last_spot = self._spot_at[name] = self._mono()
                self._quiet_reconnects = 0
                if "bid" in pl:
                    self.bid[name] = P.to_price(pl["bid"])
                if "ask" in pl:
                    self.ask[name] = P.to_price(pl["ask"])
        elif t == P.EXECUTION_EVENT:
            self._on_execution(pl)
        elif t in (P.ACCOUNTS_TOKEN_INVALIDATED_EVENT, P.CLIENT_DISCONNECT_EVENT, P.ACCOUNT_DISCONNECT_EVENT):
            log.warning("cTrader says: disconnected (%s) %s", t, pl.get("reason", ""))
            if self.client:
                self.client.close()

    def _on_execution(self, pl: dict) -> None:
        if int(pl.get("executionType", 0)) not in (P.EXEC_FILLED, P.EXEC_PARTIAL_FILL):
            return
        pos, deal = pl.get("position", {}), pl.get("deal", {})
        pid = str(pos.get("positionId", deal.get("positionId", "")))
        if not pid:
            return
        if deal.get("closePositionDetail"):
            if pid in self._pos and int(pos.get("positionStatus", P.POSITION_CLOSED)) == P.POSITION_CLOSED:
                self._closed_from_deal(pid, deal, int(pl.get("order", {}).get("orderType", 0)))
        elif pid not in self._pos:
            md = deal.get("moneyDigits", self.money_digits)
            self._register_position(pos, commission=P.money(deal.get("commission"), md),
                                    fill=float(deal["executionPrice"]) if "executionPrice" in deal else None)

    def _register_position(self, p: dict, commission: float, fill: float | None = None) -> None:
        td = p.get("tradeData", {})
        sid = int(td.get("symbolId", -1))
        name = self.by_id.get(sid, f"id{sid}")
        ours = td.get("label") == LABEL
        strategy, risk = "manual", 0.0
        if ours:
            parts = (td.get("comment") or "").split("|")
            strategy = parts[0] or "fxcrew"
            try:
                risk = float(parts[1])
            except (IndexError, ValueError):
                risk = 0.0
        side = 1 if int(td.get("tradeSide", P.SIDE_BUY)) == P.SIDE_BUY else -1
        entry = fill if fill is not None else float(p.get("price", 0))
        stop = float(p["stopLoss"]) if p.get("stopLoss") else 0.0
        target = float(p["takeProfit"]) if p.get("takeProfit") else 0.0
        volume = int(td.get("volume", 0))
        spec = self.specs.get(name)
        lots = volume / spec.lot_size if spec and spec.lot_size else 0.0
        if not risk:
            risk = self._risk_of(name, side, entry, stop, lots)
        opened = P.from_ms(td["openTimestamp"]) if td.get("openTimestamp") else utcnow()
        pos = Position(str(p["positionId"]), name, side, lots, entry, stop, target, opened, risk, strategy)
        with self._lock:
            self._pos[pos.id] = pos
            self._meta[pos.id] = _Meta(volume, sid, commission, ours)
        log.info("position %s %s %s %.2f lots @ %s sl %s tp %s (%s)", pos.id, name, "BUY" if side > 0 else "SELL",
                 lots, entry, stop, target, strategy)

    def _risk_of(self, name, side, entry, stop, lots) -> float:
        if name not in self.inst:
            return 0.0
        if not stop:  # no stop: assume the per-trade ceiling so limits stay conservative
            return self.equity_estimate() * self.cfg.max_risk_per_trade_pct / 100
        i = self.inst[name]
        try:
            q = self.quote_to_usd(name)
        except CTraderError:
            return self.equity_estimate() * self.cfg.max_risk_per_trade_pct / 100
        return abs(entry - stop) * i.contract_size * lots * q + i.commission_per_lot_rt * lots

    def _closed_from_deal(self, pid: str, deal: dict, order_type: int | None) -> None:
        with self._lock:
            p = self._pos.pop(pid, None)
            meta = self._meta.pop(pid, None)
        if p is None:
            return
        cpd = deal["closePositionDetail"]
        md = cpd.get("moneyDigits", deal.get("moneyDigits", self.money_digits))
        pnl = P.money(cpd.get("grossProfit"), md) + P.money(cpd.get("swap"), md) + P.money(cpd.get("commission"), md)
        pnl += meta.open_commission if meta else 0.0
        if "balance" in cpd:
            self.balance = P.money(cpd["balance"], md)
        exit_px = float(deal.get("executionPrice", 0))
        if meta and meta.close_reason:
            reason = meta.close_reason
        elif order_type == P.ORDER_TYPE_STOP_LOSS_TAKE_PROFIT and p.stop and p.target:
            reason = "stop" if abs(exit_px - p.stop) <= abs(exit_px - p.target) else "target"
        elif order_type is None:
            reason = "closed while disconnected"
        else:
            reason = "closed outside bot"
        ts = P.from_ms(deal["executionTimestamp"]) if deal.get("executionTimestamp") else utcnow()
        ct = ClosedTrade(p, exit_px, ts, pnl, reason)
        with self._lock:
            self._closed.append(ct)
        log.info("closed %s %s at %s (%s) pnl %.2f", pid, p.symbol, exit_px, reason, pnl)

    # ---------------- Broker interface
    def now(self) -> datetime:
        return utcnow()

    def equity_estimate(self) -> float:
        eq = self.balance
        for p in list(self._pos.values()):
            px = self.bid.get(p.symbol) if p.side > 0 else self.ask.get(p.symbol)
            if px and p.symbol in self.inst:
                eq += p.side * (px - p.entry) * self.inst[p.symbol].contract_size * p.lots * self.quote_to_usd(p.symbol)
        return eq

    def equity(self) -> float:
        """Equity used for risk sizing and daily limits (see sizing_balance)."""
        return self.equity_estimate() - self.offset

    def positions(self) -> list[Position]:
        with self._lock:
            return list(self._pos.values())

    def quote_to_usd(self, symbol: str) -> float:
        q = self.inst[symbol].quote
        if q == "USD":
            return 1.0
        if q == "JPY":
            gj, gu = self.bid.get("GBPJPY"), self.bid.get("GBPUSD")
            if gj and gu:
                return gu / gj
        raise CTraderError(f"no conversion rate for {q} yet (waiting for prices)")

    def m1_bars(self, symbol: str, lookback_days: int) -> pd.DataFrame:
        if symbol not in self.specs:
            return pd.DataFrame()
        now = self.now()
        minute = now.replace(second=0, microsecond=0)
        if self._bars_minute.get(symbol) != minute:
            have = self._bars.get(symbol)
            start = (have.index[-1] if have is not None and len(have) else now - timedelta(days=max(lookback_days, self.history_days)))
            new = self.history(symbol, start, now)
            df = pd.concat([have, new]) if have is not None and len(have) else new
            if len(df):
                df = df[~df.index.duplicated(keep="last")].sort_index()
                df = df[df.index >= now - timedelta(days=max(lookback_days, self.history_days) + 1)]
            self._bars[symbol] = df
            self._bars_minute[symbol] = minute
        df = self._bars.get(symbol, pd.DataFrame())
        if df.empty:
            return df
        # only bars that have CLOSED (a bar labelled 10:05 closes at 10:06)
        return df[(df.index >= now - timedelta(days=lookback_days)) & (df.index + timedelta(minutes=1) <= now)]

    def history(self, symbol: str, start: datetime, end: datetime, chunk_days: float = 5,
                pause: float = 0.25) -> pd.DataFrame:
        """1-minute BID bars from the broker, fetched in chunks."""
        sid = self.specs[symbol].symbol_id
        rows = []
        t = start
        while t < end:
            t2 = min(end, t + timedelta(days=chunk_days))
            r = self.client.request(P.GET_TRENDBARS_REQ, {"ctidTraderAccountId": self.acct, "symbolId": sid,
                                                          "period": P.PERIOD_M1, "fromTimestamp": P.epoch_ms(t),
                                                          "toTimestamp": P.epoch_ms(t2)}, timeout=60)
            rows += [P.decode_trendbar(tb) for tb in r.get("trendbar", [])]
            t = t2
            if t < end:
                time.sleep(pause)
        if not rows:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"]).set_index("time")
        df.index.name = None
        return df[~df.index.duplicated(keep="last")].sort_index()

    def place(self, symbol, side, lots, stop, target, strategy, risk_usd) -> Position:
        if self.watch_only:
            raise WatchOnly("watch-only mode: order not sent")
        spec = self.specs.get(symbol)
        if spec is None or not spec.tradable:
            raise CTraderError(spec.problem if spec else f"{symbol} not available at broker")
        px = self.ask.get(symbol) if side > 0 else self.bid.get(symbol)
        if not px:
            raise CTraderError(f"no live price for {symbol} yet")
        dist_sl = (px - stop) if side > 0 else (stop - px)
        dist_tp = (target - px) if side > 0 else (px - target)
        if dist_sl <= 0 or dist_tp <= 0:
            raise CTraderError(f"price {px} already beyond stop/target - order not sent")
        volume = int(round(lots * spec.lot_size)) // spec.step_volume * spec.step_volume
        if volume < spec.min_volume:
            raise CTraderError(f"{lots} lots is below the broker minimum for {symbol}")
        if spec.max_volume and volume > spec.max_volume:
            raise CTraderError(f"{lots} lots is above the broker maximum for {symbol}")
        real_lots = volume / spec.lot_size
        i = self.inst[symbol]
        real_risk = dist_sl * i.contract_size * real_lots * self.quote_to_usd(symbol) + i.commission_per_lot_rt * real_lots
        ceiling = self.equity() * self.cfg.max_risk_per_trade_pct / 100
        if real_risk > ceiling:
            raise CTraderError(f"price moved: risk now ${real_risk:.2f} > {self.cfg.max_risk_per_trade_pct}% ceiling - not sent")
        tag = uuid.uuid4().hex[:10]
        comment = f"{strategy}|{real_risk:.2f}|{tag}"
        payload = {"ctidTraderAccountId": self.acct, "symbolId": spec.symbol_id, "orderType": P.ORDER_TYPE_MARKET,
                   "tradeSide": P.SIDE_BUY if side > 0 else P.SIDE_SELL, "volume": volume,
                   "relativeStopLoss": P.relative_distance(dist_sl, spec.digits),
                   "relativeTakeProfit": P.relative_distance(dist_tp, spec.digits),
                   "label": LABEL, "comment": comment}
        c = self.client
        mid = f"ord-{tag}"

        def done(m):
            pt, pl = m.get("payloadType"), m.get("payload", {})
            if m.get("clientMsgId") == mid and pt in P.ERROR_TYPES:
                return True
            if pt == P.EXECUTION_EVENT:
                td = pl.get("position", {}).get("tradeData", {})
                same = m.get("clientMsgId") == mid or (td.get("comment") or "").endswith(tag)
                return same and int(pl.get("executionType", 0)) in (P.EXEC_FILLED, P.EXEC_REJECTED, P.EXEC_CANCELLED,
                                                                      P.EXEC_EXPIRED)
            return False

        w = c.waiter(done)
        c.send(P.msg(P.NEW_ORDER_REQ, payload, mid))
        m = c.wait(w, 30)
        pl = m.get("payload", {})
        if m.get("payloadType") in P.ERROR_TYPES or int(pl.get("executionType", 0)) != P.EXEC_FILLED:
            raise CTraderError(f"order not filled: {pl.get('errorCode', '')} {pl.get('description', '')}".strip())
        pid = str(pl.get("position", {}).get("positionId"))
        for _ in range(50):  # the event handler registers it
            if pid in self._pos:
                break
            time.sleep(0.02)
        pos = self._pos.get(pid)
        if pos is None:
            raise CTraderError("order filled but position not registered")
        pos.risk_usd = real_risk
        pos.strategy = strategy
        if not pos.stop:
            log.error("position %s has no stop-loss at the broker - closing it", pid)
            self._close_position(pid, "no stop-loss attached")
            raise CTraderError("position had no stop-loss; closed")
        return pos

    def _close_position(self, pid: str, reason: str) -> None:
        meta = self._meta.get(pid)
        if not meta:
            return
        meta.close_reason = reason
        self.client.request(P.CLOSE_POSITION_REQ, {"ctidTraderAccountId": self.acct, "positionId": int(pid),
                                                   "volume": meta.volume})

    def close_symbol(self, symbol: str, reason: str) -> list[ClosedTrade]:
        return self.close_all(reason, symbol)

    def close_all(self, reason: str, symbol: str | None = None) -> list[ClosedTrade]:
        """Close the bot's positions (hand-opened trades are left alone)."""
        ours = [pid for pid, m in list(self._meta.items())
                if m.ours and (symbol is None or self._pos.get(pid) and self._pos[pid].symbol == symbol)]
        for pid in ours:
            try:
                self._close_position(pid, reason)
            except CTraderError as e:
                log.error("could not close %s: %s", pid, e)
        deadline = time.time() + 15
        while time.time() < deadline and any(pid in self._pos for pid in ours):
            time.sleep(0.1)
        return self.poll_closed()

    def poll_closed(self) -> list[ClosedTrade]:
        with self._lock:
            out, self._closed = self._closed, []
        return out

    def close(self) -> None:
        if self.client:
            self.client.close()
