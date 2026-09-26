"""P3.4 time-consistent extension layers at a decision clock.

Three independent reports:
- confirmed_15m_extension: last complete 15m bar only
- developing_15m_extension_as_of: incomplete 15m bucket using 3m bars <= as_of
- lower_timeframe_path_extension: 3m path from registered origin
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.three_early_shadow.p3_diagnostic import CrossMarketBar, CompactBar, aggregate_complete, _atr_context
from engine.three_early_shadow.p33_extension_origin import (
    build_origin_state_causal,
    extension_score_from_origin,
)


@dataclass(frozen=True)
class TimeLayerReport:
    as_of_ms: int
    last_confirmed_15m_end_ms: int | None
    developing_bucket_start_ms: int | None
    developing_3m_count: int
    confirmed_15m_score: float
    developing_15m_score: float
    lower_tf_path_score: float
    developing_minus_confirmed: float
    developing_contribution_note: str
    origin_registered_at_ms: int | None
    origin_cumulative_atr: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _developing_15m(
    rows: tuple[CrossMarketBar, ...],
    *,
    as_of_ms: int,
) -> CompactBar | None:
    width = 15 * 60 * 1000
    start = (as_of_ms // width) * width
    chunk = [
        row for row in rows
        if start <= row.open_time_ms < start + width and row.arrival_time_ms <= as_of_ms
    ]
    if not chunk:
        return None
    chunk = sorted(chunk, key=lambda item: item.open_time_ms)
    return CompactBar(
        start_ms=start,
        end_ms=start + width,
        available_at_ms=max(item.arrival_time_ms for item in chunk),
        open=chunk[0].open,
        high=max(item.high for item in chunk),
        low=min(item.low for item in chunk),
        close=chunk[-1].close,
        volume=sum(item.volume for item in chunk),
        count=len(chunk),
    )


def report_time_layers(
    rows: tuple[CrossMarketBar, ...],
    *,
    as_of_ms: int,
    side: str,
    params: dict[str, Any],
) -> TimeLayerReport:
    visible = [row for row in rows if row.arrival_time_ms <= as_of_ms]
    confirmed = aggregate_complete(visible, as_of_ms=as_of_ms, width_ms=15 * 60 * 1000)
    developing = _developing_15m(tuple(visible), as_of_ms=as_of_ms)
    last_end = confirmed[-1].end_ms if confirmed else None
    confirmed_as_of = last_end or as_of_ms
    origin_c = build_origin_state_causal(confirmed, side=side, as_of_ms=confirmed_as_of, params=params)
    atr_c = _atr_context(confirmed, float(params["effective_atr_median_floor"]))[1]
    score_c, _ = extension_score_from_origin(origin_c, atr=atr_c, params=params)

    mixed = list(confirmed)
    if developing is not None and (not confirmed or developing.start_ms != confirmed[-1].start_ms):
        mixed.append(developing)
    origin_d = build_origin_state_causal(mixed, side=side, as_of_ms=as_of_ms, params=params)
    atr_d = _atr_context(mixed, float(params["effective_atr_median_floor"]))[1]
    score_d, _ = extension_score_from_origin(origin_d, atr=atr_d, params=params)

    # 3m path: origin cumulative uses 15m state; lower-tf displacement from origin price to last 3m close.
    last3 = visible[-1] if visible else None
    lower = 0.0
    cum_atr = origin_d.cumulative_displacement_atr if origin_d else None
    if origin_d and last3 and atr_d:
        if side == "DOWN":
            disp = max(0.0, origin_d.origin_price - last3.close) / max(atr_d, 1e-9)
        else:
            disp = max(0.0, last3.close - origin_d.origin_price) / max(atr_d, 1e-9)
        lower = round(100.0 * min(1.0, 0.5 * min(1.0, disp / 3.0) + 0.5 * min(1.0, disp / 4.0)), 6)
    note = (
        "developing 3m after last confirmed 15m close is included in developing_15m_score; "
        "origin cumulative path is independent and may already be saturated"
    )
    return TimeLayerReport(
        as_of_ms=as_of_ms,
        last_confirmed_15m_end_ms=last_end,
        developing_bucket_start_ms=developing.start_ms if developing else None,
        developing_3m_count=developing.count if developing else 0,
        confirmed_15m_score=score_c,
        developing_15m_score=score_d,
        lower_tf_path_score=lower,
        developing_minus_confirmed=round(score_d - score_c, 6),
        developing_contribution_note=note,
        origin_registered_at_ms=origin_d.registered_at_ms if origin_d else None,
        origin_cumulative_atr=None if cum_atr is None else round(cum_atr, 6),
    )
