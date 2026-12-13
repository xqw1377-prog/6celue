"""Account-wide algo-stop capacity. Reserve BEFORE market open.

Binance demo -4045 (max stop order limit) must reject the open permit.
Opening first, then discovering the cap, is how unprotected fills get
emergency-closed and pollute strategy PnL.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)

STATUS_UNKNOWN = "STOP_CAPACITY_UNKNOWN"
STATUS_READY = "READY"

_BOOK_STATUS: str = STATUS_UNKNOWN
_BOOK_REASON: str = "startup"
_EXCHANGE_COUNT: int = 0
_COUNTED_AT: float = 0.0
# symbol -> expire_ts
_RESERVED: dict[str, float] = {}
# symbol -> {ts, reason, fill_ts}
_UNPROTECTED: dict[str, dict[str, Any]] = {}
# symbol -> {ts, reason}  mode-unknown skip is not success; keep querying.
_RESTORE_PENDING: dict[str, dict[str, Any]] = {}
# Unresolved protection occupies risk budget without implying flatten.
# QUERY_UNKNOWN / CONFIRMED_MISSING / ORDER_REJECT must not substitute.
_LIABILITY: dict[str, dict[str, Any]] = {}
# symbol -> consecutive heartbeat failures, and the beat id already counted.
_BOOK_UNKNOWN_FAILS: dict[str, int] = {}
_BOOK_UNKNOWN_BEAT: dict[str, float] = {}

STATUS_QUERY_UNKNOWN = "QUERY_UNKNOWN"
STATUS_CONFIRMED_MISSING = "CONFIRMED_MISSING"
STATUS_ORDER_REJECT = "ORDER_REJECT"


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return int(default)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def max_algo_stops() -> int:
    v = _env_int("V5_MAX_ALGO_STOPS", 10)
    return v if v > 0 else 10


def protection_deadline_s() -> float:
    v = _env_float("V5_PROTECTION_DEADLINE_S", 20.0)
    return v if v > 0 else 20.0


def algo_count_stale_s() -> float:
    v = _env_float("V5_ALGO_COUNT_STALE_S", 90.0)
    return v if v > 0 else 90.0


def _purge(now: float | None = None) -> None:
    ts = float(now if now is not None else time.time())
    dead = [k for k, exp in _RESERVED.items() if exp <= ts]
    for k in dead:
        _RESERVED.pop(k, None)


def reset_for_tests() -> None:
    global _BOOK_STATUS, _BOOK_REASON, _EXCHANGE_COUNT, _COUNTED_AT
    _BOOK_STATUS = STATUS_UNKNOWN
    _BOOK_REASON = "startup"
    _EXCHANGE_COUNT = 0
    _COUNTED_AT = 0.0
    _RESERVED.clear()
    _UNPROTECTED.clear()
    _RESTORE_PENDING.clear()
    _LIABILITY.clear()
    _BOOK_UNKNOWN_FAILS.clear()
    _BOOK_UNKNOWN_BEAT.clear()


def mark_exchange_algo_count(n: int, *, now: float | None = None) -> None:
    global _BOOK_STATUS, _BOOK_REASON, _EXCHANGE_COUNT, _COUNTED_AT
    try:
        count = max(0, int(n))
    except (TypeError, ValueError):
        count = 0
    _EXCHANGE_COUNT = count
    _COUNTED_AT = float(now if now is not None else time.time())
    _BOOK_STATUS = STATUS_READY
    _BOOK_REASON = ""


def mark_algo_unknown(reason: str = "algo_fetch_failed") -> None:
    global _BOOK_STATUS, _BOOK_REASON
    _BOOK_STATUS = STATUS_UNKNOWN
    _BOOK_REASON = str(reason or "algo_fetch_failed")


async def refresh_exchange_algo_count(client: Any, *, timeout_s: float = 4.0) -> tuple[bool, str]:
    """Refresh the algo book without letting a network stall cancel the open bar.

    A failed refresh leaves the last count intact. Its existing staleness TTL
    decides whether reservation may continue; an old/unknown count still
    fails closed in can_reserve_protection().
    """
    try:
        timeout = min(8.0, max(0.1, float(timeout_s or 4.0)))
    except (TypeError, ValueError):
        timeout = 4.0
    try:
        algos = await asyncio.wait_for(client.get_open_algo_orders(), timeout=timeout)
    except asyncio.TimeoutError:
        return False, f"timeout>{timeout:.1f}s"
    except Exception as exc:
        return False, f"{type(exc).__name__}:{exc}"
    if not isinstance(algos, list):
        return False, "malformed_response"
    mark_exchange_algo_count(len(algos))
    return True, "OK"


def algo_book_unknown(*, now: float | None = None) -> bool:
    if _BOOK_STATUS != STATUS_READY:
        return True
    ts = float(now if now is not None else time.time())
    if _COUNTED_AT <= 0:
        return True
    return (ts - _COUNTED_AT) > algo_count_stale_s()


def exchange_algo_count() -> int:
    return int(_EXCHANGE_COUNT)


def reserved_count(*, now: float | None = None) -> int:
    _purge(now)
    return len(_RESERVED)


def slots_used(*, now: float | None = None) -> int:
    return exchange_algo_count() + reserved_count(now=now)


def slots_free(*, now: float | None = None) -> int:
    return max(0, max_algo_stops() - slots_used(now=now))


def can_reserve_protection(symbol: str, *, now: float | None = None) -> tuple[bool, str]:
    """Fail-closed when the account algo book is unknown or full."""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return False, "STOP_CAPACITY_UNKNOWN:empty_symbol"
    if algo_book_unknown(now=now):
        return False, STATUS_UNKNOWN
    _purge(now)
    if sym in _RESERVED:
        return True, "OK"
    if slots_free(now=now) <= 0:
        return False, f"STOP_CAPACITY_EXHAUSTED(-4045:{slots_used(now=now)}>={max_algo_stops()})"
    return True, "OK"


def reserve_protection_slot(symbol: str, *, ttl_s: float = 600.0, now: float | None = None) -> tuple[bool, str]:
    ok, reason = can_reserve_protection(symbol, now=now)
    if not ok:
        return False, reason
    sym = str(symbol or "").upper().strip()
    ts = float(now if now is not None else time.time())
    _RESERVED[sym] = ts + float(ttl_s)
    return True, "OK"


def release_protection_slot(symbol: str) -> None:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    prev = _RESERVED.pop(sym, None)
    if prev is not None:
        logger.info("protection_slot_released symbol=%s", sym)


def mark_unprotected(symbol: str, *, reason: str, fill_ts: float = 0.0, now: float | None = None) -> dict[str, Any]:
    sym = str(symbol or "").upper().strip()
    rec = {
        "ts": float(now if now is not None else time.time()),
        "reason": str(reason or "")[:400],
        "fill_ts": float(fill_ts or 0.0),
        "symbol": sym,
    }
    if sym:
        _UNPROTECTED[sym] = rec
        logger.error("UNPROTECTED symbol=%s reason=%s", sym, rec["reason"])
    return rec


def clear_unprotected(symbol: str) -> None:
    _UNPROTECTED.pop(str(symbol or "").upper().strip(), None)


def classify_protection_error(error: str) -> str:
    """Split UNKNOWN / confirmed missing / order reject. They are not substitutes."""
    text = str(error or "")
    upper = text.upper()
    if "-1021" in text or "TIMESTAMP" in upper:
        return STATUS_ORDER_REJECT
    if "-2021" in text or "IMMEDIATELY TRIGGER" in upper:
        return STATUS_ORDER_REJECT
    if (
        "UNKNOWN" in upper
        or "TIMEOUT" in upper
        or "NULL_RESPONSE" in upper
        or "MALFORMED" in upper
        or "POSITION_MODE_UNKNOWN" in upper
    ):
        return STATUS_QUERY_UNKNOWN
    return STATUS_CONFIRMED_MISSING


def mark_protection_liability(
    symbol: str,
    *,
    status: str,
    reason: str = "",
    side: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Occupy risk budget for unresolved protection. Does not by itself flatten."""
    sym = str(symbol or "").upper().strip()
    st = str(status or STATUS_QUERY_UNKNOWN).upper().strip() or STATUS_QUERY_UNKNOWN
    rec = {
        "ts": float(now if now is not None else time.time()),
        "status": st,
        "reason": str(reason or "")[:400],
        "side": str(side or "").upper().strip(),
        "symbol": sym,
    }
    if sym:
        _LIABILITY[sym] = rec
        logger.error("PROTECTION_LIABILITY symbol=%s status=%s reason=%s", sym, st, rec["reason"])
    return rec


def clear_protection_liability(symbol: str) -> None:
    _LIABILITY.pop(str(symbol or "").upper().strip(), None)


def protection_liability_map() -> dict[str, dict[str, Any]]:
    return dict(_LIABILITY)


def is_protection_liability(symbol: str) -> bool:
    return str(symbol or "").upper().strip() in _LIABILITY


def blocks_same_symbol_side(symbol: str, side: str = "") -> tuple[bool, str]:
    """Same symbol+side cannot add risk while protection/position liability is open."""
    sym = str(symbol or "").upper().strip()
    sd = str(side or "").upper().strip()
    if sd in {"BUY"}:
        sd = "LONG"
    if sd in {"SELL"}:
        sd = "SHORT"
    if not sym:
        return False, ""
    if is_unprotected(sym):
        return True, f"UnprotectedOpenExists({sym})"
    rec = _LIABILITY.get(sym)
    if rec:
        held = str(rec.get("side") or "").upper().strip()
        if held in {"BUY"}:
            held = "LONG"
        if held in {"SELL"}:
            held = "SHORT"
        if (not held) or (not sd) or held == sd:
            return True, f"ProtectionLiability({sym},{rec.get('status')})"
    return False, ""


def reconcile_unprotected_flats(
    open_symbols: set[str] | list[str] | None,
    *,
    positions_known: bool = True,
) -> list[str]:
    """Drop UNPROTECTED latches whose exchange position is already gone.

    The freeze only applies to live naked inventory. A stuck latch after
    flatten (e.g. BNB 8/29) blocks every later permit.
    An UNKNOWN position book must not be treated as empty.
    """
    if not positions_known:
        return []
    opens = {str(s or "").upper().strip() for s in (open_symbols or []) if str(s or "").strip()}
    cleared: list[str] = []
    for sym in list(_UNPROTECTED):
        if sym not in opens:
            _UNPROTECTED.pop(sym, None)
            cleared.append(sym)
            logger.warning("UNPROTECTED latch cleared after flat symbol=%s", sym)
    for sym in list(_LIABILITY):
        if sym not in opens:
            _LIABILITY.pop(sym, None)
            if sym not in cleared:
                cleared.append(sym)
            logger.warning("PROTECTION_LIABILITY cleared after flat symbol=%s", sym)
    return cleared


def unprotected_map() -> dict[str, dict[str, Any]]:
    return dict(_UNPROTECTED)


def has_unprotected() -> bool:
    return bool(_UNPROTECTED)


def is_unprotected(symbol: str) -> bool:
    return str(symbol or "").upper().strip() in _UNPROTECTED


def mark_protection_restore_pending(symbol: str, *, reason: str, now: float | None = None) -> dict[str, Any]:
    """Record a skipped stop restore. Not success. Does not flatten."""
    sym = str(symbol or "").upper().strip()
    rec = {
        "ts": float(now if now is not None else time.time()),
        "reason": str(reason or "")[:400],
        "symbol": sym,
        "status": "RESTORE_PENDING",
    }
    if sym:
        _RESTORE_PENDING[sym] = rec
        logger.error("PROTECTION_RESTORE_PENDING symbol=%s reason=%s", sym, rec["reason"])
    return rec


def clear_protection_restore_pending(symbol: str) -> None:
    _RESTORE_PENDING.pop(str(symbol or "").upper().strip(), None)


def protection_restore_pending_map() -> dict[str, dict[str, Any]]:
    return dict(_RESTORE_PENDING)


def is_protection_restore_pending(symbol: str) -> bool:
    return str(symbol or "").upper().strip() in _RESTORE_PENDING


def is_past_protection_deadline(fill_ts: float, *, now: float | None = None) -> bool:
    opened = float(fill_ts or 0.0)
    if opened <= 0:
        return False
    ts = float(now if now is not None else time.time())
    return (ts - opened) >= protection_deadline_s()


def local_stop_grace_s() -> float:
    return max(0.0, _env_float("V5_LOCAL_STOP_GRACE_S", 180.0))


def has_recent_local_stop(placed_ts: float, *, now: float | None = None) -> bool:
    grace = local_stop_grace_s()
    if grace <= 0.0 or float(placed_ts or 0.0) <= 0.0:
        return False
    ts = float(now if now is not None else time.time())
    return (ts - float(placed_ts)) <= grace


def protection_unknown_fail_limit() -> int:
    try:
        n = int(os.environ.get("V5_PROTECTION_UNKNOWN_FAILS", "3") or 3)
    except (TypeError, ValueError):
        n = 3
    return max(1, min(n, 20))


def note_protection_book_unknown(symbol: str, *, now: float | None = None) -> int:
    """Count one failed heartbeat. The same beat is not counted twice."""
    sym = str(symbol or "").upper().strip()
    ts = float(now if now is not None else time.time())
    if not sym:
        return 0
    prev = _BOOK_UNKNOWN_BEAT.get(sym)
    if prev is not None and abs(float(prev) - ts) <= 1e-9:
        return int(_BOOK_UNKNOWN_FAILS.get(sym, 0))
    _BOOK_UNKNOWN_BEAT[sym] = ts
    n = int(_BOOK_UNKNOWN_FAILS.get(sym, 0)) + 1
    _BOOK_UNKNOWN_FAILS[sym] = n
    return n


def clear_protection_book_unknown(symbol: str, *, state_dir: Any = None) -> None:
    sym = str(symbol or "").upper().strip()
    _BOOK_UNKNOWN_FAILS.pop(sym, None)
    _BOOK_UNKNOWN_BEAT.pop(sym, None)
    if state_dir is not None and not any_protection_unknown_due():
        try:
            from engine.live.risk_guards import release_protection_unknown_event_state
            release_protection_unknown_event_state(state_dir=state_dir)
        except Exception:
            logger.exception("[PROTECTION] failed to release REDUCE_ONLY after %s recovered", sym)


def any_protection_unknown_due() -> bool:
    limit = protection_unknown_fail_limit()
    return any(int(n) >= limit for n in _BOOK_UNKNOWN_FAILS.values())


def escalate_unconfirmed_protection(
    symbol: str,
    *,
    now: float | None = None,
    state_dir: Any = None,
    force: bool = False,
) -> int:
    """After several failed heartbeats, REDUCE_ONLY. Does not flatten."""
    fails = note_protection_book_unknown(symbol, now=now)
    sym = str(symbol or "").upper().strip()
    if not force and not protection_unknown_reduce_only_due(symbol):
        return fails
    logger.critical(
        "[%s] PROTECTION_BOOK_UNKNOWN fails=%s — REDUCE_ONLY, no flatten",
        sym,
        fails,
    )
    if state_dir:
        try:
            from engine.live.risk_guards import apply_protection_unknown_event_state
            apply_protection_unknown_event_state(state_dir=state_dir, symbol=symbol)
        except Exception:
            logger.exception("[%s] PROTECTION_BOOK_UNKNOWN reduce-only write failed", sym)
    return fails


def protection_unknown_reduce_only_due(symbol: str, *, now: float | None = None) -> bool:
    """True after consecutive failed heartbeats. Does not flatten."""
    _ = now
    sym = str(symbol or "").upper().strip()
    return int(_BOOK_UNKNOWN_FAILS.get(sym, 0)) >= protection_unknown_fail_limit()


def orders_for_symbol(rows: Any, symbol: str) -> Any:
    """Keep None as unknown. A list is filtered to one symbol."""
    if not isinstance(rows, list):
        return None
    sym = str(symbol or "").upper().strip()
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("symbol") or "").upper().strip() == sym:
            out.append(row)
    return out


def protection_book_known(open_orders: Any, open_algo_orders: Any) -> bool:
    """Both regular and algo books must return lists. None/timeout is UNKNOWN."""
    return isinstance(open_orders, list) and isinstance(open_algo_orders, list)


def open_in_progress_blocks_unprotected_flatten(*, inflight_open: bool, reserved: bool) -> bool:
    """An opening fill is not a naked position. Do not market-flatten it."""
    return bool(inflight_open or reserved)


def protection_fill_ts_for_deadline(
    *,
    cached_open_fill_ts: float,
    exchange_update_ts: float = 0.0,
    locally_closed_overridden: bool = False,
    now: float | None = None,
) -> float:
    """Local-close overridden by a live exchange position must not reuse the stale open stamp."""
    if locally_closed_overridden:
        upd = float(exchange_update_ts or 0.0)
        if upd > 1_000_000_000_000:
            upd = upd / 1000.0
        if upd > 1_000_000_000:
            return upd
        return float(now if now is not None else time.time())
    return float(cached_open_fill_ts or 0.0)


def unprotected_emergency_flatten(
    *,
    symbol: str,
    position_open: bool,
    has_protective: bool,
    book_known: bool,
    cached_open_fill_ts: float,
    now: float,
    local_stop_ts: float = 0.0,
    inflight_open: bool = False,
    reserved: bool = False,
    locally_closed_overridden: bool = False,
    exchange_update_ts: float = 0.0,
    close_unconfirmed: bool = False,
) -> tuple[bool, str]:
    """Heartbeat naked-stop flatten. Opening, or a fresh exchange fill, does not qualify."""
    if close_unconfirmed:
        return False, "CLOSE_UNCONFIRMED"
    if open_in_progress_blocks_unprotected_flatten(inflight_open=inflight_open, reserved=reserved):
        return False, "OPEN_IN_PROGRESS"
    fill_ts = protection_fill_ts_for_deadline(
        cached_open_fill_ts=cached_open_fill_ts,
        exchange_update_ts=exchange_update_ts,
        locally_closed_overridden=locally_closed_overridden,
        now=now,
    )
    return should_flatten_unprotected(
        symbol=symbol,
        position_open=position_open,
        has_protective=has_protective,
        fill_ts=fill_ts,
        now=now,
        book_known=book_known,
        local_stop_ts=local_stop_ts,
    )


def should_flatten_unprotected(
    *,
    symbol: str,
    position_open: bool,
    has_protective: bool,
    fill_ts: float,
    now: float | None = None,
    book_known: bool = True,
    local_stop_ts: float = 0.0,
) -> tuple[bool, str]:
    """Unprotected inventory cannot stay open past the deadline or overnight.

    Query timeout / failed book fetch is UNKNOWN, not naked. Flattening on
    UNKNOWN is how XMR 2026-08-30 10:20 was emergency-closed with a live stop.
    """
    if not position_open:
        return False, ""
    if has_protective or has_recent_local_stop(local_stop_ts, now=now):
        return False, ""
    if not book_known:
        return False, "ALGO_BOOK_UNKNOWN"
    ts = float(now if now is not None else time.time())
    if is_unprotected(symbol):
        return True, "UNPROTECTED_ACTIVE"
    if is_past_protection_deadline(fill_ts, now=ts):
        return True, "UNPROTECTED_DEADLINE"
    return False, ""


def blocks_new_cluster_risk() -> tuple[bool, str]:
    """Any live UNPROTECTED or unresolved protection liability freezes new risk."""
    if _UNPROTECTED:
        syms = ",".join(sorted(_UNPROTECTED))
        return True, f"UnprotectedOpenExists({syms})"
    if _LIABILITY:
        parts = [
            f"{sym}:{str((_LIABILITY.get(sym) or {}).get('status') or '')}"
            for sym in sorted(_LIABILITY)
        ]
        return True, f"ProtectionLiabilityExists({','.join(parts)})"
    return False, ""
