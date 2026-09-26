"""P3.3 Extension origin candidate model — parallel to P3 formula, not a replacement.

Causal rules:
- New highs/lows update wave extremes only; they do NOT reset the registered origin.
- Pullback/compression require visible confirmation; occurrence and confirmation times differ.
- Local push segments may be marked while parent cumulative path is retained.
- BTC portfolio and per-symbol positions are computed separately.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Any

from engine.three_early_shadow.p3_diagnostic import CrossMarketBar, aggregate_complete, _atr_context

P33_ORIGIN_VERSION = "extension-origin-candidate-v1-20260911"


def _hash(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class LocalSegment:
    segment_id: str
    parent_origin_ms: int
    occurrence_ms: int
    confirmed_ms: int
    start_price: float
    local_extreme: float
    displacement_atr: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PullbackEvent:
    occurrence_ms: int
    confirmed_ms: int | None
    depth_atr: float
    confirmed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CompressionEvent:
    occurrence_ms: int
    confirmed_ms: int | None
    range_ratio: float
    confirmed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OriginState:
    side: str
    registered_at_ms: int
    occurrence_ms: int
    origin_price: float
    wave_extreme: float
    registered_support: float
    registered_resistance: float
    cumulative_displacement_atr: float
    local_segments: list[LocalSegment] = field(default_factory=list)
    pullbacks: list[PullbackEvent] = field(default_factory=list)
    compressions: list[CompressionEvent] = field(default_factory=list)
    reset_events: list[dict[str, Any]] = field(default_factory=list)
    input_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "local_segments": [s.to_dict() for s in self.local_segments],
            "pullbacks": [p.to_dict() for p in self.pullbacks],
            "compressions": [c.to_dict() for c in self.compressions],
        }


@dataclass(frozen=True)
class PositionDiagnostic:
    symbol: str
    layer: str
    as_of_ms: int
    side: str
    origin: OriginState | None
    current_price: float
    displacement_atr: float
    distance_to_invalidation_atr: float
    extension_score: float
    phase_hint: str
    block_extension: bool
    p3_extension_score: float | None
    model_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "origin": self.origin.to_dict() if self.origin else None,
        }


def _effective_atr(bars15: list, floor: float) -> float:
    _, eff, _ = _atr_context(bars15, floor)
    return eff


def _detect_origin_bar(
    bars15: list,
    *,
    side: str,
    params: dict[str, Any],
) -> tuple[int, float, float, float] | None:
    threshold = float(params["operational_breakout_atr"])
    floor = float(params["effective_atr_median_floor"])
    for idx in range(17, len(bars15)):
        history = bars15[idx - 16:idx]
        current = bars15[idx]
        ranges = [
            max(b.high - b.low, abs(b.close - b.open))
            for b in bars15[max(0, idx - 32):idx]
        ]
        atr = max(median(ranges) * floor, 1e-9)
        support = min(b.low for b in history)
        resistance = max(b.high for b in history)
        if side == "DOWN" and current.close < support - threshold * atr:
            return current.end_ms, current.close, support, resistance
        if side == "UP" and current.close > resistance + threshold * atr:
            return current.end_ms, current.close, support, resistance
    return None


def build_origin_state_causal(
    bars15: list,
    *,
    side: str,
    as_of_ms: int,
    params: dict[str, Any],
) -> OriginState | None:
    """Walk bars in time order up to as_of; never use future bars for decisions."""
    if not bars15:
        return None
    floor = float(params["effective_atr_median_floor"])
    pb_atr = float(params["pullback_confirm_atr"])
    pb_bars = int(params["pullback_confirm_bars"])
    comp_ratio = float(params["compression_range_ratio"])
    comp_bars = int(params["compression_confirm_bars"])
    push_min = float(params["local_push_min_atr"])

    origin: OriginState | None = None
    pending_pb: PullbackEvent | None = None
    pending_comp: CompressionEvent | None = None

    for idx in range(17, len(bars15)):
        bar = bars15[idx]
        if bar.end_ms > as_of_ms:
            break
        atr = _effective_atr(bars15[: idx + 1], floor)
        if origin is None:
            hit = _detect_origin_bar(bars15[: idx + 1], side=side, params=params)
            if hit:
                reg_ms, price, sup, res = hit
                origin = OriginState(
                    side=side,
                    registered_at_ms=reg_ms,
                    occurrence_ms=reg_ms,
                    origin_price=price,
                    wave_extreme=price,
                    registered_support=sup,
                    registered_resistance=res,
                    cumulative_displacement_atr=0.0,
                )
            continue
        cur = bar.close
        if side == "DOWN":
            if cur < origin.wave_extreme:
                origin.wave_extreme = cur
            origin.cumulative_displacement_atr = max(
                origin.cumulative_displacement_atr,
                (origin.origin_price - origin.wave_extreme) / atr,
            )
            rebound = cur - origin.wave_extreme
            if rebound >= pb_atr * atr and pending_pb is None:
                pending_pb = PullbackEvent(bar.end_ms, None, rebound / atr, False)
            if pending_pb and not pending_pb.confirmed:
                if bar.end_ms - pending_pb.occurrence_ms >= pb_bars * 15 * 60 * 1000:
                    pending_pb.confirmed_ms = bar.end_ms
                    pending_pb.confirmed = True
                    origin.pullbacks.append(pending_pb)
                    pending_pb = None
            if params.get("reset_requires_structure_reclaim") and cur > origin.registered_support:
                origin.reset_events.append({
                    "ms": bar.end_ms, "reason": "STRUCTURE_RECLAIM", "level": origin.registered_support,
                })
                origin = None
                pending_pb = None
                continue
        else:
            if cur > origin.wave_extreme:
                origin.wave_extreme = cur
            origin.cumulative_displacement_atr = max(
                origin.cumulative_displacement_atr,
                (origin.wave_extreme - origin.origin_price) / atr,
            )
            pullback = origin.wave_extreme - cur
            if pullback >= pb_atr * atr and pending_pb is None:
                pending_pb = PullbackEvent(bar.end_ms, None, pullback / atr, False)
            if pending_pb and not pending_pb.confirmed:
                if bar.end_ms - pending_pb.occurrence_ms >= pb_bars * 15 * 60 * 1000:
                    pending_pb.confirmed_ms = bar.end_ms
                    pending_pb.confirmed = True
                    origin.pullbacks.append(pending_pb)
                    pending_pb = None
            if params.get("reset_requires_structure_reclaim") and cur < origin.registered_resistance:
                origin.reset_events.append({
                    "ms": bar.end_ms, "reason": "STRUCTURE_RECLAIM", "level": origin.registered_resistance,
                })
                origin = None
                pending_pb = None
                continue

        recent = bars15[max(0, idx - comp_bars): idx + 1]
        if len(recent) >= comp_bars:
            ranges = [b.high - b.low for b in recent]
            med = median(ranges[:-1]) if len(ranges) > 1 else ranges[0]
            ratio = ranges[-1] / max(med, 1e-9)
            if ratio <= comp_ratio and pending_comp is None:
                pending_comp = CompressionEvent(bar.end_ms, None, ratio, False)
            if pending_comp and not pending_comp.confirmed:
                if bar.end_ms - pending_comp.occurrence_ms >= comp_bars * 15 * 60 * 1000:
                    pending_comp.confirmed_ms = bar.end_ms
                    pending_comp.confirmed = True
                    origin.compressions.append(pending_comp)
                    if origin.cumulative_displacement_atr >= push_min:
                        seg = LocalSegment(
                            segment_id=_hash((origin.registered_at_ms, bar.end_ms))[:12],
                            parent_origin_ms=origin.registered_at_ms,
                            occurrence_ms=pending_comp.occurrence_ms,
                            confirmed_ms=bar.end_ms,
                            start_price=origin.wave_extreme,
                            local_extreme=cur,
                            displacement_atr=abs(cur - origin.wave_extreme) / atr,
                        )
                        origin.local_segments.append(seg)
                    pending_comp = None

    if origin:
        origin.input_hash = _hash({
            "as_of_ms": as_of_ms,
            "side": side,
            "registered_at_ms": origin.registered_at_ms,
            "wave_extreme": origin.wave_extreme,
            "segments": len(origin.local_segments),
        })
    return origin


def extension_score_from_origin(origin: OriginState | None, *, atr: float, params: dict[str, Any]) -> tuple[float, str]:
    if origin is None:
        return 0.0, "NO_ORIGIN"
    disp = origin.cumulative_displacement_atr
    duration_factor = min(1.0, len(origin.local_segments) * 0.2 + 0.2)
    pb_factor = 0.15 * len(origin.pullbacks)
    score = 100.0 * min(1.0, 0.5 * min(1.0, disp / 3.0) + 0.35 * duration_factor + pb_factor)
    if disp < 0.5:
        phase = "RELEASE"
    elif disp < 2.0:
        phase = "EXPANSION"
    else:
        phase = "EXTENDED"
    block = score >= float(params.get("extension_block_score", 70.0))
    return round(score, 6), phase if not block else "EXTENDED"


def diagnose_position(
    symbol: str,
    rows: tuple[CrossMarketBar, ...],
    *,
    as_of_ms: int,
    side: str,
    layer: str,
    params: dict[str, Any],
    p3_extension_score: float | None = None,
) -> PositionDiagnostic:
    visible = [r for r in rows if r.arrival_time_ms <= as_of_ms]
    price = visible[-1].close if visible else 0.0
    bars15 = aggregate_complete(visible, as_of_ms=as_of_ms, width_ms=15 * 60 * 1000)
    atr = _effective_atr(bars15, float(params["effective_atr_median_floor"]))
    origin = build_origin_state_causal(bars15, side=side, as_of_ms=as_of_ms, params=params)
    ext_score, phase = extension_score_from_origin(origin, atr=atr, params=params)
    if side == "DOWN" and origin:
        inv = origin.registered_resistance
        dist = max(0.0, inv - price) / max(atr, 1e-9)
        disp = max(0.0, origin.origin_price - price) / max(atr, 1e-9)
    elif side == "UP" and origin:
        inv = origin.registered_support
        dist = max(0.0, price - inv) / max(atr, 1e-9)
        disp = max(0.0, price - origin.origin_price) / max(atr, 1e-9)
    else:
        inv = 0.0
        dist = 0.0
        disp = 0.0
    block = ext_score >= float(params.get("extension_block_score", 70.0))
    if p3_extension_score is not None and p3_extension_score >= float(params.get("extension_block_score", 70.0)):
        block = True
    return PositionDiagnostic(
        symbol=symbol,
        layer=layer,
        as_of_ms=as_of_ms,
        side=side,
        origin=origin,
        current_price=price,
        displacement_atr=round(disp, 6),
        distance_to_invalidation_atr=round(dist, 6),
        extension_score=ext_score,
        phase_hint=phase,
        block_extension=block,
        p3_extension_score=p3_extension_score,
        model_note="candidate_parallel_not_replacement",
    )
