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
import os
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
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
        self._recv_window: int = 10_000
        self._time_offset_ms: int = 0
        self._symbol_info_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    async def __aenter__(self) -> BinanceClient:
        def _t(name: str, default: int) -> int:
            try:
                raw = str(os.environ.get(name, "") or "").strip()
                return max(5, int(float(raw or default)))
            except Exception:
                return default

        timeout = aiohttp.ClientTimeout(
            total=_t("BINANCE_HTTP_TIMEOUT_TOTAL", 60),
            connect=_t("BINANCE_HTTP_TIMEOUT_CONNECT", 20),
            sock_read=_t("BINANCE_HTTP_TIMEOUT_SOCK_READ", 50),
        )
        trust_env_raw = str(os.environ.get("BINANCE_TRUST_ENV", "") or "").strip()
        if trust_env_raw:
            trust_env = trust_env_raw.lower() in {"1", "true", "yes", "y", "on"}
        else:
            trust_env = bool(os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY"))
        self._session = aiohttp.ClientSession(
            headers={"X-MBX-APIKEY": self._api_key},
            trust_env=trust_env,
            timeout=timeout,
        )
        try:
            await self.sync_time()
        except Exception as e:
            logger.warning("[TimeSync] Failed to sync server time: %s", e)
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    def _sign(self, params: dict[str, Any]) -> dict[str, Any]:
        """Add timestamp and HMAC-SHA256 signature to params."""
        params["timestamp"] = int(time.time() * 1000) + int(self._time_offset_ms or 0)
        params["recvWindow"] = self._recv_window
        query = urlencode(params)
        signature = hmac.new(
            self._api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        params["signature"] = signature
        return params

    async def sync_time(self) -> None:
        """Synchronize local time offset (ms) vs Binance server time.

        Binance rejects signed requests when the timestamp drifts too far.
        We keep an offset and apply it to all signed requests.
        """
        if self._session is None:
            raise RuntimeError("Client not initialized. Use 'async with' context.")

        url = f"{self._base_url}/fapi/v1/time"
        async with self._session.get(url) as resp:
            status = int(resp.status)
            data: Any
            try:
                data = await resp.json()
            except json.JSONDecodeError:
                text = await resp.text()
                raise BinanceRequestError(f"Time sync failed: HTTP {status} - Non-JSON response: {text[:200]}")
        if status >= 400:
            raise BinanceRequestError(f"Time sync failed: HTTP {status} - {data}")
        if not isinstance(data, dict) or "serverTime" not in data:
            raise BinanceRequestError(f"Time sync failed: unexpected response: {data}")

        server_time_ms = int(data["serverTime"])
        local_time_ms = int(time.time() * 1000)
        self._time_offset_ms = int(server_time_ms - local_time_ms)
        logger.info("[TimeSync] server_offset_ms=%d recvWindow=%d", self._time_offset_ms, self._recv_window)

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        signed: bool = False,
        _retried_after_sync: bool = False,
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
                req = self._session.get(url, params=p)
            elif method == "POST":
                req = self._session.post(url, params=p)
            elif method == "DELETE":
                req = self._session.delete(url, params=p)
            else:
                raise ValueError(f"Unsupported method: {method}")

            async with req as resp:
                status = int(resp.status)
                try:
                    data: Any = await resp.json()
                except json.JSONDecodeError:
                    text = await resp.text()
                    raise BinanceRequestError(
                        f"Request failed: {method} {path} HTTP {status} - Non-JSON response: {text[:300]}"
                    )

            if isinstance(data, dict) and isinstance(data.get("code"), int) and int(data["code"]) < 0:
                code = int(data.get("code", -1))
                if signed and code == -1021 and not _retried_after_sync:
                    logger.warning("[TimeSync] Detected Binance timestamp drift on %s %s, resyncing and retrying once", method, path)
                    await self.sync_time()
                    return await self._request(method, path, params=params, signed=signed, _retried_after_sync=True)
                raise BinanceApiError(code, str(data.get("msg", "Unknown error")), raw=data)
            if status >= 400:
                raise BinanceRequestError(f"Request failed: {method} {path} HTTP {status} - {data}")
            return data
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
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

    async def set_position_mode(self, *, hedge_mode: bool = True) -> dict[str, Any]:
        """Set futures position mode.

        hedge_mode=True => dualSidePosition=true (Hedge Mode)
        hedge_mode=False => dualSidePosition=false (One-way Mode)
        """
        resp = await self._request(
            "POST",
            "/fapi/v1/positionSide/dual",
            params={"dualSidePosition": "true" if hedge_mode else "false"},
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
        reduce_only: bool = False,
        client_order_id: str = "",
    ) -> OrderResult:
        """Place a market order."""
        qty_s, _, _ = await self._format_qty_price(symbol, quantity=quantity)
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": "MARKET",
            "quantity": qty_s,
            "positionSide": position_side.upper(),
        }
        if str(client_order_id or "").strip():
            params["newClientOrderId"] = str(client_order_id).strip()
        if reduce_only:
            params["reduceOnly"] = "true"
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
        client_order_id: str = "",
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
        if str(client_order_id or "").strip():
            params["newClientOrderId"] = str(client_order_id).strip()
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
        client_order_id: str = "",
    ) -> OrderResult:
        """Place a stop-market order (for stop-loss)."""
        try:
            if float(stop_price or 0.0) <= 0.0:
                return OrderResult(error="stop_price required")
        except Exception:
            return OrderResult(error="stop_price required")
        qty_s, _, stop_s = await self._format_qty_price(
            symbol,
            quantity=quantity,
            trigger_price=stop_price,
        )
        params = {
            "symbol": symbol,
            "side": side.upper(),
            "type": "STOP_MARKET",
            "quantity": qty_s,
            "stopPrice": stop_s,
            "positionSide": position_side.upper(),
        }
        if str(client_order_id or "").strip():
            params["newClientOrderId"] = str(client_order_id).strip()
        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
            result = self._parse_order_result(resp)
            verified = await self._verify_stop_order_exists(
                symbol=symbol,
                side=side,
                position_side=position_side,
                stop_price=float(stop_price),
                order_id=result.order_id,
                client_order_id=result.client_order_id,
            )
            if not verified:
                return OrderResult(error=f"STOP_MARKET verification failed: order not found on exchange after placement (symbol={symbol} side={side} stop={stop_s})")
            return result
        except BinanceClientError as e:
            if "[-4120]" in str(e) or "code': -4120" in str(e) or "\"code\": -4120" in str(e):
                result = await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="STOP_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
                )
                if result.error:
                    return result
                verified = await self._verify_stop_order_exists(
                    symbol=symbol,
                    side=side,
                    position_side=position_side,
                    stop_price=float(stop_price),
                    order_id=result.order_id,
                    client_order_id=result.client_order_id,
                )
                if not verified:
                    return OrderResult(error=f"STOP_MARKET algo verification failed: order not found on exchange after placement (symbol={symbol} side={side} stop={stop_s})")
                return result
            if "[-1102]" in str(e) or "code': -1102" in str(e) or "\"code\": -1102" in str(e):
                result = await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="STOP_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
                )
                if result.error:
                    return result
                verified = await self._verify_stop_order_exists(
                    symbol=symbol,
                    side=side,
                    position_side=position_side,
                    stop_price=float(stop_price),
                    order_id=result.order_id,
                    client_order_id=result.client_order_id,
                )
                if not verified:
                    return OrderResult(error=f"STOP_MARKET algo verification failed: order not found on exchange after placement (symbol={symbol} side={side} stop={stop_s})")
                return result
            if "[-1106]" in str(e) or "code': -1106" in str(e) or "\"code\": -1106" in str(e):
                result = await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="STOP_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
                )
                if result.error:
                    return result
                verified = await self._verify_stop_order_exists(
                    symbol=symbol,
                    side=side,
                    position_side=position_side,
                    stop_price=float(stop_price),
                    order_id=result.order_id,
                    client_order_id=result.client_order_id,
                )
                if not verified:
                    return OrderResult(error=f"STOP_MARKET algo verification failed: order not found on exchange after placement (symbol={symbol} side={side} stop={stop_s})")
                return result
            if "[-1111]" in str(e) or "code': -1111" in str(e) or "\"code\": -1111" in str(e):
                result = await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="STOP_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
                )
                if result.error:
                    return result
                verified = await self._verify_stop_order_exists(
                    symbol=symbol,
                    side=side,
                    position_side=position_side,
                    stop_price=float(stop_price),
                    order_id=result.order_id,
                    client_order_id=result.client_order_id,
                )
                if not verified:
                    return OrderResult(error=f"STOP_MARKET algo verification failed: order not found on exchange after placement (symbol={symbol} side={side} stop={stop_s})")
                return result
            return OrderResult(error=str(e))

    async def _verify_stop_order_exists(
        self,
        *,
        symbol: str,
        side: str,
        position_side: str,
        stop_price: float,
        order_id: int = 0,
        client_order_id: str = "",
        max_attempts: int = 3,
    ) -> bool:
        side_upper = str(side or "").upper()
        pos_side_upper = str(position_side or "").upper()
        for attempt in range(max_attempts):
            try:
                open_orders = await self.get_open_orders(symbol)
            except Exception:
                open_orders = []
            try:
                open_algo_orders = await self.get_open_algo_orders(symbol)
            except Exception:
                open_algo_orders = []

            all_open = []
            all_open.extend(open_orders if isinstance(open_orders, list) else [])
            all_open.extend(open_algo_orders if isinstance(open_algo_orders, list) else [])

            for order in all_open:
                order_type = str(order.get("type", order.get("orderType", "")) or "").upper()
                if order_type != "STOP_MARKET":
                    continue
                oid = int(order.get("orderId", order.get("algoId", 0)) or 0)
                coid = str(order.get("clientOrderId", order.get("clientAlgoId", "")) or "")
                if order_id > 0 and oid == order_id:
                    return True
                if client_order_id and coid and coid == client_order_id:
                    return True
                order_side = str(order.get("side", "") or "").upper()
                order_pos_side = str(order.get("positionSide", "") or "").upper()
                order_stop = float(order.get("stopPrice", order.get("triggerPrice", 0.0)) or 0.0)
                if order_side == side_upper and order_pos_side == pos_side_upper and abs(order_stop - float(stop_price)) <= max(1e-8, abs(float(stop_price)) * 0.002):
                    return True

            if attempt < max_attempts - 1:
                await asyncio.sleep(0.35 * (attempt + 1))
        return False

    async def place_take_profit_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
        position_side: str = "BOTH",
        client_order_id: str = "",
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
        if str(client_order_id or "").strip():
            params["newClientOrderId"] = str(client_order_id).strip()
        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
            return self._parse_order_result(resp)
        except BinanceClientError as e:
            if "[-4120]" in str(e) or "code': -4120" in str(e) or "\"code\": -4120" in str(e):
                return await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="TAKE_PROFIT_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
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
        client_algo_id: str = "",
    ) -> OrderResult:
        """Place a conditional futures algo order via the Binance algo endpoint."""
        qty_s, _, trig_s = await self._format_qty_price(
            symbol,
            quantity=quantity,
            trigger_price=trigger_price,
        )
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side.upper(),
            "algoType": "CONDITIONAL",
            "type": order_type.upper(),
            "timeInForce": "GTC",
            "quantity": qty_s,
            "triggerPrice": trig_s,
            "positionSide": position_side.upper(),
            "workingType": "CONTRACT_PRICE",
            "priceProtect": "FALSE",
        }
        if str(client_algo_id or "").strip():
            params["clientAlgoId"] = str(client_algo_id).strip()
        try:
            resp = await self._request("POST", "/fapi/v1/algoOrder", params=params, signed=True)
            return self._parse_order_result(resp)
        except BinanceClientError as e:
            return OrderResult(error=str(e))

    async def cancel_algo_order(
        self,
        symbol: str,
        algo_id: int | None = None,
        client_algo_id: str | None = None,
    ) -> dict[str, Any]:
        """Cancel a futures algo order."""
        params: dict[str, Any] = {"symbol": symbol}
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

    async def cancel_order(
        self,
        symbol: str,
        *,
        order_id: int | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"symbol": symbol}
        if order_id:
            params["orderId"] = int(order_id)
        elif client_order_id:
            params["origClientOrderId"] = str(client_order_id)
        else:
            raise ValueError("Either order_id or client_order_id must be provided")
        resp = await self._request(
            "DELETE",
            "/fapi/v1/order",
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
                await self.cancel_algo_order(
                    symbol=symbol,
                    algo_id=algo_id if algo_id > 0 else None,
                    client_algo_id=client_algo_id or None,
                )
            except BinanceClientError as e:
                logger.warning(
                    "[%s] Failed to cancel algo order algoId=%s clientAlgoId=%s: %s",
                    symbol,
                    algo_id,
                    client_algo_id,
                    e,
                )
            except Exception as e:
                logger.warning(
                    "[%s] Unexpected error cancelling algo order algoId=%s clientAlgoId=%s: %s",
                    symbol,
                    algo_id,
                    client_algo_id,
                    e,
                )
        return resp if isinstance(resp, dict) else {}

    async def close_position(self, symbol: str, *, client_order_id: str = "") -> OrderResult | None:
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
        qty_s, _, _ = await self._format_qty_price(symbol, quantity=qty)
        
        # Use reduceOnly to prevent opening a reverse position if an
        # exchange-side SL/TP fills between get_position and this order.
        params = {
            "symbol": symbol,
            "side": side,
            "type": "MARKET",
            "quantity": qty_s,
            "positionSide": position_side,
        }
        if str(client_order_id or "").strip():
            params["newClientOrderId"] = str(client_order_id).strip()
        if str(position_side).upper() == "BOTH":
            params["reduceOnly"] = "true"
        resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
        return self._parse_order_result(resp)

    async def reduce_position(self, symbol: str, reduce_ratio: float, *, client_order_id: str = "") -> OrderResult | None:
        pos = await self.get_position(symbol)
        if not pos:
            return None
        amount = float(pos.get("positionAmt", 0) or 0.0)
        if abs(amount) <= 1e-12:
            return None
        reduce_ratio = max(0.0, min(1.0, float(reduce_ratio or 0.0)))
        if reduce_ratio <= 0:
            return None
        qty = abs(amount) * reduce_ratio
        side = "SELL" if amount > 0 else "BUY"
        position_side = str(pos.get("positionSide", "BOTH") or "BOTH").upper()
        return await self.place_market_order(
            symbol=symbol,
            side=side,
            quantity=qty,
            position_side=position_side,
            reduce_only=(position_side == "BOTH"),
            client_order_id=str(client_order_id or "").strip(),
        )

    async def close_all_positions(
        self,
        symbols: list[str] | None = None,
        max_rounds: int = 3,
    ) -> list[OrderResult]:
        """Close all open positions (hedge-aware) via reduce-only market orders."""
        results: list[OrderResult] = []
        target = set(symbols or [])

        for _ in range(max_rounds):
            positions = await self.get_positions()
            open_positions = []
            for p in positions:
                sym = str(p.get("symbol", "") or "")
                if target and sym not in target:
                    continue
                amt = float(p.get("positionAmt", 0) or 0)
                if abs(amt) <= 1e-12:
                    continue
                open_positions.append(p)

            if not open_positions:
                return results

            for p in open_positions:
                sym = str(p.get("symbol", "") or "")
                amt = float(p.get("positionAmt", 0) or 0)
                side = "SELL" if amt > 0 else "BUY"
                qty = abs(amt)
                position_side = str(p.get("positionSide", "BOTH") or "BOTH").upper()
                order = await self.place_market_order(
                    symbol=sym,
                    side=side,
                    quantity=qty,
                    position_side=position_side,
                    reduce_only=(position_side == "BOTH"),
                )
                results.append(order)

        return results

    # -----------------------------------------------------------------------
    # Market Data
    # -----------------------------------------------------------------------
    async def get_klines(
        self,
        symbol: str,
        interval: str = "3m",
        limit: int = 500,
        startTime: int | None = None,
        endTime: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch kline/candlestick data."""
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if startTime:
            params["startTime"] = startTime
        if endTime:
            params["endTime"] = endTime
        resp = await self._request(
            "GET",
            "/fapi/v1/klines",
            params=params,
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
    async def _get_symbol_info_cached(self, symbol: str) -> dict[str, Any]:
        now = time.time()
        cached = self._symbol_info_cache.get(symbol)
        if cached:
            ts, info = cached
            if now - ts < 3600 and isinstance(info, dict) and info:
                return info
        info = await self.get_exchange_info(symbol)
        if isinstance(info, dict) and info:
            self._symbol_info_cache[symbol] = (now, info)
        return info if isinstance(info, dict) else {}

    @staticmethod
    def _dec_to_str(x: Decimal) -> str:
        s = format(x, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s if s else "0"

    @staticmethod
    def _step_round_down(value: float, step: str) -> float:
        try:
            s = Decimal(str(step))
            if s <= 0:
                return float(value)
            d = Decimal(str(value))
            q = (d / s).to_integral_value(rounding=ROUND_DOWN) * s
            return float(q)
        except Exception:
            return float(value)

    async def _format_qty_price(
        self,
        symbol: str,
        *,
        quantity: float,
        price: float | None = None,
        trigger_price: float | None = None,
    ) -> tuple[str, str | None, str | None]:
        info = await self._get_symbol_info_cached(symbol)
        filters = info.get("filters", []) if isinstance(info, dict) else []
        tick_size = None
        step_size = None
        for f in filters:
            if not isinstance(f, dict):
                continue
            if f.get("filterType") == "PRICE_FILTER":
                tick_size = f.get("tickSize")
            elif f.get("filterType") == "LOT_SIZE":
                step_size = f.get("stepSize")

        q = quantity
        if step_size:
            q = self._step_round_down(q, str(step_size))
        qty_s = self._dec_to_str(Decimal(str(q)))

        price_s = None
        if price is not None:
            p = float(price)
            if tick_size:
                p = self._step_round_down(p, str(tick_size))
            price_s = self._dec_to_str(Decimal(str(p)))

        trigger_s = None
        if trigger_price is not None:
            tp = float(trigger_price)
            if tick_size:
                tp = self._step_round_down(tp, str(tick_size))
            trigger_s = self._dec_to_str(Decimal(str(tp)))

        return qty_s, price_s, trigger_s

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
