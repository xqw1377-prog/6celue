"""P3.1 per-symbol release path and extension diagnostics.

Records release origin, displacement, duration, and distance to invalidation
using only data visible at each checkpoint. Future-path ratios are excluded
from runtime extension; they may appear only as evaluation labels.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from statistics import median
from typing import Any

from engine.three_early_shadow.p3_diagnostic import (
    CrossMarketBar,
    aggregate_complete,
    _atr_context,
    _structure_context,
)


@dataclass(frozen=True)
class ReleaseOrigin:
    side: str
    registered_at_ms: int
    origin_price: float
    registered_support: float | None
    registered_resistance: float | None
    detection_method: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PathSnapshot:
    symbol: str
    as_of_ms: int
    side: str
    current_price: float
    release_origin: ReleaseOrigin | None
    displacement_atr: float | None
    duration_minutes: int | None
    distance_to_invalidation_atr: float | None
    invalidation_level: float | None
    extension_components: dict[str, float]
    extension_score: float
    phase_hint: str
    evaluation_only_future_move_pct: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "release_origin": self.release_origin.to_dict() if self.release_origin else None,
        }


def _find_release_origin(
    bars15: list,
    *,
    params: dict[str, Any],
    side: str,
) -> ReleaseOrigin | None:
    """Most recent operational break before ``as_of`` (current wave, not first ever)."""
    threshold = float(params["operational_breakout_atr"])
    for idx in range(len(bars15) - 1, 16, -1):
        history = bars15[idx - 16:idx]
        current = bars15[idx]
        ranges = [
            max(bar.high - bar.low, abs(bar.close - bar.open))
            for bar in bars15[max(0, idx - 32):idx]
        ]
        atr = max(median(ranges) * float(params["effective_atr_median_floor"]), 1e-9)
        support = min(bar.low for bar in history)
        resistance = max(bar.high for bar in history)
        if side == "DOWN" and current.close < support - threshold * atr:
            return ReleaseOrigin(
                side="DOWN",
                registered_at_ms=current.end_ms,
                origin_price=current.close,
                registered_support=support,
                registered_resistance=resistance,
                detection_method="OPERATIONAL_SUPPORT_BREAK",
            )
        if side == "UP" and current.close > resistance + threshold * atr:
            return ReleaseOrigin(
                side="UP",
                registered_at_ms=current.end_ms,
                origin_price=current.close,
                registered_support=support,
                registered_resistance=resistance,
                detection_method="OPERATIONAL_RESISTANCE_BREAK",
            )
    return None


def _extension_for_symbol(
    bars15: list,
    *,
    side: str,
    effective_atr: float,
    origin: ReleaseOrigin | None,
) -> tuple[float, dict[str, float], str]:
    if not bars15 or origin is None:
        return 0.0, {}, "NO_ORIGIN"
    current = bars15[-1]
    if side == "DOWN":
        displacement = max(0.0, origin.origin_price - current.close)
        # Short invalidation is above: registered resistance at wave context.
        invalidation = origin.registered_resistance
        dist_inv = max(0.0, invalidation - current.close) if invalidation else 0.0
    else:
        displacement = max(0.0, current.close - origin.origin_price)
        invalidation = origin.registered_support
        dist_inv = max(0.0, current.close - invalidation) if invalidation else 0.0
    disp_atr = displacement / max(effective_atr, 1e-9)
    dist_atr = dist_inv / max(effective_atr, 1e-9)
    duration_min = max(0, (current.end_ms - origin.registered_at_ms) // 60000)
    recent = bars15[-8:]
    ema = sum(bar.close for bar in recent) / len(recent)
    distance_from_value = min(1.0, abs(current.close - ema) / (3.0 * effective_atr))
    cumulative = min(1.0, displacement / (4.0 * effective_atr))
    components = {
        "displacement_atr": round(disp_atr, 6),
        "duration_minutes": float(duration_min),
        "distance_to_invalidation_atr": round(dist_atr, 6),
        "distance_from_value": round(distance_from_value, 6),
        "cumulative_from_origin": round(cumulative, 6),
    }
    raw = 100.0 * (
        0.30 * min(1.0, disp_atr / 3.0)
        + 0.25 * cumulative
        + 0.20 * distance_from_value
        + 0.15 * min(1.0, duration_min / 60.0)
        + 0.10 * min(1.0, dist_atr / 2.0)
    )
    if duration_min <= 15 and disp_atr < 1.0:
        phase = "RELEASE"
    elif dist_atr < 0.5:
        phase = "EXTENDED"
    else:
        phase = "EXPANSION"
    return round(raw, 6), components, phase


def path_snapshot(
    symbol: str,
    rows: tuple[CrossMarketBar, ...],
    *,
    as_of_ms: int,
    side: str,
    params: dict[str, Any],
    future_end_ms: int | None = None,
) -> PathSnapshot:
    visible = [r for r in rows if r.arrival_time_ms <= as_of_ms]
    current_price = visible[-1].close if visible else 0.0
    bars15 = aggregate_complete(visible, as_of_ms=as_of_ms, width_ms=15 * 60 * 1000)
    _, effective_atr, _ = _atr_context(bars15, float(params["effective_atr_median_floor"]))
    structure = _structure_context(
        bars15, effective_atr, float(params["operational_breakout_atr"]),
    )
    origin = _find_release_origin(bars15, params=params, side=side)
    ext_score, ext_comp, phase = _extension_for_symbol(
        bars15, side=side, effective_atr=effective_atr, origin=origin,
    )
    invalidation = structure["support"] if side == "UP" else structure["resistance"]
    disp_atr = ext_comp.get("displacement_atr")
    dist_atr = ext_comp.get("distance_to_invalidation_atr")
    duration = int(ext_comp.get("duration_minutes", 0)) if ext_comp else None
    future_move = None
    if future_end_ms and origin and visible:
        future = [r for r in rows if as_of_ms < r.arrival_time_ms <= future_end_ms]
        if future and side == "DOWN":
            future_move = round((visible[-1].close - future[-1].close) / visible[-1].close * 100, 4)
        elif future and side == "UP":
            future_move = round((future[-1].close - visible[-1].close) / visible[-1].close * 100, 4)
    return PathSnapshot(
        symbol=symbol,
        as_of_ms=as_of_ms,
        side=side,
        current_price=current_price,
        release_origin=origin,
        displacement_atr=disp_atr,
        duration_minutes=duration,
        distance_to_invalidation_atr=dist_atr,
        invalidation_level=float(invalidation) if invalidation is not None else None,
        extension_components=ext_comp,
        extension_score=ext_score,
        phase_hint=phase,
        evaluation_only_future_move_pct=future_move,
    )
