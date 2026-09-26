"""Post-PERMISSION execution helpers.

INTENT_CREATED persists immediately after permit (no network).
ORDER_SUBMIT_ATTEMPT is a separate mark immediately before place_market_order.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Callable


GOLDEN_TIA_SHORT = "TIAUSDT|MR|1787601600000|SHORT|mr-4h-edge-v5"
GOLDEN_ENA_LONG = "ENAUSDT|MR|1787587200000|LONG|mr-4h-edge-v5"
GOLDEN_OP_LONG = "OPUSDT|MR|1787616000000|LONG|mr-4h-edge-v5"


def stable_open_client_order_id(signal_id: str) -> str:
    sid = str(signal_id or "").strip()
    if not sid:
        return ""
    digest = hashlib.sha1(sid.encode("utf-8")).hexdigest()[:31]
    return f"V5O{digest}"[:36]


def bound_open_client_order_id(signal_id: str, origin_engine: str = "") -> str:
    """Use the same signal-to-COID contract at intent creation and final gate."""
    if str(origin_engine or "").strip().upper() == "TREND":
        from engine.trend.intent_keys import trend_client_order_id

        return trend_client_order_id(signal_id)
    return stable_open_client_order_id(signal_id)


@dataclass
class OpenAttemptResult:
    status: str
    client_order_id: str = ""
    reason: str = ""
    fail_stage: str = ""
    opened: bool = False
    consumed: bool = False
    reservation_released: bool = False
    events: list[str] = field(default_factory=list)
    order: Any = None

    @property
    def ok(self) -> bool:
        return self.status == "ACK" and self.opened


def persist_intent_before_network(
    persist: Callable[..., None],
    *,
    signal_id: str,
    side: str,
    symbol: str = "",
    client_order_id: str = "",
) -> str:
    """Mint idempotent coid and persist INTENT_CREATED only. No SUBMIT_ATTEMPT. No network."""
    coid = str(client_order_id or "").strip() or stable_open_client_order_id(signal_id)
    if not coid:
        raise ValueError("client_order_id_required")
    persist(
        stage="signal",
        event="INTENT_CREATED",
        reason=str(signal_id or "gates_passed"),
        side=side,
        client_order_id=coid,
        symbol=symbol,
    )
    return coid


def mark_submit_attempt(
    persist: Callable[..., None],
    *,
    signal_id: str = "",
    side: str = "",
    symbol: str = "",
    client_order_id: str = "",
) -> str:
    """ORDER_SUBMIT_ATTEMPT immediately before place_market_order only."""
    coid = str(client_order_id or "").strip() or stable_open_client_order_id(signal_id)
    if not coid:
        raise ValueError("client_order_id_required")
    persist(
        stage="order",
        event="ORDER_SUBMIT_ATTEMPT",
        reason="pre_place",
        side=side,
        client_order_id=coid,
        symbol=symbol,
    )
    return coid


def format_open_rest_error(exc: BaseException | None) -> str:
    """TimeoutError() has empty str(); logs must still name the exception."""
    if exc is None:
        return "unknown"
    name = type(exc).__name__
    msg = str(exc).strip()
    if not msg:
        return name
    if msg.startswith(name):
        return msg[:400]
    return f"{name}:{msg}"[:400]


def prefer_cached_open_wallet(
    *,
    cached_wallet: float = 0.0,
    cache_age_s: float = 1e9,
    prefer_max_age_s: float = 45.0,
) -> bool:
    """Fresh heartbeat wallet: skip /balance so the open does not congest the account pool."""
    try:
        cache = float(cached_wallet or 0.0)
        age = float(cache_age_s)
        max_age = float(prefer_max_age_s)
    except (TypeError, ValueError):
        return False
    return cache > 0.0 and age >= 0.0 and age <= max_age


def resolve_open_wallet(
    *,
    live: float | None,
    live_ok: bool,
    cached_wallet: float = 0.0,
    cache_age_s: float = 1e9,
    cache_max_age_s: float = 90.0,
) -> tuple[float | None, str]:
    """Pick a usable USDT wallet for sizing. Prefer REST; cache after REST fail or when fresh."""
    if live_ok:
        try:
            val = float(live or 0.0)
        except (TypeError, ValueError):
            val = 0.0
        if val > 0.0:
            return val, "rest"
        return None, "wallet=0"
    try:
        cache = float(cached_wallet or 0.0)
    except (TypeError, ValueError):
        cache = 0.0
    try:
        age = float(cache_age_s)
        max_age = float(cache_max_age_s)
    except (TypeError, ValueError):
        return None, "BALANCE_UNKNOWN"
    if cache > 0.0 and age <= max_age:
        return cache, "cache"
    return None, "BALANCE_UNKNOWN"


async def apply_open_leverage(
    set_leverage,
    *,
    symbol: str,
    target: int,
    timeout_s: float = 8.0,
    retries: int = 3,
    retry_s: float = 0.4,
    cached_leverage: int = 0,
    cap: int = 0,
    result: dict | None = None,
    sleep=None,
) -> tuple[bool, str]:
    """POST /leverage with retries. Skip POST only when cached leverage already matches.

    A single timeout must not drop a claimed open. Wrong leverage still aborts
    if REST fails and the cache does not already match the target.
    Exchange readback above cap aborts before place.
    """
    import asyncio as _asyncio
    from engine.live.leverage_chain import assert_leverage_within_cap, leverage_from_response

    target_i = int(target or 0)
    cached_i = int(cached_leverage or 0)
    cap_i = int(cap or 0)
    if result is not None:
        result["planned"] = target_i
        result["cached"] = cached_i
        result["cap"] = cap_i
        result["actual"] = 0
        result["source"] = ""
    if target_i <= 0:
        return False, "invalid_target"
    ok_cap, why_cap = assert_leverage_within_cap(planned=target_i, requested=target_i, actual=target_i, cap=cap_i)
    if not ok_cap:
        return False, why_cap
    if cached_i == target_i:
        ok_c, why_c = assert_leverage_within_cap(planned=target_i, requested=target_i, actual=cached_i, cap=cap_i)
        if not ok_c:
            return False, why_c
        if result is not None:
            result["actual"] = cached_i
            result["source"] = "cache_match"
        return True, "cache_match"
    retries_i = max(1, int(retries or 1))
    try:
        tmo = float(timeout_s)
    except (TypeError, ValueError):
        tmo = 8.0
    tmo = max(2.0, tmo)
    if retries_i > 1:
        tmo = min(tmo, 10.0)
    try:
        wait = float(retry_s)
    except (TypeError, ValueError):
        wait = 0.4
    sleeper = sleep if sleep is not None else _asyncio.sleep
    last_err: BaseException | None = None
    for attempt in range(retries_i):
        try:
            resp = await _asyncio.wait_for(set_leverage(symbol, target_i), timeout=tmo)
            actual = leverage_from_response(resp) or target_i
            ok_a, why_a = assert_leverage_within_cap(
                planned=target_i, requested=target_i, actual=actual, cap=cap_i,
            )
            if not ok_a:
                return False, why_a
            if result is not None:
                result["actual"] = actual
                result["source"] = "rest"
            return True, "rest"
        except Exception as e:
            last_err = e
            if attempt + 1 < retries_i:
                await sleeper(max(0.05, wait))
    return False, format_open_rest_error(last_err)


def classify_pre_rest_fail(exc: BaseException | None, *, kind: str) -> OpenAttemptResult:
    msg = format_open_rest_error(exc) if exc is not None else str(kind or "unknown")
    if kind == "balance":
        return OpenAttemptResult(
            status="FAIL",
            reason=f"BALANCE_UNKNOWN:{msg}"[:400],
            fail_stage="BALANCE",
            opened=False,
            consumed=False,
            reservation_released=True,
        )
    if kind == "leverage":
        return OpenAttemptResult(
            status="FAIL",
            reason=f"SET_LEVERAGE_FAILED:{msg}"[:400],
            fail_stage="SET_LEVERAGE",
            opened=False,
            consumed=False,
            reservation_released=True,
        )
    if kind == "positions_unknown":
        return OpenAttemptResult(
            status="FAIL",
            reason="POSITIONS_UNKNOWN",
            fail_stage="POSITIONS_UNKNOWN",
            opened=False,
            consumed=False,
            reservation_released=True,
        )
    if kind == "try_open":
        return OpenAttemptResult(
            status="FAIL",
            reason=f"TRY_OPEN_FAIL:{msg}"[:400],
            fail_stage="TRY_OPEN",
            opened=False,
            consumed=False,
            reservation_released=True,
        )
    return OpenAttemptResult(
        status="FAIL",
        reason=msg[:400],
        fail_stage=str(kind or "PRE_REST"),
        opened=False,
        consumed=False,
        reservation_released=True,
    )
