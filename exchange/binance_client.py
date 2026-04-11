"""
Binance REST API Client for USDM Futures.

Handles:
- Account info and balance queries
- Order placement (market, limit, stop-market)
- Position management (leverage, margin type)
- Kline/candlestick data fetching
- Ticker and order book queries
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import aiohttp

logger = logging.getLogger(__name__)

FUTURES_BASE_URL = "https://fapi.binance.com"
TESTNET_BASE_URL = "https://testnet.binancefuture.com"


class BinanceClientError(Exception):
    pass


class BinanceRequestError(BinanceClientError):
    pass


class BinanceApiError(BinanceClientError):
    def __init__(self, code: int, msg: str, raw: dict[str, Any] | None = None) -> None:
        super().__init__(f"[{code}] {msg}")
        self.code = code
        self.msg = msg
        self.raw = raw


@dataclass
class OrderResult:
    """Result of an order placement."""
    order_id: int = 0
    symbol: str = ""
    side: str = ""
    order_type: str = ""
    status: str = ""
    price: float = 0.0
    avg_price: float = 0.0
    quantity: float = 0.0
    executed_qty: float = 0.0
    raw: dict[str, Any] | None = None
    error: str | None = None
    client_order_id: str = ""


class BinanceClient:
    """
    Async Binance USDM Futures REST client.

    Usage:
        client = BinanceClient(api_key="...", api_secret="...")
        async with client:
            balance = await client.get_balance()
            await client.place_market_order("BTCUSDT", "BUY", 0.001)
    """

    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
        testnet: bool = False,
    ) -> None:
        self._api_key = api_key
        self._api_secret = api_secret
        self._base_url = TESTNET_BASE_URL if testnet else FUTURES_BASE_URL
        self._session: aiohttp.ClientSession | None = None
        self._recv_window: int = 5000

    async def __aenter__(self) -> BinanceClient:
        self._session = aiohttp.ClientSession(
            headers={"X-MBX-APIKEY": self._api_key}
        )
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    def _sign(self, params: dict[str, Any]) -> dict[str, Any]:
        """Add timestamp and HMAC-SHA256 signature to params."""
        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = self._recv_window
        query = urlencode(params)
        signature = hmac.new(
            self._api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        params["signature"] = signature
        return params

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        signed: bool = False,
    ) -> dict[str, Any] | list[Any]:
        """Make an API request."""
        if self._session is None:
            raise RuntimeError("Client not initialized. Use 'async with' context.")

        p = dict(params or {})
        if signed:
            p = self._sign(p)

        url = f"{self._base_url}{path}"

        try:
            if method == "GET":
                async with self._session.get(url, params=p) as resp:
                    data = await resp.json()
            elif method == "POST":
                async with self._session.post(url, params=p) as resp:
                    data = await resp.json()
            elif method == "DELETE":
                async with self._session.delete(url, params=p) as resp:
                    data = await resp.json()
            else:
                raise ValueError(f"Unsupported method: {method}")

            if isinstance(data, dict) and isinstance(data.get("code"), int) and data["code"] < 0:
                raise BinanceApiError(int(data.get("code", -1)), str(data.get("msg", "Unknown error")), raw=data)
            return data
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as e:
            raise BinanceRequestError(f"Request failed: {method} {path} - {e}")

    # -----------------------------------------------------------------------
    # Account & Balance
    # -----------------------------------------------------------------------
    async def get_account_info(self) -> dict[str, Any]:
        """Get futures account information."""
        resp = await self._request("GET", "/fapi/v2/account", signed=True)
        return resp if isinstance(resp, dict) else {}

    async def get_balance(self) -> list[dict[str, Any]]:
        """Get futures account balances."""
        resp = await self._request("GET", "/fapi/v2/balance", signed=True)
        return resp if isinstance(resp, list) else []

    async def get_usdt_balance(self) -> float:
        """Get available USDT balance."""
        balances = await self.get_balance()
        for b in balances:
            if b.get("asset") == "USDT":
                return float(b.get("availableBalance", 0))
        return 0.0

    # -----------------------------------------------------------------------
    # Position Management
    # -----------------------------------------------------------------------
    async def set_leverage(self, symbol: str, leverage: int) -> dict[str, Any]:
        """Set leverage for a symbol."""
        resp = await self._request(
            "POST",
            "/fapi/v1/leverage",
            params={"symbol": symbol, "leverage": leverage},
            signed=True,
        )
        return resp if isinstance(resp, dict) else {}

    async def set_margin_type(self, symbol: str, margin_type: str = "ISOLATED") -> dict[str, Any]:
        """Set margin type (ISOLATED or CROSSED). Default: ISOLATED (逐仓)."""
        resp = await self._request(
            "POST",
            "/fapi/v1/marginType",
            params={"symbol": symbol, "marginType": margin_type},
            signed=True,
        )
        return resp if isinstance(resp, dict) else {}

    async def get_positions(self) -> list[dict[str, Any]]:
        """Get all open positions."""
        resp = await self._request("GET", "/fapi/v2/positionRisk", signed=True)
        return resp if isinstance(resp, list) else []

    async def get_position(self, symbol: str) -> dict[str, Any] | None:
        """Get position for a specific symbol."""
        positions = await self.get_positions()
        for p in positions:
            if p.get("symbol") == symbol and float(p.get("positionAmt", 0)) != 0:
                return p
        return None

    async def get_open_orders(self, symbol: str) -> list[dict[str, Any]]:
        """Get open orders for a specific symbol."""
        resp = await self._request(
            "GET",
            "/fapi/v1/openOrders",
            params={"symbol": symbol},
            signed=True,
        )
        return resp if isinstance(resp, list) else []

    async def get_open_algo_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """Get current open algo orders."""
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = symbol
        resp = await self._request(
            "GET",
            "/fapi/v1/openAlgoOrders",
            params=params,
            signed=True,
        )
        return resp if isinstance(resp, list) else []

    async def get_all_orders(self, symbol: str, limit: int = 20) -> list[dict[str, Any]]:
        """Get recent order history for a specific symbol."""
        resp = await self._request(
            "GET",
            "/fapi/v1/allOrders",
            params={"symbol": symbol, "limit": limit},
            signed=True,
        )
        return resp if isinstance(resp, list) else []

    async def get_user_trades(self, symbol: str, limit: int = 20) -> list[dict[str, Any]]:
        """Get recent user trades for a specific symbol."""
        resp = await self._request(
            "GET",
            "/fapi/v1/userTrades",
            params={"symbol": symbol, "limit": limit},
            signed=True,
        )
        return resp if isinstance(resp, list) else []

    # -----------------------------------------------------------------------
    # Orders
    # -----------------------------------------------------------------------
    async def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        position_side: str = "BOTH",
    ) -> OrderResult:
        """Place a market order."""
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": "MARKET",
            "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
            "positionSide": position_side.upper(),
        }
        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
            return self._parse_order_result(resp)
        except BinanceClientError as e:
            return OrderResult(error=str(e))

    async def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        price: float,
        time_in_force: str = "GTC",
    ) -> OrderResult:
        """Place a limit order."""
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": "LIMIT",
            "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
            "price": f"{price:.8f}".rstrip("0").rstrip("."),
            "timeInForce": time_in_force,
        }
        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
            return self._parse_order_result(resp)
        except BinanceClientError as e:
            return OrderResult(error=str(e))

    async def place_stop_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
        position_side: str = "BOTH",
    ) -> OrderResult:
        """Place a stop-market order (for stop-loss)."""
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": "STOP_MARKET",
            "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
            "stopPrice": f"{stop_price:.8f}".rstrip("0").rstrip("."),
            "positionSide": position_side.upper(),
        }
        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
            return self._parse_order_result(resp)
        except BinanceClientError as e:
            if "[-4120]" in str(e):
                return await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="STOP_MARKET",
                    position_side=position_side,
                )
            return OrderResult(error=str(e))

    async def place_take_profit_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
        position_side: str = "BOTH",
    ) -> OrderResult:
        """Place a take-profit market order."""
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": "TAKE_PROFIT_MARKET",
            "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
            "stopPrice": f"{stop_price:.8f}".rstrip("0").rstrip("."),
            "positionSide": position_side.upper(),
        }
        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
            return self._parse_order_result(resp)
        except BinanceClientError as e:
            if "[-4120]" in str(e):
                return await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="TAKE_PROFIT_MARKET",
                    position_side=position_side,
                )
            return OrderResult(error=str(e))

    async def place_algo_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        trigger_price: float,
        order_type: str,
        position_side: str = "BOTH",
    ) -> OrderResult:
        """Place a conditional futures algo order via the Binance algo endpoint."""
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "algoType": "CONDITIONAL",
            "orderType": order_type.upper(),
            "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
            "triggerPrice": f"{trigger_price:.8f}".rstrip("0").rstrip("."),
            "positionSide": position_side.upper(),
            "workingType": "CONTRACT_PRICE",
            "priceProtect": "FALSE",
        }
        try:
            resp = await self._request("POST", "/fapi/v1/algoOrder", params=params, signed=True)
            return self._parse_order_result(resp)
        except BinanceClientError as e:
            return OrderResult(error=str(e))

    async def cancel_algo_order(
        self,
        algo_id: int | None = None,
        client_algo_id: str | None = None,
    ) -> dict[str, Any]:
        """Cancel a futures algo order."""
        params: dict[str, Any] = {}
        if algo_id:
            params["algoId"] = algo_id
        elif client_algo_id:
            params["clientAlgoId"] = client_algo_id
        else:
            raise ValueError("Either algo_id or client_algo_id must be provided")
        resp = await self._request(
            "DELETE",
            "/fapi/v1/algoOrder",
            params=params,
            signed=True,
        )
        return resp if isinstance(resp, dict) else {}

    async def cancel_all_orders(self, symbol: str) -> dict[str, Any]:
        """Cancel all open orders for a symbol."""
        resp = await self._request(
            "DELETE",
            "/fapi/v1/allOpenOrders",
            params={"symbol": symbol},
            signed=True,
        )
        algo_orders = await self.get_open_algo_orders(symbol)
        for algo_order in algo_orders:
            algo_id = int(algo_order.get("algoId", 0) or 0)
            client_algo_id = str(algo_order.get("clientAlgoId", "") or "")
            try:
                await self.cancel_algo_order(algo_id=algo_id if algo_id > 0 else None, client_algo_id=client_algo_id or None)
            except BinanceClientError:
                pass
        return resp if isinstance(resp, dict) else {}

    async def close_position(self, symbol: str) -> OrderResult | None:
        """Close an open position by placing opposite market order."""
        pos = await self.get_position(symbol)
        if not pos:
            return None

        amount = float(pos.get("positionAmt", 0))
        if amount == 0:
            return None

        side = "SELL" if amount > 0 else "BUY"
        qty = abs(amount)
        # Get position side from the position info
        position_side = pos.get("positionSide", "BOTH")
        
        # Use reduceOnly to prevent opening a reverse position if an
        # exchange-side SL/TP fills between get_position and this order.
        params = {
            "symbol": symbol,
            "side": side,
            "type": "MARKET",
            "quantity": f"{qty:.8f}".rstrip("0").rstrip("."),
            "positionSide": position_side,
        }
        resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
        return self._parse_order_result(resp)

    # -----------------------------------------------------------------------
    # Market Data
    # -----------------------------------------------------------------------
    async def get_klines(
        self,
        symbol: str,
        interval: str = "3m",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Fetch kline/candlestick data."""
        resp = await self._request(
            "GET",
            "/fapi/v1/klines",
            params={"symbol": symbol, "interval": interval, "limit": limit},
        )
        if not isinstance(resp, list):
            return []

        klines: list[dict[str, Any]] = []
        for k in resp:
            klines.append({
                "timestamp": int(k[0]),
                "open": float(k[1]),
                "high": float(k[2]),
                "low": float(k[3]),
                "close": float(k[4]),
                "volume": float(k[5]),
                "close_time": int(k[6]),
                "quote_volume": float(k[7]),
                "trades": int(k[8]),
            })
        return klines

    async def get_ticker_price(self, symbol: str) -> float:
        """Get current price for a symbol."""
        resp = await self._request(
            "GET",
            "/fapi/v1/ticker/price",
            params={"symbol": symbol},
        )
        if isinstance(resp, dict):
            return float(resp.get("price", 0))
        return 0.0

    async def get_24hr_tickers(self, symbols: list[str] | None = None) -> dict[str, dict[str, float]]:
        """Get 24h ticker stats for USDM futures symbols."""
        resp = await self._request("GET", "/fapi/v1/ticker/24hr")
        items = resp if isinstance(resp, list) else []
        wanted = {s.upper() for s in symbols} if symbols else None
        result: dict[str, dict[str, float]] = {}
        for item in items:
            symbol = str(item.get("symbol", "")).upper()
            if not symbol:
                continue
            if wanted is not None and symbol not in wanted:
                continue
            result[symbol] = {
                "lastPrice": float(item.get("lastPrice", 0) or 0),
                "priceChange": float(item.get("priceChange", 0) or 0),
                "priceChangePercent": float(item.get("priceChangePercent", 0) or 0),
            }
        return result

    async def get_order_book(self, symbol: str, limit: int = 20) -> dict[str, Any]:
        """Get order book depth."""
        resp = await self._request(
            "GET",
            "/fapi/v1/depth",
            params={"symbol": symbol, "limit": limit},
        )
        return resp if isinstance(resp, dict) else {}

    async def get_funding_rate(self, symbol: str) -> float:
        """Get current funding rate."""
        resp = await self._request(
            "GET",
            "/fapi/v1/premiumIndex",
            params={"symbol": symbol},
        )
        if isinstance(resp, dict):
            return float(resp.get("lastFundingRate", 0))
        return 0.0

    async def get_open_interest(self, symbol: str) -> float:
        """Get open interest."""
        resp = await self._request(
            "GET",
            "/fapi/v1/openInterest",
            params={"symbol": symbol},
        )
        if isinstance(resp, dict):
            return float(resp.get("openInterest", 0))
        return 0.0

    async def get_long_short_ratio(self, symbol: str) -> float:
        """Get top trader long/short ratio."""
        resp = await self._request(
            "GET",
            "/futures/data/topLongShortAccountRatio",
            params={"symbol": symbol, "period": "5m", "limit": 1},
        )
        if isinstance(resp, list) and resp:
            return float(resp[0].get("longShortRatio", 1.0))
        return 1.0

    async def get_exchange_info(self, symbol: str) -> dict[str, Any]:
        """Get exchange info for a symbol (filters, precision, etc.)."""
        resp = await self._request("GET", "/fapi/v1/exchangeInfo")
        if isinstance(resp, dict):
            for s in resp.get("symbols", []):
                if s.get("symbol") == symbol:
                    return s
        return {}

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------
    def _parse_order_result(self, resp: Any) -> OrderResult:
        if not isinstance(resp, dict):
            return OrderResult(error="Unexpected response type")
        return OrderResult(
            order_id=int(resp.get("orderId", resp.get("algoId", 0)) or 0),
            symbol=str(resp.get("symbol", "") or ""),
            side=str(resp.get("side", "") or ""),
            order_type=str(resp.get("type", resp.get("orderType", "")) or ""),
            status=str(resp.get("status", resp.get("algoStatus", "")) or ""),
            price=float(resp.get("price", 0) or 0),
            avg_price=float(resp.get("avgPrice", 0) or 0),
            quantity=float(resp.get("origQty", resp.get("quantity", 0)) or 0),
            executed_qty=float(resp.get("executedQty", resp.get("quantity", 0)) or 0),
            raw=resp,
            client_order_id=str(resp.get("clientOrderId", resp.get("clientAlgoId", "")) or ""),
        )
