"""Clarified release-path time accounting for diagnostic reports.

Reports decision clock, last valid market bar, release origin, and elapsed
intervals separately. Does not reset release origin on every new low.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.three_early_shadow.p3_diagnostic import CrossMarketBar, aggregate_complete
from engine.three_early_shadow.p31_path_diagnosis import _find_release_origin, _atr_context


@dataclass(frozen=True)
class PathTimeAudit:
    symbol: str
    decision_as_of_ms: int
    last_market_bar_close_ms: int
    last_market_bar_open_ms: int
    completed_15m_bars_visible: int
    release_origin_registered_at_ms: int | None
    release_origin_price: float | None
    elapsed_decision_minus_origin_ms: int | None
    elapsed_market_close_minus_origin_ms: int | None
    elapsed_decision_minus_origin_minutes: float | None
    elapsed_market_close_minus_origin_minutes: float | None
    duration_field_legacy_minutes: int | None
    time_basis_note: str
    origin_reset_policy: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def audit_path_times(
    symbol: str,
    rows: tuple[CrossMarketBar, ...],
    *,
    as_of_ms: int,
    side: str,
    params: dict[str, Any],
) -> PathTimeAudit:
    visible = [r for r in rows if r.arrival_time_ms <= as_of_ms]
    bars15 = aggregate_complete(visible, as_of_ms=as_of_ms, width_ms=15 * 60 * 1000)
    last_close = bars15[-1].end_ms if bars15 else 0
    last_open = bars15[-1].start_ms if bars15 else 0
    origin = _find_release_origin(bars15, params=params, side=side) if bars15 else None
    elapsed_decision = (as_of_ms - origin.registered_at_ms) if origin else None
    elapsed_market = (last_close - origin.registered_at_ms) if origin else None
    legacy_min = int(elapsed_market // 60000) if elapsed_market is not None else None
    return PathTimeAudit(
        symbol=symbol,
        decision_as_of_ms=as_of_ms,
        last_market_bar_close_ms=last_close,
        last_market_bar_open_ms=last_open,
        completed_15m_bars_visible=len(bars15),
        release_origin_registered_at_ms=origin.registered_at_ms if origin else None,
        release_origin_price=origin.origin_price if origin else None,
        elapsed_decision_minus_origin_ms=elapsed_decision,
        elapsed_market_close_minus_origin_ms=elapsed_market,
        elapsed_decision_minus_origin_minutes=(
            round(elapsed_decision / 60000.0, 3) if elapsed_decision is not None else None
        ),
        elapsed_market_close_minus_origin_minutes=(
            round(elapsed_market / 60000.0, 3) if elapsed_market is not None else None
        ),
        duration_field_legacy_minutes=legacy_min,
        time_basis_note=(
            "decision_as_of may fall inside an incomplete 15m bucket; "
            "market_close uses last complete 15m bar end; legacy duration used bar-close delta only"
        ),
        origin_reset_policy=(
            "HOLD: most_recent_break_without_pullback_confirmation_not_validated; "
            "requires independent pullback/compression rule before reset (P3.2)"
        ),
    )
