"""Heartbeat incident state: order/position API down must not locally declare closed.

UNKNOWN books are not empty books. A failed fetch must not flatten, restore,
or write a close into the ledger.
"""
from __future__ import annotations

import os
import time
from typing import Any

ORDER_OK = "OK"
ORDER_UNKNOWN = "UNKNOWN"
POSITION_OK = "OK"
POSITION_UNKNOWN = "UNKNOWN"

_ORDER: dict[str, dict[str, Any]] = {}
_POSITION: dict[str, Any] = {"state": POSITION_OK, "ts": 0.0, "error": ""}


def _ttl_s() -> float:
    try:
        v = float(os.environ.get("V5_INCIDENT_TTL_S", "90") or 90)
    except (TypeError, ValueError):
        v = 90.0
    return v if v > 0 else 90.0


def reset_for_tests() -> None:
    _ORDER.clear()
    _POSITION["state"] = POSITION_OK
    _POSITION["ts"] = 0.0
    _POSITION["error"] = ""


def note_order_ok(symbol: str, *, now: float | None = None) -> None:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    _ORDER[sym] = {"state": ORDER_OK, "ts": float(now if now is not None else time.time()), "error": ""}


def note_order_unknown(symbol: str, error: str = "", *, now: float | None = None) -> None:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    _ORDER[sym] = {
        "state": ORDER_UNKNOWN,
        "ts": float(now if now is not None else time.time()),
        "error": str(error or "ORDER_API_UNKNOWN")[:400],
    }


def note_position_ok(*, now: float | None = None) -> None:
    _POSITION["state"] = POSITION_OK
    _POSITION["ts"] = float(now if now is not None else time.time())
    _POSITION["error"] = ""


def note_position_unknown(error: str = "", *, now: float | None = None) -> None:
    _POSITION["state"] = POSITION_UNKNOWN
    _POSITION["ts"] = float(now if now is not None else time.time())
    _POSITION["error"] = str(error or "POSITION_API_UNKNOWN")[:400]


def _active(state: str, ts: float, *, now: float) -> bool:
    if str(state) not in {ORDER_UNKNOWN, POSITION_UNKNOWN}:
        return False
    last = float(ts or 0.0)
    if last <= 0:
        return True
    return (now - last) <= _ttl_s()


def order_api_down(symbol: str, *, now: float | None = None) -> bool:
    rec = _ORDER.get(str(symbol or "").upper().strip()) or {}
    ts = float(now if now is not None else time.time())
    return _active(str(rec.get("state") or ""), float(rec.get("ts") or 0.0), now=ts)


def position_api_down(*, now: float | None = None) -> bool:
    ts = float(now if now is not None else time.time())
    return _active(str(_POSITION.get("state") or ""), float(_POSITION.get("ts") or 0.0), now=ts)


def may_declare_local_flat(symbol: str, *, now: float | None = None) -> tuple[bool, str]:
    """False when a fetch incident would make 'flat' an invented close."""
    ts = float(now if now is not None else time.time())
    if position_api_down(now=ts):
        return False, f"POSITION_API_UNKNOWN:{_POSITION.get('error') or 'down'}"
    rec = _ORDER.get(str(symbol or "").upper().strip()) or {}
    if _active(str(rec.get("state") or ""), float(rec.get("ts") or 0.0), now=ts):
        return False, f"ORDER_API_UNKNOWN:{rec.get('error') or 'down'}"
    return True, ""


def may_restore_protective(symbol: str, *, now: float | None = None) -> tuple[bool, str]:
    """UNKNOWN books are not open books. Never hang a stop from stale local state."""
    ok, why = may_declare_local_flat(symbol, now=now)
    if not ok:
        return False, why
    return True, ""


def blocks_new_open(symbol: str = "", *, now: float | None = None) -> tuple[bool, str]:
    """UNKNOWN occupies risk budget until an explicit OK. TTL does not clear it.

    Flatten-hold may age out; new risk must not. Same-symbol opens stay blocked
    while the last note is UNKNOWN.
    """
    del now  # occupancy does not expire; callers keep a now kw for symmetry.
    if str(_POSITION.get("state") or "") == POSITION_UNKNOWN:
        return True, f"POSITIONS_UNKNOWN:{_POSITION.get('error') or 'down'}"
    rec = _ORDER.get(str(symbol or "").upper().strip()) or {}
    if str(rec.get("state") or "") == ORDER_UNKNOWN:
        return True, f"PROTECTION_UNKNOWN:{rec.get('error') or 'down'}"
    return False, ""


def authoritative_open_for_restore(
    symbol: str,
    *,
    locally_closed: bool,
    exchange_amt: float | None,
    now: float | None = None,
) -> tuple[bool, str]:
    """Restore only against a live-authoritative open, never a stale UNKNOWN cache."""
    if locally_closed:
        return False, "LOCAL_CLOSED"
    ok, why = may_restore_protective(symbol, now=now)
    if not ok:
        return False, why
    if exchange_amt is None:
        return False, "NO_AUTHORITATIVE_ROW"
    try:
        amt = float(exchange_amt)
    except (TypeError, ValueError):
        return False, "NO_AUTHORITATIVE_ROW"
    if abs(amt) <= 1e-12:
        return False, "EXCHANGE_FLAT"
    return True, ""
