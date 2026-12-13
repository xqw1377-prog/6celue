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
import random
import re
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Any
from urllib.parse import urlencode

import aiohttp

from exchange.kline_parse import parse_usdm_rest_kline

logger = logging.getLogger(__name__)

FUTURES_BASE_URL = "https://fapi.binance.com"
TESTNET_BASE_URL = "https://testnet.binancefuture.com"
DEMO_BASE_URL = "https://demo-fapi.binance.com"
FUTURES_BASE_URL_CANDIDATES = [
    "https://fapi.binance.com",
    "https://fapi1.binance.com",
    "https://fapi2.binance.com",
    "https://fapi3.binance.com",
    "https://fapi4.binance.com",
]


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


class PositionModeUnknown(BinanceClientError):
    """dualSidePosition has not been read; do not guess BOTH."""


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


def compensated_offset_ms(*, t0_ms: float, t1_ms: float, server_ms: float) -> tuple[int, float]:
    """NTP midpoint: offset = server − (t0+t1)/2, rtt = t1−t0."""
    rtt = max(0.0, float(t1_ms) - float(t0_ms))
    mid = (float(t0_ms) + float(t1_ms)) / 2.0
    return int(round(float(server_ms) - mid)), rtt


def _close_only_side_params(position_side: str) -> dict[str, str]:
    """Hedge closes by positionSide. One-way (BOTH) must set reduceOnly or a stop can open the other way."""
    side = str(position_side or "BOTH").upper()
    if side in {"LONG", "SHORT"}:
        return {"positionSide": side}
    return {"positionSide": "BOTH", "reduceOnly": "true"}


class BinanceClient:
    """
    Async Binance USDM Futures REST client.

    Usage:
        client = BinanceClient(api_key="...", api_secret="...")
        async with client:
            balance = await client.get_balance()
            await client.place_market_order("BTCUSDT", "BUY", 0.001)
    """

    _shared_time_offset_ms: int = 0
    _shared_time_sync_monotonic: float = 0.0
    _shared_last_rtt_ms: float = 0.0
    _shared_time_sync_ok: bool = False
    _clock_skew_blocks_open: bool = False
    _shared_rate_limit_until_s: float = 0.0
    _shared_rate_limit_reason: str = ""

    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
        testnet: bool = False,
        demo: bool = False,
    ) -> None:
        self._api_key = api_key
        self._api_secret = api_secret
        self._testnet = bool(testnet)
        self._demo = bool(demo)
        # None = unknown until get/ensure_position_mode; True=hedge, False=one-way
        self._hedge_mode: bool | None = None
        if demo:
            self._base_url = DEMO_BASE_URL
        elif testnet:
            self._base_url = TESTNET_BASE_URL
        else:
            self._base_url = FUTURES_BASE_URL
        self._session: aiohttp.ClientSession | None = None
        try:
            self._recv_window = max(5000, int(float(os.environ.get("BINANCE_RECV_WINDOW", "20000") or 20000)))
        except Exception:
            self._recv_window = 20_000
        self._time_offset_ms: int = int(BinanceClient._shared_time_offset_ms or 0)
        self._symbol_info_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        try:
            self._max_concurrency = max(1, int(float(os.environ.get("BINANCE_MAX_CONCURRENCY", "3") or 3)))
        except Exception:
            self._max_concurrency = 3
        try:
            self._min_interval_ms = max(0, int(float(os.environ.get("BINANCE_MIN_REQUEST_INTERVAL_MS", "120") or 120)))
        except Exception:
            self._min_interval_ms = 120
        try:
            self._retry_max = max(0, int(float(os.environ.get("BINANCE_RETRY_MAX", "6") or 6)))
        except Exception:
            self._retry_max = 6
        try:
            self._retry_base_s = float(os.environ.get("BINANCE_RETRY_BASE_S", "0.25") or 0.25)
        except Exception:
            self._retry_base_s = 0.25
        try:
            self._retry_max_s = float(os.environ.get("BINANCE_RETRY_MAX_S", "8.0") or 8.0)
        except Exception:
            self._retry_max_s = 8.0
        self._req_sem = asyncio.Semaphore(int(self._max_concurrency))
        self._req_timing_lock = asyncio.Lock()
        self._last_req_monotonic: float = 0.0
        # Split pools: kline poll must not starve account/orders.
        kline_n = max(1, int(self._max_concurrency))
        acct_n = max(1, min(2, int(self._max_concurrency)))
        order_n = max(1, min(2, int(self._max_concurrency)))
        self._sem_kline = asyncio.Semaphore(kline_n)
        # Portfolio/major-trend classification must not be starved by the
        # high-frequency REST kline poll. A stale ticker snapshot can leave
        # the live router in RANGE while the whole market is directional.
        self._sem_ticker = asyncio.Semaphore(1)
        self._sem_account = asyncio.Semaphore(acct_n)
        self._sem_order = asyncio.Semaphore(order_n)
        prot_n = max(1, min(2, int(self._max_concurrency)))
        self._sem_protection = asyncio.Semaphore(prot_n)
        self._pool_timing_lock = {
            "kline": asyncio.Lock(),
            "ticker": asyncio.Lock(),
            "account": asyncio.Lock(),
            "order": asyncio.Lock(),
            "protection": asyncio.Lock(),
        }
        self._pool_last_mono = {"kline": 0.0, "ticker": 0.0, "account": 0.0, "order": 0.0, "protection": 0.0}
        self.clock_skew_blocks_open = bool(BinanceClient._clock_skew_blocks_open)
        self._last_rtt_ms = float(BinanceClient._shared_last_rtt_ms or 0.0)
        self._time_sync_ok = bool(BinanceClient._shared_time_sync_ok)
        self._clock_skew_reason = ""

    def _public_kline_base_url(self) -> str:
        """Public OHLCV for omega/rest_init: production fapi in demo mode.

        demo-fapi.binance.com serves testnet-scale kline[5] (5x-10000x mainnet).
        Demo trading stays on demo-fapi; klines must match WS + parquet (fapi k[5]).
        """
        if self._demo:
            return FUTURES_BASE_URL
        return str(self._base_url or FUTURES_BASE_URL).rstrip("/")

    def _pool_for(self, path: str, pool: str | None = None) -> str:
        if pool in {"kline", "ticker", "account", "order", "protection"}:
            return str(pool)
        pth = str(path or "")
        low = pth.lower()
        if "klines" in pth or "ticker" in pth or "depth" in pth or "premiumIndex" in pth:
            return "kline"
        if (
            "algo" in low
            or "batchorders" in low
            or "stop" in low
            or "protective" in low
        ):
            return "protection"
        if "/order" in pth or "leverage" in pth or "marginType" in pth:
            return "order"
        return "account"

    def _sem_for(self, pool: str) -> asyncio.Semaphore:
        if pool == "kline":
            return self._sem_kline
        if pool == "ticker":
            return self._sem_ticker
        if pool == "order":
            return self._sem_order
        if pool == "protection":
            return getattr(self, "_sem_protection", self._sem_order)
        if pool == "account":
            return self._sem_account
        return self._req_sem

    async def _acquire_request_slot(self, pool: str = "account") -> None:
        try:
            slot_tmo = float(os.environ.get("BINANCE_ACQUIRE_TIMEOUT_SEC", "20") or 20)
        except Exception:
            slot_tmo = 20.0
        slot_tmo = max(5.0, float(slot_tmo))
        await asyncio.wait_for(self._sem_for(pool).acquire(), timeout=slot_tmo)
        try:
            if int(self._min_interval_ms) <= 0:
                return
            lock = self._pool_timing_lock.get(pool) or self._req_timing_lock
            async with lock:
                now = time.monotonic()
                last = float(self._pool_last_mono.get(pool, 0.0) or 0.0)
                next_ok = last + (float(self._min_interval_ms) / 1000.0)
                wait_s = max(0.0, next_ok - now)
                if wait_s > 0:
                    await asyncio.sleep(wait_s)
                self._pool_last_mono[pool] = time.monotonic()
        except Exception:
            return

    def _release_request_slot(self, pool: str = "account") -> None:
        try:
            self._sem_for(pool).release()
        except Exception:
            pass

    def _compute_backoff_s(self, attempt: int, retry_after_s: float | None = None) -> float:
        if retry_after_s is not None and retry_after_s > 0:
            return min(float(retry_after_s), float(self._retry_max_s))
        base = max(0.05, float(self._retry_base_s))
        cap = max(base, float(self._retry_max_s))
        s = min(cap, base * (2 ** max(0, int(attempt))))
        jitter = 0.75 + (random.random() * 0.5)
        return max(0.0, min(cap, s * jitter))

    @classmethod
    def rate_limit_cooldown_remaining_s(cls, *, now: float | None = None) -> float:
        ts = float(time.time() if now is None else now)
        return max(0.0, float(cls._shared_rate_limit_until_s or 0.0) - ts)

    @classmethod
    def _note_rate_limit(
        cls,
        status: int,
        data: Any,
        *,
        retry_after_s: float | None = None,
        now: float | None = None,
    ) -> float:
        ts = float(time.time() if now is None else now)
        text = str(data or "")
        until_s = 0.0
        match = re.search(r"banned until\s+(\d{10,16})", text, flags=re.IGNORECASE)
        if match:
            raw = float(match.group(1))
            until_s = raw / 1000.0 if raw >= 10**12 else raw
        if until_s <= ts:
            if retry_after_s is not None and float(retry_after_s) > 0:
                until_s = ts + float(retry_after_s)
            else:
                until_s = ts + (60.0 if int(status) == 418 else 10.0)
        cls._shared_rate_limit_until_s = max(
            float(cls._shared_rate_limit_until_s or 0.0), until_s,
        )
        cls._shared_rate_limit_reason = f"HTTP_{int(status)}"
        return cls.rate_limit_cooldown_remaining_s(now=ts)

    @classmethod
    def _raise_if_rate_limited(cls) -> None:
        remaining = cls.rate_limit_cooldown_remaining_s()
        if remaining > 0:
            raise BinanceRequestError(
                f"RATE_LIMIT_COOLDOWN({cls._shared_rate_limit_reason or 'BINANCE'},"
                f"remaining_s={remaining:.1f})"
            )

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
        allow_proxy_raw = str(os.environ.get("V5_ALLOW_PROXY", "") or "").strip().lower()
        allow_proxy = allow_proxy_raw in {"1", "true", "yes", "y", "on"}
        trust_env_raw = str(os.environ.get("BINANCE_TRUST_ENV", "") or "").strip()
        if not allow_proxy:
            trust_env = False
        elif trust_env_raw:
            trust_env = trust_env_raw.lower() in {"1", "true", "yes", "y", "on"}
        else:
            trust_env = bool(os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY"))
        def _connector_kwargs() -> dict[str, Any]:
            # 隧道/NAT 环境下复用的 keepalive 连接会半死（请求挂起直到超时）。
            # BINANCE_HTTP_FORCE_CLOSE=1 每次新建连接，代价是每次多一次握手。
            fc_raw = str(os.environ.get("BINANCE_HTTP_FORCE_CLOSE", "") or "").strip().lower()
            force_close = fc_raw in {"1", "true", "yes", "y", "on"}
            try:
                keepalive_s = max(5.0, float(os.environ.get("BINANCE_HTTP_KEEPALIVE_TIMEOUT_S", "15") or 15))
            except Exception:
                keepalive_s = 15.0
            # aiohttp: keepalive_timeout must NOT be set when force_close is True.
            kwargs: dict[str, Any] = {"enable_cleanup_closed": True}
            if force_close:
                kwargs["force_close"] = True
            else:
                kwargs["keepalive_timeout"] = keepalive_s
            return kwargs

        def _mk_connector(limit: int | None = None) -> aiohttp.TCPConnector:
            kwargs = _connector_kwargs()
            if limit is not None:
                kwargs["limit"] = int(limit)
            try:
                use_threaded_resolver_raw = str(
                    os.environ.get("BINANCE_FORCE_THREADED_RESOLVER", "1") or "1"
                ).strip().lower()
                if use_threaded_resolver_raw in {"1", "true", "yes", "y", "on"}:
                    return aiohttp.TCPConnector(
                        resolver=aiohttp.ThreadedResolver(),
                        ttl_dns_cache=300,
                        **kwargs,
                    )
            except Exception:
                pass
            return aiohttp.TCPConnector(ttl_dns_cache=300, **kwargs)

        self._session = aiohttp.ClientSession(
            headers={"X-MBX-APIKEY": self._api_key},
            connector=_mk_connector(),
            trust_env=trust_env,
            timeout=timeout,
        )
        # 独立连接池：行情轮询不得与账户/订单争抢同一批 TCP 连接。
        # kline：量大可慢；order：量小优先；account：常规。
        try:
            kline_limit = max(2, int(float(os.environ.get("BINANCE_POOL_KLINE_CONN", "8") or 8)))
            acct_limit = max(1, int(float(os.environ.get("BINANCE_POOL_ACCOUNT_CONN", "4") or 4)))
            order_limit = max(1, int(float(os.environ.get("BINANCE_POOL_ORDER_CONN", "4") or 4)))
            ticker_limit = max(1, int(float(os.environ.get("BINANCE_POOL_TICKER_CONN", "2") or 2)))
        except Exception:
            kline_limit, acct_limit, order_limit, ticker_limit = 8, 4, 4, 2
        kline_timeout = aiohttp.ClientTimeout(
            total=_t("BINANCE_KLINE_TIMEOUT_TOTAL", 30),
            connect=_t("BINANCE_HTTP_TIMEOUT_CONNECT", 20),
            sock_read=_t("BINANCE_KLINE_TIMEOUT_SOCK_READ", 20),
        )
        order_timeout = aiohttp.ClientTimeout(
            total=_t("BINANCE_ORDER_TIMEOUT_TOTAL", 45),
            connect=_t("BINANCE_HTTP_TIMEOUT_CONNECT", 20),
            sock_read=_t("BINANCE_ORDER_TIMEOUT_SOCK_READ", 35),
        )
        prot_limit = max(1, min(2, int(order_limit)))
        self._sessions: dict[str, aiohttp.ClientSession] = {
            "kline": aiohttp.ClientSession(
                headers={"X-MBX-APIKEY": self._api_key},
                connector=_mk_connector(limit=kline_limit),
                trust_env=trust_env,
                timeout=kline_timeout,
            ),
            "ticker": aiohttp.ClientSession(
                headers={"X-MBX-APIKEY": self._api_key},
                connector=_mk_connector(limit=ticker_limit),
                trust_env=trust_env,
                timeout=kline_timeout,
            ),
            "account": self._session,
            "order": aiohttp.ClientSession(
                headers={"X-MBX-APIKEY": self._api_key},
                connector=_mk_connector(limit=order_limit),
                trust_env=trust_env,
                timeout=order_timeout,
            ),
            "protection": aiohttp.ClientSession(
                headers={"X-MBX-APIKEY": self._api_key},
                connector=_mk_connector(limit=prot_limit),
                trust_env=trust_env,
                timeout=order_timeout,
            ),
        }
        _ = acct_limit
        try:
            probe_timeout_s = float(os.environ.get("BINANCE_PROBE_TIMEOUT_SEC", "20") or 20)
        except Exception:
            probe_timeout_s = 20.0
        if probe_timeout_s <= 0:
            probe_timeout_s = 20.0
        if not self._demo and not self._testnet and not str(self._base_url or "").strip().lower().endswith("binancefuture.com"):
            try:
                await asyncio.wait_for(self._select_reachable_base_url(), timeout=probe_timeout_s)
            except Exception as e:
                logger.warning("[Connectivity] base_url probe failed: %s", e)
        try:
            time_sync_timeout_s = float(os.environ.get("BINANCE_TIME_SYNC_TIMEOUT_SEC", "6") or 6)
        except Exception:
            time_sync_timeout_s = 6.0
        if time_sync_timeout_s <= 0:
            time_sync_timeout_s = 6.0
        try:
            await asyncio.wait_for(self.sync_time(), timeout=time_sync_timeout_s)
        except Exception as e:
            logger.warning("[TimeSync] Failed to sync server time: %s", e)
        return self

    async def _select_reachable_base_url(self) -> None:
        if self._session is None:
            return
        self._raise_if_rate_limited()
        raw = str(os.environ.get("BINANCE_FUTURES_BASE_URLS", "") or "").strip()
        if raw:
            candidates = [s.strip() for s in raw.split(",") if s.strip()]
        else:
            candidates = list(FUTURES_BASE_URL_CANDIDATES)
        candidates = [c for c in candidates if c.startswith("http")]
        if not candidates:
            return
        try:
            per_host_s = float(os.environ.get("BINANCE_PROBE_PER_HOST_SEC", "2.5") or 2.5)
        except Exception:
            per_host_s = 2.5
        per_host_s = min(8.0, max(0.8, per_host_s))
        host_timeout = aiohttp.ClientTimeout(
            total=per_host_s,
            connect=min(2.0, per_host_s),
            sock_read=per_host_s,
        )
        # Probe /time (not /ping): local TUN/fake-ip often answers ping without
        # reaching Binance, then signed account calls hang on the same host.
        for base in candidates:
            try:
                url = str(base).rstrip("/") + "/fapi/v1/time"

                async def _probe_one() -> dict | None:
                    async with self._session.get(url, timeout=host_timeout) as resp:
                        status = int(resp.status)
                        if status in {418, 429}:
                            try:
                                payload = await resp.json(content_type=None)
                            except Exception:
                                payload = await resp.text()
                            self._note_rate_limit(status, payload)
                            raise BinanceRequestError(
                                f"Connectivity probe HTTP {status} - {payload}"
                            )
                        if status < 200 or status >= 300:
                            return None
                        try:
                            payload = await resp.json(content_type=None)
                        except Exception:
                            return None
                    return payload if isinstance(payload, dict) else None

                data = await asyncio.wait_for(_probe_one(), timeout=per_host_s)
                server_time = (data or {}).get("serverTime")
                if server_time is None:
                    continue
                if str(self._base_url) != str(base):
                    logger.warning("[Connectivity] Switching futures base_url: %s -> %s", self._base_url, base)
                else:
                    logger.info("[Connectivity] futures base_url reachable: %s", base)
                self._base_url = str(base).rstrip("/")
                return
            except Exception:
                if self.rate_limit_cooldown_remaining_s() > 0:
                    raise
                continue

    async def __aexit__(self, *args: Any) -> None:
        for _name, _sess in list(getattr(self, "_sessions", {}).items()):
            if _sess is self._session:
                continue
            try:
                await _sess.close()
            except Exception:
                pass
        self._sessions = {}
        if self._session:
            await self._session.close()
            self._session = None

    def _effective_time_offset_ms(self) -> int:
        local = int(self._time_offset_ms or 0)
        shared = int(BinanceClient._shared_time_offset_ms or 0)
        return local if local != 0 else shared

    def _sign(self, params: dict[str, Any]) -> dict[str, Any]:
        """Add timestamp and HMAC-SHA256 signature to params."""
        params["timestamp"] = int(time.time() * 1000) + self._effective_time_offset_ms()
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
        """Measure server offset with NTP midpoint. Apply it to every signed ts.

        Raw |offset| of a few seconds is normal on Windows. It is compensated
        in `_sign` and must not block opens by itself.
        """
        if self._session is None:
            raise RuntimeError("Client not initialized. Use 'async with' context.")
        self._raise_if_rate_limited()

        try:
            samples = max(1, min(5, int(float(os.environ.get("BINANCE_TIME_SYNC_SAMPLES", "3") or 3))))
        except Exception:
            samples = 3
        url = f"{self._base_url}/fapi/v1/time"
        best: tuple[float, int] | None = None
        last_err: Exception | None = None
        for _ in range(samples):
            try:
                t0 = time.time() * 1000.0
                async with self._session.get(url) as resp:
                    status = int(resp.status)
                    try:
                        data = await resp.json()
                    except json.JSONDecodeError:
                        text = await resp.text()
                        raise BinanceRequestError(
                            f"Time sync failed: HTTP {status} - Non-JSON response: {text[:200]}"
                        )
                t1 = time.time() * 1000.0
                if status >= 400:
                    if status in {418, 429}:
                        self._note_rate_limit(status, data)
                    raise BinanceRequestError(f"Time sync failed: HTTP {status} - {data}")
                if not isinstance(data, dict) or "serverTime" not in data:
                    raise BinanceRequestError(f"Time sync failed: unexpected response: {data}")
                offset_ms, rtt_ms = compensated_offset_ms(
                    t0_ms=t0, t1_ms=t1, server_ms=float(data["serverTime"]),
                )
                if best is None or rtt_ms < best[0]:
                    best = (rtt_ms, offset_ms)
            except Exception as e:
                last_err = e
                if self.rate_limit_cooldown_remaining_s() > 0:
                    break
        if best is None:
            age = self._sync_age_s()
            try:
                max_age_s = float(os.environ.get("V5_TIME_SYNC_MAX_AGE_S", "1800") or 1800)
            except Exception:
                max_age_s = 1800.0
            keep_last = bool(
                (self._time_sync_ok or BinanceClient._shared_time_sync_ok)
                and age <= max(60.0, max_age_s)
            )
            if not keep_last:
                self._time_sync_ok = False
                BinanceClient._shared_time_sync_ok = False
            self._apply_clock_skew_gate()
            if keep_last:
                logger.warning(
                    "[TimeSync] resync failed, keep last offset age_s=%.0f: %s",
                    age, last_err,
                )
            raise BinanceRequestError(f"Time sync failed: {last_err}")
        rtt_ms, offset_ms = best
        self._time_offset_ms = int(offset_ms)
        self._last_rtt_ms = float(rtt_ms)
        self._time_sync_ok = True
        BinanceClient._shared_time_offset_ms = int(self._time_offset_ms)
        BinanceClient._shared_time_sync_monotonic = time.monotonic()
        BinanceClient._shared_last_rtt_ms = float(self._last_rtt_ms)
        BinanceClient._shared_time_sync_ok = True
        self._apply_clock_skew_gate()
        logger.info(
            "[TimeSync] server_offset_ms=%d rtt_ms=%.0f recvWindow=%d blocks_open=%s reason=%s",
            self._time_offset_ms, self._last_rtt_ms, self._recv_window,
            self.clock_skew_blocks_open, self._clock_skew_reason or "OK",
        )

    async def maybe_resync_time(self, *, min_interval_s: float = 45.0) -> bool:
        """Resync server time if stale. Returns True when sync ran."""
        if self._session is None:
            return False
        try:
            interval = float(os.environ.get("BINANCE_TIME_RESYNC_INTERVAL_S", str(min_interval_s)) or min_interval_s)
        except Exception:
            interval = float(min_interval_s)
        interval = max(15.0, float(interval))
        age = time.monotonic() - float(BinanceClient._shared_time_sync_monotonic or 0.0)
        if BinanceClient._shared_time_sync_ok and age < interval:
            return False
        await self.sync_time()
        return True

    async def ensure_time_safe_for_open(self) -> bool:
        """Resync if needed, then allow open when compensated time is trusted."""
        try:
            await self.maybe_resync_time(min_interval_s=15.0)
        except Exception as e:
            logger.warning("[TimeSync] ensure_time_safe resync failed: %s", e)
        if self.clock_skew_blocks_new_opens() and self._session is not None:
            try:
                await self.sync_time()
            except Exception as e:
                logger.warning("[TimeSync] force resync failed: %s", e)
        self._apply_clock_skew_gate()
        return not self.clock_skew_blocks_new_opens()

    def _sync_age_s(self) -> float:
        mono = float(BinanceClient._shared_time_sync_monotonic or 0.0)
        if mono <= 0:
            return 1e9
        return max(0.0, time.monotonic() - mono)

    def _max_time_uncertainty_ms(self) -> float:
        try:
            raw = float(os.environ.get("V5_MAX_TIME_UNCERTAINTY_MS", "8000") or 8000)
        except Exception:
            raw = 8000.0
        return max(1000.0, min(float(self._recv_window) * 0.5, raw))

    def _apply_clock_skew_gate(self) -> None:
        """Block only when compensated timestamps cannot be trusted.

        Signed requests already send local_ms + offset. A 3s Windows drift is
        normal and is not a reason to freeze the book.
        """
        reason = ""
        blocked = False
        if not bool(self._time_sync_ok or BinanceClient._shared_time_sync_ok):
            blocked = True
            reason = "TIME_SYNC_MISSING"
        else:
            try:
                drift_per_s = float(os.environ.get("V5_CLOCK_DRIFT_MS_PER_S", "2") or 2)
            except Exception:
                drift_per_s = 2.0
            try:
                max_age_s = float(os.environ.get("V5_TIME_SYNC_MAX_AGE_S", "1800") or 1800)
            except Exception:
                max_age_s = 1800.0
            age = self._sync_age_s()
            rtt = float(self._last_rtt_ms or BinanceClient._shared_last_rtt_ms or 0.0)
            uncertainty = (rtt * 0.5) + (age * max(0.0, drift_per_s))
            if age > max(60.0, max_age_s):
                blocked = True
                reason = "TIME_SYNC_STALE"
            elif uncertainty > self._max_time_uncertainty_ms():
                blocked = True
                reason = "TIME_UNCERTAINTY_EXCESS"
        self._clock_skew_reason = reason
        self.clock_skew_blocks_open = bool(blocked)
        BinanceClient._clock_skew_blocks_open = bool(blocked)
        if blocked:
            logger.warning(
                "[TimeSync] %s offset_ms=%d rtt_ms=%.0f age_s=%.0f — new opens blocked",
                reason, int(self._effective_time_offset_ms()),
                float(self._last_rtt_ms or 0.0), self._sync_age_s(),
            )

    def clock_skew_blocks_new_opens(self) -> bool:
        return bool(self.clock_skew_blocks_open or BinanceClient._clock_skew_blocks_open)

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        signed: bool = False,
        _retried_after_sync: bool = False,
        base_url: str | None = None,
        pool: str | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Make an API request."""
        if self._session is None:
            raise RuntimeError("Client not initialized. Use 'async with' context.")
        self._raise_if_rate_limited()

        pool_name = self._pool_for(path, pool)
        p = dict(params or {})
        if signed:
            p = self._sign(p)
            try:
                logger.info(
                    "[BinanceReq] %s %s pool=%s time_offset_ms=%d",
                    method, path, pool_name, int(self._effective_time_offset_ms()),
                )
            except Exception:
                pass

        last_net_err: Exception | None = None
        pool_session = self._sessions.get(pool_name) or self._session
        for attempt in range(int(self._retry_max) + 1):
            await self._acquire_request_slot(pool_name)
            try:
                url = f"{str(base_url or self._base_url).rstrip('/')}{path}"
                if method == "GET":
                    req = pool_session.get(url, params=p)
                elif method == "POST":
                    req = pool_session.post(url, params=p)
                elif method == "DELETE":
                    req = pool_session.delete(url, params=p)
                else:
                    raise ValueError(f"Unsupported method: {method}")

                retry_after_s: float | None = None
                async with req as resp:
                    status = int(resp.status)
                    ra = resp.headers.get("Retry-After")
                    if ra:
                        try:
                            retry_after_s = float(ra)
                        except Exception:
                            retry_after_s = None
                    try:
                        data: Any = await resp.json()
                    except json.JSONDecodeError:
                        text = await resp.text()
                        if status in {418, 429}:
                            self._note_rate_limit(
                                status, text, retry_after_s=retry_after_s,
                            )
                        raise BinanceRequestError(
                            f"Request failed: {method} {path} HTTP {status} - Non-JSON response: {text[:300]}"
                        )

                if status in {418, 429}:
                    self._note_rate_limit(
                        status, data, retry_after_s=retry_after_s,
                    )
                    raise BinanceRequestError(f"Request failed: {method} {path} HTTP {status} - {data}")

                if isinstance(data, dict) and isinstance(data.get("code"), int) and int(data["code"]) < 0:
                    code = int(data.get("code", -1))
                    if signed and code == -1021 and not _retried_after_sync:
                        logger.warning("[TimeSync] Detected Binance timestamp drift on %s %s, resyncing and retrying once", method, path)
                        await self.sync_time()
                        return await self._request(method, path, params=params, signed=signed, _retried_after_sync=True, base_url=base_url)
                    if code in {-1003, -1015} and attempt < int(self._retry_max):
                        await asyncio.sleep(self._compute_backoff_s(attempt, retry_after_s))
                        continue
                    raise BinanceApiError(code, str(data.get("msg", "Unknown error")), raw=data)

                if status >= 400:
                    raise BinanceRequestError(f"Request failed: {method} {path} HTTP {status} - {data}")
                return data
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last_net_err = e
                if attempt < int(self._retry_max):
                    if (not self._testnet) and (not self._demo) and attempt == 0:
                        try:
                            try:
                                reselect_s = float(os.environ.get("BINANCE_PROBE_TIMEOUT_SEC", "20") or 20)
                            except Exception:
                                reselect_s = 20.0
                            await asyncio.wait_for(
                                self._select_reachable_base_url(),
                                timeout=max(8.0, min(30.0, reselect_s)),
                            )
                        except Exception:
                            pass
                    await asyncio.sleep(self._compute_backoff_s(attempt))
                    continue
                raise BinanceRequestError(f"Request failed: {method} {path} - {type(e).__name__}:{e!r}")
            finally:
                self._release_request_slot(pool_name)
        if last_net_err is not None:
            raise BinanceRequestError(
                f"Request failed: {method} {path} - {type(last_net_err).__name__}:{last_net_err!r}"
            )
        raise BinanceRequestError(f"Request failed: {method} {path} - unknown error")

    # -----------------------------------------------------------------------
    # Account & Balance
    # -----------------------------------------------------------------------
    async def get_account_info(self) -> dict[str, Any]:
        """Get futures account information."""
        resp = await self._request("GET", "/fapi/v2/account", signed=True, pool="account")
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
        self._hedge_mode = bool(hedge_mode)
        return resp if isinstance(resp, dict) else {}

    async def get_position_mode(self) -> bool:
        """Return True if account is in hedge (dual-side) mode."""
        resp = await self._request("GET", "/fapi/v1/positionSide/dual", signed=True)
        dual = resp.get("dualSidePosition") if isinstance(resp, dict) else False
        if isinstance(dual, str):
            hedge = dual.strip().lower() in {"true", "1", "yes", "y", "on"}
        else:
            hedge = bool(dual)
        self._hedge_mode = hedge
        return hedge

    @property
    def hedge_mode(self) -> bool | None:
        return self._hedge_mode

    def resolve_position_side(self, logical_side: str) -> str:
        """Map LONG/SHORT/BUY/SELL to exchange positionSide for current mode.

        Hedge => LONG/SHORT; confirmed one-way => BOTH.
        UNKNOWN mode must not guess BOTH — callers skip the order instead.
        """
        if self._hedge_mode is None:
            raise PositionModeUnknown(
                "account position mode is UNKNOWN; refuse to guess BOTH"
            )
        side = str(logical_side or "").upper().strip()
        if self._hedge_mode is True:
            if side in {"LONG", "BUY"}:
                return "LONG"
            if side in {"SHORT", "SELL"}:
                return "SHORT"
            return "BOTH"
        return "BOTH"

    def try_resolve_position_side(self, logical_side: str) -> str | None:
        try:
            return self.resolve_position_side(logical_side)
        except PositionModeUnknown:
            return None

    async def ensure_position_mode(self, *, prefer_hedge: bool = True) -> bool:
        """Read position mode; try to match prefer_hedge; return final hedge flag.

        Never raises on 'already set' (-4059). If switch fails (e.g. open positions),
        keeps whatever the exchange reports so orders can adapt.
        """
        current = await self.get_position_mode()
        if bool(current) == bool(prefer_hedge):
            return current
        try:
            await self.set_position_mode(hedge_mode=prefer_hedge)
        except BinanceApiError as e:
            # -4059: no need to change; -4067: open pos/orders block switch
            if int(getattr(e, "code", 0) or 0) not in {-4059}:
                logger.warning(
                    "set_position_mode(hedge_mode=%s) failed code=%s: %s — adapting to account mode",
                    prefer_hedge,
                    getattr(e, "code", None),
                    e,
                )
        except Exception as e:
            logger.warning(
                "set_position_mode(hedge_mode=%s) failed: %s — adapting to account mode",
                prefer_hedge,
                e,
            )
        return await self.get_position_mode()

    async def get_positions(self, symbols: list[str] | None = None) -> list[dict[str, Any]]:
        """Get positions.

        Without symbols: full book (heavy — 1k+ rows through constrained links).
        With symbols: per-symbol small queries fanned in with bounded concurrency.
        Any per-symbol failure raises (fail-closed → caller keeps book UNKNOWN).
        """
        if not symbols:
            resp = await self._request("GET", "/fapi/v2/positionRisk", signed=True, pool="account")
            if not isinstance(resp, list):
                raise BinanceRequestError("positions_unknown_non_list")
            return resp
        uniq: list[str] = []
        seen: set[str] = set()
        for s in symbols:
            su = str(s or "").upper().strip()
            if su and su not in seen:
                seen.add(su)
                uniq.append(su)
        if not uniq:
            return []
        try:
            conc = max(1, min(4, int(float(os.environ.get("BINANCE_POSITIONS_PER_SYMBOL_CONCURRENCY", "3") or 3))))
        except Exception:
            conc = 3
        sem = asyncio.Semaphore(conc)

        async def _one(sym: str) -> list[dict[str, Any]]:
            async with sem:
                resp = await self._request(
                    "GET",
                    "/fapi/v2/positionRisk",
                    params={"symbol": sym},
                    signed=True,
                    pool="account",
                )
            rows = resp if isinstance(resp, list) else ([resp] if isinstance(resp, dict) else [])
            return [p for p in rows if str(p.get("symbol") or "").upper() == sym]

        gathered = await asyncio.gather(*(_one(s) for s in uniq), return_exceptions=True)
        out: list[dict[str, Any]] = []
        errs: list[BaseException] = []
        for g in gathered:
            if isinstance(g, BaseException):
                errs.append(g)
            elif isinstance(g, list):
                out.extend(g)
        if errs:
            raise BinanceRequestError(
                f"positions_partial_fail n={len(errs)} first={type(errs[0]).__name__}: {str(errs[0])[:120]}"
            )
        return out

    async def get_position(self, symbol: str) -> dict[str, Any] | None:
        """Get position for one symbol. Do not fetch the full book."""
        sym = str(symbol or "").upper().strip()
        if not sym:
            return None
        resp = await self._request(
            "GET",
            "/fapi/v2/positionRisk",
            params={"symbol": sym},
            signed=True,
            pool="account",
        )
        if not isinstance(resp, list):
            raise TypeError(f"MALFORMED_RESPONSE:positionRisk:{type(resp).__name__}")
        rows = resp
        for p in rows:
            if str(p.get("symbol") or "").upper() == sym and float(p.get("positionAmt", 0) or 0) != 0:
                return p
        return None

    async def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """Get open orders. Omit symbol to fetch the account-wide book."""
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = symbol
        resp = await self._request(
            "GET",
            "/fapi/v1/openOrders",
            params=params,
            signed=True,
        )
        if not isinstance(resp, list):
            raise TypeError(f"MALFORMED_RESPONSE:openOrders:{type(resp).__name__}")
        return resp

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
        if not isinstance(resp, list):
            raise TypeError(f"MALFORMED_RESPONSE:openAlgoOrders:{type(resp).__name__}")
        return resp

    async def query_order(
        self,
        symbol: str,
        *,
        order_id: int | None = None,
        client_order_id: str = "",
    ) -> dict[str, Any]:
        """One order's status. Raises BinanceApiError (-2013 = not found)."""
        params: dict[str, Any] = {"symbol": symbol}
        if order_id:
            params["orderId"] = int(order_id)
        elif str(client_order_id or "").strip():
            params["origClientOrderId"] = str(client_order_id).strip()
        else:
            raise ValueError("order_id or client_order_id required")
        resp = await self._request("GET", "/fapi/v1/order", params=params, signed=True)
        if not isinstance(resp, dict):
            raise TypeError(f"MALFORMED_RESPONSE:order:{type(resp).__name__}")
        return resp

    async def query_algo_order(
        self,
        *,
        algo_id: int | None = None,
        client_algo_id: str = "",
    ) -> dict[str, Any]:
        """One conditional order's status (algoStatus, actualOrderId, ...)."""
        params: dict[str, Any] = {}
        if algo_id:
            params["algoId"] = int(algo_id)
        elif str(client_algo_id or "").strip():
            params["clientAlgoId"] = str(client_algo_id).strip()
        else:
            raise ValueError("algo_id or client_algo_id required")
        resp = await self._request("GET", "/fapi/v1/algoOrder", params=params, signed=True)
        if not isinstance(resp, dict):
            raise TypeError(f"MALFORMED_RESPONSE:algoOrder:{type(resp).__name__}")
        return resp

    async def get_all_orders(self, symbol: str, limit: int = 20, *, start_time_ms: int | None = None) -> list[dict[str, Any]]:
        """Get recent order history for a specific symbol."""
        params: dict[str, Any] = {"symbol": symbol, "limit": limit}
        if start_time_ms is not None and int(start_time_ms) > 0:
            params["startTime"] = int(start_time_ms)
        resp = await self._request(
            "GET",
            "/fapi/v1/allOrders",
            params=params,
            signed=True,
        )
        return resp if isinstance(resp, list) else []

    async def get_user_trades(
        self,
        symbol: str,
        limit: int = 20,
        *,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
        from_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Get user trades for a symbol. Optional time window / fromId for pagination."""
        params: dict[str, Any] = {"symbol": symbol, "limit": int(max(1, min(int(limit or 20), 1000)))}
        if start_time_ms is not None and int(start_time_ms) > 0:
            params["startTime"] = int(start_time_ms)
        if end_time_ms is not None and int(end_time_ms) > 0:
            params["endTime"] = int(end_time_ms)
        if from_id is not None and int(from_id) > 0:
            params["fromId"] = int(from_id)
        resp = await self._request(
            "GET",
            "/fapi/v1/userTrades",
            params=params,
            signed=True,
        )
        if not isinstance(resp, list):
            raise TypeError(f"MALFORMED_RESPONSE:userTrades:{type(resp).__name__}")
        return resp

    async def get_income(
        self,
        *,
        symbol: str | None = None,
        income_type: str | None = None,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
        limit: int = 1000,
        page_limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Fetch USDT-M income history (/fapi/v1/income), paginated by startTime.

        incomeType examples: REALIZED_PNL, COMMISSION, FUNDING_FEE, TRANSFER, …
        """
        out: list[dict[str, Any]] = []
        cursor = int(start_time_ms or 0)
        end_ms = int(end_time_ms or 0)
        lim = int(max(1, min(int(limit or 1000), 1000)))
        pages = int(max(1, min(int(page_limit or 20), 50)))
        for _ in range(pages):
            params: dict[str, Any] = {"limit": lim}
            if symbol:
                params["symbol"] = str(symbol).upper().strip()
            if income_type:
                params["incomeType"] = str(income_type).upper().strip()
            if cursor > 0:
                params["startTime"] = cursor
            if end_ms > 0:
                params["endTime"] = end_ms
            resp = await self._request("GET", "/fapi/v1/income", params=params, signed=True)
            batch = resp if isinstance(resp, list) else []
            if not batch:
                break
            out.extend([b for b in batch if isinstance(b, dict)])
            last_ts = 0
            for b in batch:
                try:
                    last_ts = max(last_ts, int(b.get("time") or 0))
                except (TypeError, ValueError):
                    continue
            if last_ts <= cursor:
                break
            cursor = last_ts + 1
            if end_ms > 0 and cursor > end_ms:
                break
            if len(batch) < lim:
                break
        # de-dup by (tranId, time, income, symbol, incomeType)
        seen: set[str] = set()
        uniq: list[dict[str, Any]] = []
        for b in out:
            key = (
                f"{b.get('tranId')}|{b.get('time')}|{b.get('income')}|"
                f"{b.get('symbol')}|{b.get('incomeType')}"
            )
            if key in seen:
                continue
            seen.add(key)
            uniq.append(b)
        return uniq

    async def lookup_filled_order_by_client_id(
        self,
        symbol: str,
        client_order_id: str,
        *,
        limit: int = 80,
    ) -> OrderResult | None:
        """Return the most recent FILLED order row matching ``newClientOrderId`` (for post-timeout reconciliation)."""
        coid = str(client_order_id or "").strip()
        if not coid:
            return None
        try:
            rows = await self.get_all_orders(symbol, limit=int(limit))
        except Exception:
            return None
        best: dict[str, Any] | None = None
        best_ts = 0
        for o in rows:
            if not isinstance(o, dict):
                continue
            if str(o.get("clientOrderId", "") or "").strip() != coid:
                continue
            if str(o.get("status", "") or "").upper() != "FILLED":
                continue
            ts = int(o.get("updateTime", 0) or o.get("time", 0) or 0)
            if ts >= best_ts:
                best_ts = ts
                best = o
        if best is None:
            return None
        return self._parse_order_result(best)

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
        }
        params.update(_close_only_side_params(position_side))
        if str(client_order_id or "").strip():
            params["newClientOrderId"] = str(client_order_id).strip()
        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True, pool="protection")
            result = self._parse_order_result(resp)
            verified = await self._verify_stop_order_exists(
                symbol=symbol,
                side=side,
                position_side=position_side,
                stop_price=float(stop_price),
                order_id=result.order_id,
                client_order_id=result.client_order_id,
            )
            if verified is False:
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
                if verified is False:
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
                if verified is False:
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
                if verified is False:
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
                if verified is False:
                    return OrderResult(error=f"STOP_MARKET algo verification failed: order not found on exchange after placement (symbol={symbol} side={side} stop={stop_s})")
                return result
            return OrderResult(error=str(e))

    async def _verify_trigger_order_exists(
        self,
        *,
        symbol: str,
        order_type_match: str,
        side: str,
        position_side: str,
        trigger_price: float,
        order_id: int = 0,
        client_order_id: str = "",
        max_attempts: int = 3,
    ) -> bool | None:
        """匹配 STOP_MARKET / TAKE_PROFIT_MARKET 等条件单（含 algo 列表）。

        True: 确认存在。False: 两边订单簿都拉到且确认没有。
        None: 网络/拉簿失败，不能当成「没有单」。
        """
        side_upper = str(side or "").upper()
        pos_side_upper = str(position_side or "").upper()
        want_type = str(order_type_match or "").upper()
        any_full_success = False
        for attempt in range(max_attempts):
            orders_ok = True
            algo_ok = True
            try:
                open_orders = await self.get_open_orders(symbol)
            except Exception:
                open_orders = []
                orders_ok = False
            try:
                open_algo_orders = await self.get_open_algo_orders(symbol)
            except Exception:
                open_algo_orders = []
                algo_ok = False

            all_open: list[Any] = []
            if orders_ok:
                all_open.extend(open_orders if isinstance(open_orders, list) else [])
            if algo_ok:
                all_open.extend(open_algo_orders if isinstance(open_algo_orders, list) else [])

            for order in all_open:
                order_type = str(order.get("type", order.get("orderType", "")) or "").upper()
                if order_type != want_type:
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
                if (
                    order_side == side_upper
                    and order_pos_side == pos_side_upper
                    and abs(order_stop - float(trigger_price)) <= max(1e-8, abs(float(trigger_price)) * 0.002)
                ):
                    return True

            if orders_ok and algo_ok:
                any_full_success = True
            if attempt < max_attempts - 1:
                await asyncio.sleep(0.35 * (attempt + 1))
        if any_full_success:
            return False
        logger.warning(
            "[%s] trigger-order verify unknown: open/algo book fetch failed type=%s",
            symbol,
            want_type,
        )
        return None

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
    ) -> bool | None:
        return await self._verify_trigger_order_exists(
            symbol=symbol,
            order_type_match="STOP_MARKET",
            side=side,
            position_side=position_side,
            trigger_price=float(stop_price),
            order_id=int(order_id or 0),
            client_order_id=str(client_order_id or ""),
            max_attempts=int(max_attempts),
        )

    async def verify_stop_market_order_present(
        self,
        *,
        symbol: str,
        side: str,
        position_side: str,
        stop_price: float,
        order_id: int = 0,
        client_order_id: str = "",
        max_attempts: int = 4,
    ) -> bool:
        """确认交易所已存在匹配的 STOP_MARKET（与下单后校验规则一致，供对账调用）。"""
        return await self._verify_stop_order_exists(
            symbol=symbol,
            side=side,
            position_side=position_side,
            stop_price=float(stop_price),
            order_id=int(order_id or 0),
            client_order_id=str(client_order_id or ""),
            max_attempts=int(max_attempts),
        )

    async def verify_take_profit_market_order_present(
        self,
        *,
        symbol: str,
        side: str,
        position_side: str,
        trigger_price: float,
        order_id: int = 0,
        client_order_id: str = "",
        max_attempts: int = 4,
    ) -> bool:
        """确认交易所已存在匹配的 TAKE_PROFIT_MARKET（含 algo）。"""
        return await self._verify_trigger_order_exists(
            symbol=symbol,
            order_type_match="TAKE_PROFIT_MARKET",
            side=side,
            position_side=position_side,
            trigger_price=float(trigger_price),
            order_id=int(order_id or 0),
            client_order_id=str(client_order_id or ""),
            max_attempts=int(max_attempts),
        )

    async def place_take_profit_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
        position_side: str = "BOTH",
        client_order_id: str = "",
    ) -> OrderResult:
        """Place a take-profit market order (REST 或 algo，与 STOP 路径一致做落盘校验)。"""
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
            "type": "TAKE_PROFIT_MARKET",
            "quantity": qty_s,
            "stopPrice": stop_s,
        }
        params.update(_close_only_side_params(position_side))
        if str(client_order_id or "").strip():
            params["newClientOrderId"] = str(client_order_id).strip()

        async def _finalize_tp(result: OrderResult) -> OrderResult:
            if result.error:
                return result
            verified = await self._verify_trigger_order_exists(
                symbol=symbol,
                order_type_match="TAKE_PROFIT_MARKET",
                side=side,
                position_side=position_side,
                trigger_price=float(stop_price),
                order_id=int(result.order_id or 0),
                client_order_id=str(result.client_order_id or ""),
            )
            if verified is False:
                return OrderResult(
                    error=(
                        f"TAKE_PROFIT_MARKET verification failed: order not found on exchange after placement "
                        f"(symbol={symbol} side={side} stop={stop_s})"
                    )
                )
            return result

        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
            return await _finalize_tp(self._parse_order_result(resp))
        except BinanceClientError as e:
            if "[-4120]" in str(e) or "code': -4120" in str(e) or "\"code\": -4120" in str(e):
                result = await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="TAKE_PROFIT_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
                )
                return await _finalize_tp(result)
            if "[-1102]" in str(e) or "code': -1102" in str(e) or "\"code\": -1102" in str(e):
                result = await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="TAKE_PROFIT_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
                )
                return await _finalize_tp(result)
            if "[-1106]" in str(e) or "code': -1106" in str(e) or "\"code\": -1106" in str(e):
                result = await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="TAKE_PROFIT_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
                )
                return await _finalize_tp(result)
            if "[-1111]" in str(e) or "code': -1111" in str(e) or "\"code\": -1111" in str(e):
                result = await self.place_algo_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    trigger_price=stop_price,
                    order_type="TAKE_PROFIT_MARKET",
                    position_side=position_side,
                    client_algo_id=client_order_id,
                )
                return await _finalize_tp(result)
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
            "workingType": "CONTRACT_PRICE",
            "priceProtect": "FALSE",
        }
        params.update(_close_only_side_params(position_side))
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

    async def _position_leg(self, symbol: str, position_side: str = "") -> dict[str, Any] | None:
        """The one non-zero leg to close. In hedge mode two live legs need an explicit side."""
        want = str(position_side or "").upper().strip()
        want = {"BUY": "LONG", "SELL": "SHORT"}.get(want, want)
        sym = str(symbol or "").upper().strip()
        rows = [
            p for p in await self.get_positions([sym])
            if str(p.get("symbol") or "").upper() == sym and float(p.get("positionAmt", 0) or 0) != 0
        ]

        def _leg(p: dict[str, Any]) -> str:
            ps = str(p.get("positionSide", "BOTH") or "BOTH").upper()
            if ps in {"LONG", "SHORT"}:
                return ps
            return "LONG" if float(p.get("positionAmt", 0) or 0) > 0 else "SHORT"

        if want in {"LONG", "SHORT"}:
            rows = [p for p in rows if _leg(p) == want]
        elif len(rows) > 1:
            raise BinanceClientError(f"AMBIGUOUS_HEDGE_LEG:{sym}:{','.join(_leg(p) for p in rows)}")
        return rows[0] if rows else None

    async def close_position(
        self,
        symbol: str,
        *,
        client_order_id: str = "",
        position_side: str = "",
        quantity: float | None = None,
    ) -> OrderResult | None:
        """Close the ``position_side`` leg (or the only live leg) with an opposite market order.

        ``quantity`` caps the size (partial close); None means the whole leg.
        Returns None when there is nothing to close — no order was sent.
        """
        try:
            pos = await self._position_leg(symbol, position_side)
        except BinanceClientError as e:
            if str(e).startswith("AMBIGUOUS_HEDGE_LEG"):
                return OrderResult(symbol=str(symbol), order_type="MARKET", error=str(e))
            raise
        if not pos:
            return None

        amount = float(pos.get("positionAmt", 0))
        if amount == 0:
            return None

        side = "SELL" if amount > 0 else "BUY"
        qty = abs(amount)
        if quantity is not None:
            qty = min(qty, abs(float(quantity or 0.0)))
            if qty <= 0:
                return None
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
        try:
            resp = await self._request("POST", "/fapi/v1/order", params=params, signed=True)
            return self._parse_order_result(resp)
        except BinanceClientError as e:
            return OrderResult(symbol=str(symbol), side=str(side), order_type="MARKET", error=str(e))

    async def reduce_position(
        self,
        symbol: str,
        reduce_ratio: float,
        *,
        client_order_id: str = "",
        position_side: str = "",
    ) -> OrderResult | None:
        try:
            pos = await self._position_leg(symbol, position_side)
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
        except BinanceClientError as e:
            return OrderResult(symbol=str(symbol), order_type="MARKET", error=str(e))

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
                close_coid = f"v5flat{int(time.time() * 1000) % 1_000_000_000}{random.randint(0, 999_999):06d}"
                if len(close_coid) > 36:
                    close_coid = close_coid[:36]
                order = await self.place_market_order(
                    symbol=sym,
                    side=side,
                    quantity=qty,
                    position_side=position_side,
                    reduce_only=(position_side == "BOTH"),
                    client_order_id=close_coid,
                )
                if order.error:
                    try:
                        from engine.order_reconcile import (
                            reconcile_market_close_order,
                            should_attempt_close_reconcile,
                        )

                        if should_attempt_close_reconcile(str(order.error)):
                            fixed = await reconcile_market_close_order(
                                self, sym, client_order_id=close_coid, logger=logger
                            )
                            if fixed is not None and not getattr(fixed, "error", None):
                                order = fixed
                    except Exception as ex:
                        logger.warning("[%s] close_all_positions reconcile skipped: %s", sym, ex)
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
            base_url=self._public_kline_base_url(),
            pool="kline",
        )
        if not isinstance(resp, list):
            raise BinanceRequestError("klines_unknown_non_list")

        klines: list[dict[str, Any]] = []
        for k in resp:
            parsed = parse_usdm_rest_kline(k) if isinstance(k, list) else None
            if parsed is not None:
                klines.append(parsed)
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
        params: dict[str, Any] | None = None
        if symbols:
            params = {"symbols": json.dumps([str(s).upper() for s in symbols])}
        resp = await self._request("GET", "/fapi/v1/ticker/24hr", params=params, pool="ticker")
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
                "volume": float(item.get("volume", 0) or 0),
                "quoteVolume": float(item.get("quoteVolume", 0) or 0),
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

    async def get_price_tick_size(self, symbol: str) -> float:
        info = await self._get_symbol_info_cached(symbol)
        filters = info.get("filters", []) if isinstance(info, dict) else []
        for f in filters:
            if not isinstance(f, dict):
                continue
            if f.get("filterType") == "PRICE_FILTER":
                try:
                    v = float(f.get("tickSize", 0.0) or 0.0)
                    return float(v) if v > 0 else 0.0
                except Exception:
                    return 0.0
        return 0.0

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
