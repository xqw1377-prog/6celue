"""Exchange position lookup for pre-open guard (API + heartbeat cache fallback)."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)


def _env_bool(name: str, default: bool = True) -> bool:
    raw = str(os.environ.get(name, "") or "").strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


def _normalize_ts_s(ts: float) -> float:
    v = float(ts or 0.0)
    if v > 1e12:
        return v / 1000.0
    return v


def exchange_positions_book_age_s(state: Any) -> float:
    """Age of the youngest open-position row in exchange_positions (seconds)."""
    if state is None:
        return float("inf")
    eps = getattr(state, "exchange_positions", {}) or {}
    if not eps:
        bal = getattr(state, "balance", None)
        sync_ts = _normalize_ts_s(float(getattr(bal, "timestamp", 0.0) or 0.0))
        if sync_ts > 0 and bool(getattr(bal, "sync_ok", False)):
            return max(0.0, time.time() - sync_ts)
        return float("inf")
    now = time.time()
    ages: list[float] = []
    for ep in eps.values():
        ts = _normalize_ts_s(float(getattr(ep, "update_time", 0.0) or 0.0))
        if ts > 0:
            ages.append(max(0.0, now - ts))
    if not ages:
        return float("inf")
    return min(ages)


def _book_authoritative(state: Any) -> bool:
    if state is None:
        return False
    if str(getattr(state, "positions_book_status", "") or "") == "AUTHORITATIVE":
        return True
    try:
        from engine.live.position_caps import STATUS_AUTHORITATIVE, positions_book_unknown

        if positions_book_unknown(type("SW", (), {"_state": state})()):
            return False
        return str(getattr(state, "positions_book_status", "") or "") == STATUS_AUTHORITATIVE
    except Exception:
        return False


def exchange_positions_book_trustworthy(state: Any, *, max_age_s: float) -> bool:
    try:
        from engine.live.position_caps import positions_book_unknown
        if positions_book_unknown(type("SW", (), {"_state": state})()):
            return False
        if str(getattr(state, "positions_book_status", "") or "") == "POSITIONS_UNKNOWN":
            return False
        if str(getattr(state, "positions_book_status", "") or "") not in {"", "AUTHORITATIVE"}:
            return False
    except Exception:
        pass
    if not _book_authoritative(state) and str(getattr(state, "positions_book_status", "") or ""):
        return False
    age = exchange_positions_book_age_s(state)
    if age == float("inf"):
        return False
    return age <= max(30.0, float(max_age_s))


def cached_position_dict(state: Any, symbol: str) -> dict[str, Any] | None:
    """Return a Binance-like position dict from heartbeat cache, or None if flat."""
    sym = str(symbol or "").upper().strip()
    if not sym or state is None:
        return None
    ep = (getattr(state, "exchange_positions", {}) or {}).get(sym)
    if ep is None:
        return None
    try:
        qty = float(getattr(ep, "quantity", 0.0) or 0.0)
    except (TypeError, ValueError):
        qty = 0.0
    if abs(qty) <= 1e-12:
        return None
    side = str(getattr(ep, "side", "") or "").upper().strip()
    signed = qty if side in {"BUY", "LONG"} else -qty
    if side not in {"BUY", "LONG", "SELL", "SHORT"}:
        signed = qty
    return {
        "symbol": sym,
        "positionAmt": signed,
        "entryPrice": float(getattr(ep, "entry_price", 0.0) or 0.0),
        "unRealizedProfit": float(getattr(ep, "unrealized_pnl", 0.0) or 0.0),
    }


def symbol_absent_means_flat(state: Any, symbol: str) -> bool:
    """True when exchange_positions omits symbol and the book is still trustworthy."""
    sym = str(symbol or "").upper().strip()
    if not sym or state is None:
        return False
    eps = getattr(state, "exchange_positions", {}) or {}
    if sym in eps:
        return False
    if str(getattr(state, "positions_book_status", "") or "") == "POSITIONS_UNKNOWN":
        return False
    try:
        from engine.live.position_caps import positions_book_unknown
        if positions_book_unknown(type("SW", (), {"_state": state})()):
            return False
    except Exception:
        pass
    if eps:
        return True
    bal = getattr(state, "balance", None)
    return bool(getattr(bal, "sync_ok", False))


async def resolve_exchange_position_for_open(
    client: Any,
    *,
    symbol: str,
    state_writer: Any,
    log: logging.Logger | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """
    Resolve exchange position for pre-open guard.

    Returns (position_dict_or_none, source_tag).
    Raises on hard failure when neither API nor trustworthy cache is available.
    """
    lg = log or logger
    sym = str(symbol or "").upper().strip()
    state = getattr(state_writer, "_state", None) if state_writer is not None else None
    use_cache = _env_bool("V5_OPEN_GUARD_USE_POSITION_CACHE", True)
    max_age_s = _env_float("V5_OPEN_GUARD_POSITION_CACHE_MAX_AGE_SEC", 900.0)
    retries = max(1, int(_env_float("V5_OPEN_GUARD_POSITION_RETRIES", 3)))
    timeout_s = max(5.0, _env_float("V5_OPEN_GUARD_POSITION_TIMEOUT_S", 25.0))

    book_ok = use_cache and _book_authoritative(state) and exchange_positions_book_trustworthy(state, max_age_s=max_age_s)
    if book_ok:
        if symbol_absent_means_flat(state, sym):
            lg.info("[%s] open guard: authoritative book shows flat (age=%.0fs)", sym, exchange_positions_book_age_s(state))
            return None, "cache_flat"
        cached = cached_position_dict(state, sym)
        if cached is not None:
            lg.info("[%s] open guard: using authoritative book qty=%.6f", sym, float(cached.get("positionAmt", 0) or 0))
            return cached, "cache"

    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            pos = await asyncio.wait_for(client.get_position(sym), timeout=timeout_s)
            return pos, "api"
        except Exception as e:
            last_err = e
            if attempt + 1 < retries:
                await asyncio.sleep(min(2.0, 0.35 * (attempt + 1)))

    raise last_err or RuntimeError("POSITIONS_UNKNOWN")
