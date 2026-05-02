"""
Binance WebSocket Client for real-time kline streaming.

Subscribes to 3-minute kline streams for multiple symbols simultaneously.
Provides callbacks for new kline data to feed into the physics engine.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Coroutine

import websockets

logger = logging.getLogger(__name__)

FUTURES_WS_URL = "wss://fstream.binance.com"
TESTNET_WS_URL = "wss://stream.binancefuture.com"


class BinanceWebSocket:
    """
    Async WebSocket client for Binance Futures kline streams.

    Subscribes to multiple symbol kline streams and dispatches
    bar data to registered callbacks.
    """

    def __init__(
        self,
        symbols: list[str],
        interval: str = "3m",
        testnet: bool = False,
        on_kline: Callable[[str, dict[str, Any]], Coroutine[Any, Any, None]] | None = None,
        on_reconnect: Callable[[], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        self._symbols = [s.lower() for s in symbols]
        self._interval = interval
        self._ws_url = TESTNET_WS_URL if testnet else FUTURES_WS_URL
        self._on_kline = on_kline
        self._on_reconnect = on_reconnect
        self._ws: Any = None
        self._running = False
        self._reconnect_delay = 1.0
        self._max_reconnect_delay = 60.0
        self._has_connected_before = False

    @property
    def is_running(self) -> bool:
        return self._running

    async def start(self) -> None:
        """Start the WebSocket connection and listen for kline data."""
        self._running = True
        while self._running:
            try:
                await self._connect_and_listen()
            except Exception as e:
                if not self._running:
                    break
                logger.error(
                    "WebSocket error: %s. Reconnecting in %.1fs...",
                    e,
                    self._reconnect_delay,
                )
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, self._max_reconnect_delay
                )

    async def stop(self) -> None:
        """Stop the WebSocket connection."""
        self._running = False
        if self._ws:
            await self._ws.close()
            self._ws = None

    async def _connect_and_listen(self) -> None:
        """Connect to WebSocket and subscribe to streams."""
        # Build combined stream URL
        streams = [f"{s}@kline_{self._interval}" for s in self._symbols]
        stream_path = "/".join(streams)
        url = f"{self._ws_url}/stream?streams={stream_path}"

        logger.info("Connecting to WebSocket: %d streams", len(streams))

        async with websockets.connect(url, ping_interval=20, ping_timeout=10) as ws:
            self._ws = ws
            self._reconnect_delay = 1.0  # Reset on successful connect
            logger.info("WebSocket connected, listening for klines...")
            if self._has_connected_before and self._on_reconnect:
                try:
                    logger.info("WebSocket reconnected, triggering on_reconnect callback...")
                    await self._on_reconnect()
                except Exception as e:
                    logger.error("on_reconnect callback failed: %s", e)
            self._has_connected_before = True

            try:
                async for message in ws:
                    if not self._running:
                        break
                    try:
                        data = json.loads(message)
                        await self._handle_message(data)
                    except json.JSONDecodeError:
                        logger.warning("Failed to parse WS message: %s", message[:100])
                    except Exception as e:
                        logger.error("Error handling WS message: %s", e)
            except Exception as e:
                logger.error("WebSocket connection error: %s", e)
                # Do not stop the main loop here; let start() handle reconnection.
                # Only stop when stop() is called.
                raise

    async def _handle_message(self, data: dict[str, Any]) -> None:
        """Parse and dispatch a kline message."""
        # Combined streams wrap the payload: {"stream":"...","data":{...}}
        if "data" in data:
            data = data["data"]

        event_type = data.get("e")
        if event_type != "kline":
            return

        kline_data = data.get("k", {})
        symbol = kline_data.get("s", "").upper()
        is_closed = kline_data.get("x", False)

        bar = {
            "timestamp": int(kline_data.get("t", 0)),
            "close_time": int(kline_data.get("T", 0) or 0),
            "open": float(kline_data.get("o", 0)),
            "high": float(kline_data.get("h", 0)),
            "low": float(kline_data.get("l", 0)),
            "close": float(kline_data.get("c", 0)),
            "volume": float(kline_data.get("v", 0)),
            "quote_volume": float(kline_data.get("q", 0)),
            "trades": int(kline_data.get("n", 0)),
            "is_closed": is_closed,
        }

        if self._on_kline:
            await self._on_kline(symbol, bar)


class MultiStreamManager:
    """
    Manages multiple WebSocket streams with automatic reconnection.

    Each symbol gets its own kline callback for independent processing.
    """

    def __init__(
        self,
        symbols: list[str],
        interval: str = "3m",
        testnet: bool = False,
    ) -> None:
        self._symbols = symbols
        self._interval = interval
        self._testnet = testnet
        self._callbacks: dict[str, Callable[[str, dict[str, Any]], Coroutine[Any, Any, None]]] = {}
        self._on_reconnect: Callable[[], Coroutine[Any, Any, None]] | None = None
        self._ws: BinanceWebSocket | None = None

    def register_callback(
        self,
        symbol: str,
        callback: Callable[[str, dict[str, Any]], Coroutine[Any, Any, None]],
    ) -> None:
        """Register a kline callback for a specific symbol."""
        self._callbacks[symbol.upper()] = callback

    def register_reconnect_callback(
        self,
        callback: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        """Register a reconnect callback invoked after WS reconnects."""
        self._on_reconnect = callback

    async def _dispatch_kline(self, symbol: str, bar: dict[str, Any]) -> None:
        """Route kline data to the appropriate symbol callback."""
        sym = symbol.upper()
        cb = self._callbacks.get(sym)
        if cb:
            await cb(sym, bar)

    async def start(self) -> None:
        """Start the combined WebSocket stream."""
        self._ws = BinanceWebSocket(
            symbols=self._symbols,
            interval=self._interval,
            testnet=self._testnet,
            on_kline=self._dispatch_kline,
            on_reconnect=self._on_reconnect,
        )
        await self._ws.start()

    async def stop(self) -> None:
        """Stop the WebSocket stream."""
        if self._ws:
            await self._ws.stop()
