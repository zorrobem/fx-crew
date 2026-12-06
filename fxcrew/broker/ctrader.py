"""cTrader Open API broker - NOT YET IMPLEMENTED (waiting for API app approval).

Plan once the owner's Open API application is approved:
1. Credentials (client id/secret, access token, demo account id) are stored as
   environment network secrets - never in this repo or in chat.
2. Connect ONLY to the demo endpoint (demo.ctraderapi.com:5035) unless the
   owner has deliberately enabled live mode (see config/risk.toml and
   FXCREW_ALLOW_LIVE). This class refuses a live account id while demo-only.
3. Messages: ProtoOAApplicationAuthReq -> ProtoOAAccountAuthReq ->
   ProtoOASymbolsListReq (map IC Markets symbol ids; read live contract specs,
   min volume and step and prefer them over config/instruments.toml) ->
   ProtoOAGetTrendbarsReq (1m history) / ProtoOASubscribeSpotsReq ->
   ProtoOANewOrderReq (MARKET with stopLoss/takeProfit attached, so protection
   lives at the broker even if this program crashes) ->
   ProtoOAExecutionEvent for fills and closes -> ProtoOAClosePositionReq.
4. Library: the official `ctrader-open-api` Python package.
"""
from __future__ import annotations

from .base import Broker

DEMO_HOST = "demo.ctraderapi.com"
DEMO_PORT = 5035


class CTraderBroker(Broker):
    def __init__(self, *_, **__):
        raise NotImplementedError(
            "cTrader connection is not built yet: it needs the approved Open API app "
            "and a demo account. Use the paper broker until then."
        )
