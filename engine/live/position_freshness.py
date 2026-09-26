"""Position snapshot freshness: sample time beats log-write time.

A cached or delayed holding row must not overlay a newer close fill.
"""
from __future__ import annotations

from typing import Any


def _sec(ts: Any) -> float:
    try:
        v = float(ts or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if v > 1e12:
        v /= 1000.0
    return v if v > 0 else 0.0


def exchange_amt(row: dict[str, Any] | None) -> float:
    if not isinstance(row, dict):
        return 0.0
    try:
        return abs(float(row.get("positionAmt") or row.get("position_amt") or 0.0))
    except (TypeError, ValueError):
        return 0.0


def stale_open_vs_close(
    *,
    exchange_update_ts: float = 0.0,
    sampled_at: float = 0.0,
    close_ts: float = 0.0,
    slack_s: float = 0.05,
) -> bool:
    """True when an 'open' row is older than a confirmed close."""
    close_s = _sec(close_ts)
    if close_s <= 0:
        return False
    upd_s = _sec(exchange_update_ts)
    fetch_s = _sec(sampled_at)
    slack = max(0.0, float(slack_s or 0.0))
    if upd_s > 0 and (upd_s + slack) < close_s:
        return True
    if fetch_s > 0 and (fetch_s + slack) < close_s:
        return True
    if upd_s <= 0 and fetch_s <= 0:
        # No sample clock: an open row after a local close is not newer evidence.
        return True
    return False


def locally_closed(*, close_ts: float = 0.0, open_ts: float = 0.0) -> bool:
    c = _sec(close_ts)
    o = _sec(open_ts)
    return c > 0 and c + 1e-9 >= o


def discard_stale_open_row(
    row: dict[str, Any] | None,
    *,
    close_ts: float = 0.0,
    open_ts: float = 0.0,
) -> tuple[dict[str, Any] | None, str]:
    """Drop a holding row that cannot override a newer close fill."""
    if not locally_closed(close_ts=close_ts, open_ts=open_ts):
        return row, "not_locally_closed"
    if exchange_amt(row) <= 1e-12:
        return None, "flat_or_missing"
    if stale_open_vs_close(
        exchange_update_ts=float((row or {}).get("updateTime") or (row or {}).get("update_time") or 0.0),
        sampled_at=float((row or {}).get("_sampled_at") or 0.0),
        close_ts=close_ts,
    ):
        return None, "STALE_OPEN_BEFORE_CLOSE"
    return row, "exchange_newer_than_close"
