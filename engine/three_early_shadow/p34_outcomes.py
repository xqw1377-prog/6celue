"""P3.4 candidate outcome metrics: MAE, MFE, invalidation order, first-segment capture.

BTC direction only. RENDER/LTC/OP paths are never used as PnL evidence.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class PathPoint:
    arrival_ms: int
    close: float
    high: float
    low: float


@dataclass(frozen=True)
class CandidateOutcome:
    as_of_ms: int
    side: str
    action: str
    entry_price: float
    mae_pct: float | None
    mfe_pct: float | None
    net_mfe_minus_mae_pct: float | None
    first_segment_mfe_pct: float | None
    first_segment_capture: float | None
    invalidation_ms: int | None
    invalidation_before_mfe: bool | None
    end_return_pre_cost_pct: float | None
    end_return_after_fee_pct: float | None
    status: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def btc_path(rows, start_ms: int, end_ms: int) -> list[PathPoint]:
    out: list[PathPoint] = []
    for row in rows:
        if start_ms < row.arrival_time_ms <= end_ms:
            out.append(PathPoint(row.arrival_time_ms, row.close, row.high, row.low))
    return out


def _mae_mfe(points: list[PathPoint], *, side: str, entry: float) -> tuple[float, float]:
    if side == "DOWN":
        mae = max((p.high - entry) / entry for p in points)
        mfe = max((entry - p.low) / entry for p in points)
    else:
        mae = max((entry - p.low) / entry for p in points)
        mfe = max((p.high - entry) / entry for p in points)
    return max(0.0, mae), max(0.0, mfe)


def _first_invalidation(
    points: list[PathPoint],
    *,
    side: str,
    invalidation: float | None,
) -> int | None:
    if invalidation is None:
        return None
    for point in points:
        if side == "DOWN" and point.close > invalidation:
            return point.arrival_ms
        if side == "UP" and point.close < invalidation:
            return point.arrival_ms
    return None


def evaluate_candidate_outcome(
    *,
    as_of_ms: int,
    side: str,
    action: str,
    entry_price: float,
    invalidation: float | None,
    btc_rows,
    horizon_ms: int,
    first_segment_ms: int,
    fee_pct: float,
    valid_space_pct: float,
) -> CandidateOutcome:
    if side not in {"UP", "DOWN"} or entry_price <= 0:
        return CandidateOutcome(
            as_of_ms, side, action, entry_price, None, None, None, None, None,
            None, None, None, None, "NOT_EVALUATED", "non-directional or missing price",
        )
    window = btc_path(btc_rows, as_of_ms, as_of_ms + horizon_ms)
    if not window:
        return CandidateOutcome(
            as_of_ms, side, action, entry_price, None, None, None, None, None,
            None, None, None, None, "NOT_EVALUATED", "no forward BTC bars in horizon",
        )
    mae, mfe = _mae_mfe(window, side=side, entry=entry_price)
    first = [p for p in window if p.arrival_ms <= as_of_ms + first_segment_ms]
    first_mfe = _mae_mfe(first, side=side, entry=entry_price)[1] if first else None
    capture = None if first_mfe is None or mfe <= 0 else round(first_mfe / mfe, 6)
    inv_ms = _first_invalidation(window, side=side, invalidation=invalidation)
    mfe_time = None
    if side == "DOWN":
        target = entry_price * (1.0 - max(mfe, 1e-12))
        mfe_time = next((p.arrival_ms for p in window if p.low <= target), None)
    else:
        target = entry_price * (1.0 + mfe)
        mfe_time = next((p.arrival_ms for p in window if p.high >= target), None)
    inv_before = None if inv_ms is None or mfe_time is None else inv_ms < mfe_time
    last = window[-1].close
    end_ret = (entry_price - last) / entry_price if side == "DOWN" else (last - entry_price) / entry_price
    return CandidateOutcome(
        as_of_ms=as_of_ms,
        side=side,
        action=action,
        entry_price=entry_price,
        mae_pct=round(mae * 100, 6),
        mfe_pct=round(mfe * 100, 6),
        net_mfe_minus_mae_pct=round((mfe - mae) * 100, 6),
        first_segment_mfe_pct=None if first_mfe is None else round(first_mfe * 100, 6),
        first_segment_capture=capture,
        invalidation_ms=inv_ms,
        invalidation_before_mfe=inv_before,
        end_return_pre_cost_pct=round(end_ret * 100, 6),
        end_return_after_fee_pct=round((end_ret - fee_pct) * 100, 6),
        status="EVALUATED",
        detail="BTC_DIRECTION_ONLY",
    )


def median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0
