"""
Binance WebSocket Client for real-time kline streaming.

Subscribes to 3-minute kline streams for multiple symbols simultaneously.
Provides callbacks for new kline data to feed into the physics engine.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import time
from typing import Any, Callable, Coroutine
from urllib.parse import urlparse

import websockets

logger = logging.getLogger(__name__)

FUTURES_WS_URL = "wss://fstream.binance.com"
TESTNET_WS_URL = "wss://stream.binancefuture.com"


def _env_float(name: str, default: float) -> float:
    try:
        raw = str(os.environ.get(name, "") or "").strip()
        if not raw:
            return float(default)
        return float(raw)
    except Exception:
        return float(default)


def _env_int(name: str, default: int) -> int:
    try:
        raw = str(os.environ.get(name, "") or "").strip()
        if not raw:
            return int(default)
        return int(float(raw))
    except Exception:
        return int(default)


def _proxy_url() -> str:
    return str(os.environ.get("HTTPS_PROXY", "") or os.environ.get("HTTP_PROXY", "") or "").strip()


def _ws_ping_settings() -> tuple[float | None, float | None]:
    """Return (ping_interval, ping_timeout) tuned for proxy vs direct."""
    ping_interval = _env_float("WS_PING_INTERVAL", 0.0)
    ping_timeout = _env_float("WS_PING_TIMEOUT", 0.0)
    if ping_interval <= 0:
        ping_interval = 30.0 if _proxy_url() else 20.0
    if ping_timeout <= 0:
        ping_timeout = 60.0 if _proxy_url() else 20.0
    return float(ping_interval), float(ping_timeout)


def _chunk_symbols(symbols: list[str], chunk_size: int) -> list[list[str]]:
    size = max(1, int(chunk_size))
    return [symbols[i : i + size] for i in range(0, len(symbols), size)]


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
        connection_id: int = 0,
    ) -> None:
        self._symbols = [s.lower() for s in symbols]
        self._interval = interval
        self._ws_url = TESTNET_WS_URL if testnet else FUTURES_WS_URL
        self._on_kline = on_kline
        self._on_reconnect = on_reconnect
        self._connection_id = int(connection_id)
        self._ws: Any = None
        self._running = False
        self._reconnect_delay = 1.0
        self._max_reconnect_delay = 60.0
        self._has_connected_before = False

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def symbol_count(self) -> int:
        return len(self._symbols)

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
                    "WebSocket#%d error: %s. Reconnecting in %.1fs...",
                    self._connection_id,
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
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    def _build_connect_kwargs(self) -> dict[str, Any]:
        ping_interval, ping_timeout = _ws_ping_settings()
        kwargs: dict[str, Any] = {
            "ping_interval": ping_interval,
            "ping_timeout": ping_timeout,
            "close_timeout": 10,
        }
        proxy_url = _proxy_url()
        if not proxy_url:
            return kwargs
        try:
            connect_sig = inspect.signature(websockets.connect)
        except Exception:
            return kwargs
        params = connect_sig.parameters
        if "proxy" in params:
            kwargs["proxy"] = proxy_url
            return kwargs
        pu = urlparse(proxy_url)
        proxy_host = str(pu.hostname or "").strip()
        proxy_port = int(pu.port or 0) or (443 if (pu.scheme or "").lower() == "https" else 80)
        if proxy_host and "http_proxy_host" in params:
            kwargs["http_proxy_host"] = proxy_host
            kwargs["http_proxy_port"] = proxy_port
            if pu.username and "http_proxy_auth" in params:
                kwargs["http_proxy_auth"] = (str(pu.username or ""), str(pu.password or ""))
        return kwargs

    async def _connect_and_listen(self) -> None:
        """Connect to WebSocket and subscribe to streams."""
        streams = [f"{s}@kline_{self._interval}" for s in self._symbols]
        stream_path = "/".join(streams)
        url = f"{self._ws_url}/stream?streams={stream_path}"

        logger.info(
            "WebSocket#%d connecting: %d streams (ping=%.0fs/%.0fs)",
            self._connection_id,
            len(streams),
            *_ws_ping_settings(),
        )
        kwargs = self._build_connect_kwargs()
        try:
            async with websockets.connect(url, **kwargs) as ws:
                await self._listen_on_ws(ws)
        except TypeError:
            ping_interval, ping_timeout = _ws_ping_settings()
            async with websockets.connect(
                url,
                ping_interval=ping_interval,
                ping_timeout=ping_timeout,
            ) as ws:
                await self._listen_on_ws(ws)

    async def _listen_on_ws(self, ws: Any) -> None:
        self._ws = ws
        self._reconnect_delay = 1.0
        logger.info(
            "WebSocket#%d connected (%d symbols), listening for klines...",
            self._connection_id,
            len(self._symbols),
        )
        if self._has_connected_before and self._on_reconnect:
            try:
                logger.info("WebSocket#%d reconnected, triggering callback...", self._connection_id)
                await self._on_reconnect()
            except Exception as e:
                logger.error("WebSocket#%d on_reconnect callback failed: %s", self._connection_id, e)
        self._has_connected_before = True

        try:
            async for message in ws:
                if not self._running:
                    break
                try:
                    data = json.loads(message)
                    await self._handle_message(data)
                except json.JSONDecodeError:
                    logger.warning("WebSocket#%d failed to parse message: %s", self._connection_id, message[:100])
                except Exception as e:
                    logger.error("WebSocket#%d error handling message: %s", self._connection_id, e)
        except Exception as e:
            logger.error("WebSocket#%d connection error: %s", self._connection_id, e)
            raise

    async def _handle_message(self, data: dict[str, Any]) -> None:
        """Parse and dispatch a kline message."""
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

    Splits symbols across several connections to avoid proxy/stream limits.
    """

    def __init__(
        self,
        symbols: list[str],
        interval: str = "3m",
        testnet: bool = False,
    ) -> None:
        self._symbols = [str(s).upper() for s in symbols]
        self._interval = interval
        self._testnet = testnet
        self._callbacks: dict[str, Callable[[str, dict[str, Any]], Coroutine[Any, Any, None]]] = {}
        self._on_reconnect: Callable[[], Coroutine[Any, Any, None]] | None = None
        self._ws_instances: list[BinanceWebSocket] = []
        self._reconnect_lock = asyncio.Lock()
        self._last_reconnect_cb_ts: float = 0.0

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

    async def _debounced_reconnect(self) -> None:
        """Debounce reconnect callbacks when multiple WS shards reconnect."""
        if not self._on_reconnect:
            return
        debounce_s = _env_float("WS_RECONNECT_DEBOUNCE_S", 5.0)
        now = time.time()
        async with self._reconnect_lock:
            if now - self._last_reconnect_cb_ts < debounce_s:
                return
            self._last_reconnect_cb_ts = now
        try:
            await self._on_reconnect()
        except Exception as e:
            logger.error("MultiStreamManager reconnect callback failed: %s", e)

    async def start(self) -> None:
        """Start combined WebSocket streams (split across multiple connections)."""
        chunk_size = _env_int("WS_MAX_STREAMS_PER_CONN", 8)
        chunks = _chunk_symbols(self._symbols, chunk_size)
        logger.info(
            "MultiStreamManager starting %d WS connection(s) for %d symbols (chunk=%d)",
            len(chunks),
            len(self._symbols),
            chunk_size,
        )
        self._ws_instances = []
        tasks: list[asyncio.Task] = []
        for idx, chunk in enumerate(chunks):
            ws = BinanceWebSocket(
                symbols=chunk,
                interval=self._interval,
                testnet=self._testnet,
                on_kline=self._dispatch_kline,
                on_reconnect=self._debounced_reconnect,
                connection_id=idx,
            )
            self._ws_instances.append(ws)
            tasks.append(asyncio.create_task(ws.start(), name=f"binance-ws-{idx}"))
        await asyncio.gather(*tasks)

    async def stop(self) -> None:
        """Stop all WebSocket streams."""
        for ws in self._ws_instances:
            try:
                await ws.stop()
            except Exception:
                pass
        self._ws_instances = []
