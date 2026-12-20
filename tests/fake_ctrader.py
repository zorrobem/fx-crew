"""A small fake cTrader Open API JSON server for tests (no network, no real account)."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

from websockets.sync.server import serve

from fxcrew.broker import ctrader_protocol as P

SYMBOLS = {  # name: (id, digits, lotSize, price)
    "EURUSD": (1, 5, 10_000_000, 1.10000),
    "GBPUSD": (2, 5, 10_000_000, 1.27000),
    "GBPJPY": (7, 3, 10_000_000, 190.000),
    "XAUUSD": (41, 2, 10_000, 2600.00),
    "XTIUSD": (50, 2, 10_000, 70.00),
}


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class FakeCTrader:
    def __init__(self, is_live=False, token="good", lot_sizes=None, no_stop=False, currency="USD"):
        self.is_live = is_live
        self.valid_token = token
        self.no_stop = no_stop
        self.currency = currency
        self.symbols = {k: (v[0], v[1], (lot_sizes or {}).get(k, v[2]), v[3]) for k, v in SYMBOLS.items()}
        self.balance_cents = 200_000
        self.positions: dict[int, dict] = {}
        self.orders: list[dict] = []
        self.received: list[dict] = []
        self.next_id = 1000
        self.conns = []
        self.silent: set[int] = set()   # request types the fake never answers (a frozen connection)
        self.server = serve(self._handler, "127.0.0.1", 0)
        self.port = self.server.socket.getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()

    # ---- helpers
    def push(self, m):
        for c in list(self.conns):
            try:
                c.send(json.dumps(m))
            except Exception:
                pass

    def add_manual_position(self, name="GBPUSD", volume=1_000_000):
        sid = self.symbols[name][0]
        pid = self._new_id()
        self.positions[pid] = {"positionId": pid, "positionStatus": P.POSITION_OPEN, "price": self.symbols[name][3],
                               "stopLoss": self.symbols[name][3] - 0.002,
                               "tradeData": {"symbolId": sid, "volume": volume, "tradeSide": P.SIDE_BUY,
                                             "openTimestamp": P.epoch_ms(now_utc())}}
        return pid

    def _new_id(self):
        self.next_id += 1
        return self.next_id

    def hit_stop(self, pid):
        p = self.positions[pid]
        self._close(pid, p["stopLoss"], order_type=P.ORDER_TYPE_STOP_LOSS_TAKE_PROFIT)

    def _close(self, pid, price, order_type, mid=None):
        p = self.positions.pop(pid)
        td = p["tradeData"]
        name = next(n for n, v in self.symbols.items() if v[0] == td["symbolId"])
        units = td["volume"] / 100
        side = 1 if td["tradeSide"] == P.SIDE_BUY else -1
        gross = round(side * (price - p["price"]) * units * 100)  # USD-quoted symbols, cents
        self.balance_cents += gross - 350
        p = dict(p, positionStatus=P.POSITION_CLOSED, tradeData=dict(td, volume=0))
        m = P.msg(P.EXECUTION_EVENT, {
            "ctidTraderAccountId": 99, "executionType": P.EXEC_FILLED, "position": p,
            "order": {"orderType": order_type},
            "deal": {"positionId": pid, "executionPrice": price, "executionTimestamp": P.epoch_ms(now_utc()),
                     "moneyDigits": 2, "commission": -350,
                     "closePositionDetail": {"grossProfit": gross, "swap": 0, "commission": -350,
                                             "balance": self.balance_cents, "moneyDigits": 2}}}, mid)
        self.push(m)
        return name

    # ---- protocol
    def _handler(self, ws):
        self.conns.append(ws)
        try:
            for raw in ws:
                m = json.loads(raw)
                self.received.append(m)
                t, pl, mid = m["payloadType"], m.get("payload", {}), m.get("clientMsgId")
                if t == P.HEARTBEAT_EVENT or t in self.silent:
                    continue
                out = self._answer(t, pl, mid)
                for o in out or []:
                    ws.send(json.dumps(o))
        finally:
            self.conns.remove(ws)

    def _err(self, mid, code, text=""):
        return [P.msg(P.OA_ERROR_RES, {"errorCode": code, "description": text}, mid)]

    def _answer(self, t, pl, mid):
        if t == P.APPLICATION_AUTH_REQ:
            if pl.get("clientSecret") != "secret":
                return self._err(mid, "CH_CLIENT_AUTH_FAILURE")
            return [P.msg(P.APPLICATION_AUTH_RES, {}, mid)]
        if t == P.GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ:
            if pl["accessToken"] != self.valid_token:
                return self._err(mid, "CH_ACCESS_TOKEN_INVALID")
            return [P.msg(P.GET_ACCOUNTS_BY_ACCESS_TOKEN_RES, {"ctidTraderAccount": [
                {"ctidTraderAccountId": 99, "isLive": self.is_live, "traderLogin": 5551234}]}, mid)]
        if t == P.REFRESH_TOKEN_REQ:
            self.valid_token = "fresh"
            return [P.msg(P.REFRESH_TOKEN_RES, {"accessToken": "fresh", "refreshToken": "refresh2"}, mid)]
        if t == P.ACCOUNT_AUTH_REQ:
            if pl["accessToken"] != self.valid_token:
                return self._err(mid, "CH_ACCESS_TOKEN_INVALID")
            return [P.msg(P.ACCOUNT_AUTH_RES, {}, mid)]
        if t == P.TRADER_REQ:
            return [P.msg(P.TRADER_RES, {"trader": {"balance": self.balance_cents, "moneyDigits": 2,
                                                    "depositAssetId": 15}}, mid)]
        if t == P.ASSET_LIST_REQ:
            return [P.msg(P.ASSET_LIST_RES, {"asset": [{"assetId": 15, "name": self.currency}]}, mid)]
        if t == P.SYMBOLS_LIST_REQ:
            return [P.msg(P.SYMBOLS_LIST_RES, {"symbol": [{"symbolId": v[0], "symbolName": k}
                                                           for k, v in self.symbols.items()]}, mid)]
        if t == P.SYMBOL_BY_ID_REQ:
            out = []
            for k, (sid, digits, lot, _) in self.symbols.items():
                if sid in pl["symbolId"]:
                    out.append({"symbolId": sid, "digits": digits, "lotSize": lot, "minVolume": lot // 100,
                                "stepVolume": lot // 100, "maxVolume": lot * 100})
            return [P.msg(P.SYMBOL_BY_ID_RES, {"symbol": out}, mid)]
        if t == P.RECONCILE_REQ:
            return [P.msg(P.RECONCILE_RES, {"position": list(self.positions.values())}, mid)]
        if t == P.SUBSCRIBE_SPOTS_REQ:
            out = [P.msg(P.SUBSCRIBE_SPOTS_RES, {}, mid)]
            for k, (sid, digits, lot, px) in self.symbols.items():
                if sid in pl["symbolId"]:
                    spread = 2 if digits == 5 else 20
                    out.append(P.msg(P.SPOT_EVENT, {"symbolId": sid, "bid": int(round(px * 1e5)),
                                                    "ask": int(round(px * 1e5)) + spread}))
            return out
        if t == P.GET_TRENDBARS_REQ:
            name = next(n for n, v in self.symbols.items() if v[0] == pl["symbolId"])
            px = self.symbols[name][3]
            t0 = P.from_ms(pl["fromTimestamp"]).replace(second=0, microsecond=0)
            t1 = min(P.from_ms(pl["toTimestamp"]), now_utc())
            bars, tm = [], t0
            while tm <= t1:
                low = int(round(px * 1e5)) - 10
                bars.append({"utcTimestampInMinutes": int((tm - datetime(1970, 1, 1)).total_seconds() // 60),
                             "low": low, "deltaOpen": 5, "deltaHigh": 20, "deltaClose": 12, "volume": 7})
                tm += timedelta(minutes=1)
            return [P.msg(P.GET_TRENDBARS_RES, {"trendbar": bars}, mid)]
        if t == P.DEAL_LIST_REQ:
            return [P.msg(P.DEAL_LIST_RES, {"deal": []}, mid)]
        if t == P.NEW_ORDER_REQ:
            self.orders.append(pl)
            name = next(n for n, v in self.symbols.items() if v[0] == pl["symbolId"])
            sid, digits, lot, px = self.symbols[name]
            buy = pl["tradeSide"] == P.SIDE_BUY
            fill = px + (0.00002 if digits == 5 else 0.2) if buy else px
            sl = fill - pl["relativeStopLoss"] / 1e5 if buy else fill + pl["relativeStopLoss"] / 1e5
            tp = fill + pl["relativeTakeProfit"] / 1e5 if buy else fill - pl["relativeTakeProfit"] / 1e5
            pid = self._new_id()
            pos = {"positionId": pid, "positionStatus": P.POSITION_OPEN, "price": fill,
                   "tradeData": {"symbolId": sid, "volume": pl["volume"], "tradeSide": pl["tradeSide"],
                                 "openTimestamp": P.epoch_ms(now_utc()), "label": pl.get("label"),
                                 "comment": pl.get("comment")}}
            if not self.no_stop:
                pos["stopLoss"], pos["takeProfit"] = round(sl, digits), round(tp, digits)
            self.positions[pid] = pos
            return [P.msg(P.EXECUTION_EVENT, {"executionType": P.EXEC_ACCEPTED, "position": pos}, mid),
                    P.msg(P.EXECUTION_EVENT, {"executionType": P.EXEC_FILLED, "position": pos,
                                              "order": {"orderType": P.ORDER_TYPE_MARKET},
                                              "deal": {"positionId": pid, "executionPrice": fill,
                                                       "commission": -350, "moneyDigits": 2}}, mid)]
        if t == P.CLOSE_POSITION_REQ:
            pid = int(pl["positionId"])
            if pid not in self.positions:
                return self._err(mid, "POSITION_NOT_FOUND")
            name = next(n for n, v in self.symbols.items() if v[0] == self.positions[pid]["tradeData"]["symbolId"])
            self._close(pid, self.symbols[name][3], P.ORDER_TYPE_MARKET, mid)
            return []
        return self._err(mid, "UNSUPPORTED_IN_FAKE", str(t))
