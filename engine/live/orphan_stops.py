"""Decide whether leftover algo/stop orders on a symbol may be cancelled.

A delayed exchange_positions snapshot is not proof the symbol is flat.
Cancelling then deletes a live protective stop (E4).
"""
from __future__ import annotations

from typing import Any


def orphan_sweep_grace_s(env_get: Any | None = None) -> float:
    import os

    getter = env_get or os.environ.get
    try:
        v = float(getter("V5_ORPHAN_STOP_GRACE_S", "180") or 180)
    except (TypeError, ValueError):
        v = 180.0
    return v if v > 0 else 180.0


def should_cancel_orphan_protective(
    *,
    book_authoritative: bool,
    exchange_qty: float | None,
    local_position_open: bool = False,
    last_open_fill_ts: float = 0.0,
    last_stop_placed_ts: float = 0.0,
    has_reservation: bool = False,
    inflight_open: bool = False,
    now: float = 0.0,
    grace_s: float | None = None,
) -> tuple[bool, str]:
    """Return (cancel, reason).

    exchange_qty is None when the per-symbol position query failed (UNKNOWN).
    Only cancel when a live query shows flat AND no local/in-flight claim.
    """
    if not book_authoritative:
        return False, "BOOK_NOT_AUTHORITATIVE"
    if exchange_qty is None:
        return False, "POSITION_QUERY_UNKNOWN"
    try:
        qty = float(exchange_qty)
    except (TypeError, ValueError):
        return False, "POSITION_QUERY_UNKNOWN"
    if abs(qty) > 1e-12:
        return False, "EXCHANGE_HAS_POSITION"
    if local_position_open:
        return False, "LOCAL_POSITION_OPEN"
    if has_reservation or inflight_open:
        return False, "INFLIGHT_OPEN"
    grace = float(grace_s if grace_s is not None else orphan_sweep_grace_s())
    ts = float(now or 0.0)
    if last_open_fill_ts > 0 and ts > 0 and (ts - float(last_open_fill_ts)) <= grace:
        return False, "RECENT_FILL_GRACE"
    if last_stop_placed_ts > 0 and ts > 0 and (ts - float(last_stop_placed_ts)) <= grace:
        return False, "RECENT_STOP_GRACE"
    return True, "FLAT_CONFIRMED"
