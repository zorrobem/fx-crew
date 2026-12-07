"""cTrader Open API (JSON over WebSocket) - message ids and price helpers.

Reference: https://help.ctrader.com/open-api/  (ProtoOAPayloadType / ProtoPayloadType).
The JSON endpoint is wss://demo.ctraderapi.com:5036 (demo) - every message is
{"clientMsgId": str, "payloadType": int, "payload": {...}}.

Prices in spot events, trendbars and relative stop/target distances are integers
in 1/100000 of a price unit, for every symbol (FX, JPY pairs, gold, oil).
Volumes are in 1/100 of a unit ("cents"): 0.01 lot EURUSD = 1,000 units = 100000.
"""
from __future__ import annotations

from datetime import datetime, timedelta

DEMO_URL = "wss://demo.ctraderapi.com:5036"
PRICE_SCALE = 100000

# --- common ---
ERROR_RES = 50
HEARTBEAT_EVENT = 51

# --- ProtoOAPayloadType ---
APPLICATION_AUTH_REQ = 2100
APPLICATION_AUTH_RES = 2101
ACCOUNT_AUTH_REQ = 2102
ACCOUNT_AUTH_RES = 2103
NEW_ORDER_REQ = 2106
CLOSE_POSITION_REQ = 2111
ASSET_LIST_REQ = 2112
ASSET_LIST_RES = 2113
SYMBOLS_LIST_REQ = 2114
SYMBOLS_LIST_RES = 2115
SYMBOL_BY_ID_REQ = 2116
SYMBOL_BY_ID_RES = 2117
TRADER_REQ = 2121
TRADER_RES = 2122
RECONCILE_REQ = 2124
RECONCILE_RES = 2125
EXECUTION_EVENT = 2126
SUBSCRIBE_SPOTS_REQ = 2127
SUBSCRIBE_SPOTS_RES = 2128
SPOT_EVENT = 2131
ORDER_ERROR_EVENT = 2132
DEAL_LIST_REQ = 2133
DEAL_LIST_RES = 2134
GET_TRENDBARS_REQ = 2137
GET_TRENDBARS_RES = 2138
OA_ERROR_RES = 2142
ACCOUNTS_TOKEN_INVALIDATED_EVENT = 2147
CLIENT_DISCONNECT_EVENT = 2148
GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ = 2149
GET_ACCOUNTS_BY_ACCESS_TOKEN_RES = 2150
ACCOUNT_DISCONNECT_EVENT = 2164
REFRESH_TOKEN_REQ = 2173
REFRESH_TOKEN_RES = 2174

ERROR_TYPES = {ERROR_RES, OA_ERROR_RES, ORDER_ERROR_EVENT}

# --- enums ---
ORDER_TYPE_MARKET = 1
ORDER_TYPE_STOP_LOSS_TAKE_PROFIT = 4
SIDE_BUY, SIDE_SELL = 1, 2
EXEC_ACCEPTED, EXEC_FILLED, EXEC_REPLACED, EXEC_CANCELLED, EXEC_EXPIRED, EXEC_REJECTED = 2, 3, 4, 5, 6, 7
EXEC_PARTIAL_FILL = 11
POSITION_OPEN, POSITION_CLOSED = 1, 2
PERIOD_M1 = 1


def msg(payload_type: int, payload: dict, client_msg_id: str | None = None) -> dict:
    m = {"payloadType": payload_type, "payload": payload}
    if client_msg_id:
        m["clientMsgId"] = client_msg_id
    return m


def to_price(raw) -> float:
    return int(raw) / PRICE_SCALE


def relative_distance(distance: float, digits: int) -> int:
    """Price distance -> Open API relative units, rounded to the symbol's tick (at least 1 tick)."""
    tick = 10 ** max(0, 5 - digits)
    units = int(round(abs(distance) * PRICE_SCALE / tick)) * tick
    return max(units, tick)


def decode_trendbar(tb: dict) -> tuple[datetime, float, float, float, float, float]:
    """(open_time, open, high, low, close, volume) from a ProtoOATrendbar."""
    low = int(tb.get("low", 0))
    t = datetime(1970, 1, 1) + timedelta(minutes=int(tb["utcTimestampInMinutes"]))
    return (t,
            (low + int(tb.get("deltaOpen", 0))) / PRICE_SCALE,
            (low + int(tb.get("deltaHigh", 0))) / PRICE_SCALE,
            low / PRICE_SCALE,
            (low + int(tb.get("deltaClose", 0))) / PRICE_SCALE,
            float(tb.get("volume", 0)))


def money(raw, digits) -> float:
    return int(raw or 0) / 10 ** int(digits if digits is not None else 2)


def epoch_ms(t: datetime) -> int:
    return int((t - datetime(1970, 1, 1)).total_seconds() * 1000)


def from_ms(ms) -> datetime:
    return datetime(1970, 1, 1) + timedelta(milliseconds=int(ms))
