"""Build the P3.6 canonical corpus from parquet 15m structure/breakout/future path."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p36_data import (
    aggregate_15m,
    intersection_span,
    load_symbol_3m,
)
from engine.three_early_shadow.p36_label import empty_windows, label_breakout, structure_at
from engine.three_early_shadow.p36_overlap import assign_overlap_groups
from engine.three_early_shadow.p36_schema import CanonicalEvent

ALGO = "p36-label-v1-structure-then-breakout-then-future"


def _hash(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _close_map(symbols: list[str], start_ms: int, end_ms: int) -> dict[str, dict[int, float]]:
    out: dict[str, dict[int, float]] = {}
    for symbol in symbols:
        bars = aggregate_15m(load_symbol_3m(symbol, start_ms, end_ms))
        out[symbol] = {int(b["start_ms"]): float(b["close"]) for b in bars}
    return out


def _breadth_against(close_map: dict[str, dict[int, float]], start_ms: int, side: str) -> float | None:
    prior = start_ms - 15 * 60 * 1000
    alts = []
    for symbol, series in close_map.items():
        if symbol == "BTCUSDT":
            continue
        now, prev = series.get(start_ms), series.get(prior)
        if now and prev and prev > 0:
            alts.append(now / prev - 1.0)
    if not alts:
        return None
    if side == "DOWN":
        return sum(v > 0 for v in alts) / len(alts)
    return sum(v < 0 for v in alts) / len(alts)


def scan_corpus() -> dict[str, Any]:
    start_ms, end_ms = intersection_span()
    btc = aggregate_15m(load_symbol_3m("BTCUSDT", start_ms, end_ms))
    close_map = _close_map(list(DEFAULT_SYMBOLS_ORDER), start_ms, end_ms)
    span_hash = _hash({"start": start_ms, "end": end_ms, "algo": ALGO, "symbols": list(DEFAULT_SYMBOLS_ORDER)})
    raw: list[CanonicalEvent] = []
    for idx in range(len(btc)):
        struct = structure_at(btc, idx)
        if not struct or struct["side"] == "NONE":
            continue
        against = _breadth_against(close_map, int(struct["bar"]["start_ms"]), struct["side"])
        labeled = label_breakout(btc, idx, breadth_against=against)
        if not labeled:
            continue
        eid = f"{labeled['event_label']}_{labeled['operational_side']}_{labeled['breakout_time_ms']}"
        raw.append(
            CanonicalEvent(
                event_id=eid,
                observation_start_ms=labeled["observation_start_ms"],
                observation_end_ms=labeled["observation_end_ms"],
                warmup_start_ms=labeled["warmup_start_ms"],
                operational_side=labeled["operational_side"],
                registered_level=labeled["registered_level"],
                breakout_time_ms=labeled["breakout_time_ms"],
                invalidation_time_ms=labeled["invalidation_time_ms"],
                evaluation_end_ms=labeled["evaluation_end_ms"],
                event_label=labeled["event_label"],
                source_hash=_hash({"span": span_hash, "event": labeled}),
                overlap_group=None,
                model_usage="DEV",
            )
        )
    occupied = [(e.observation_start_ms, e.observation_end_ms) for e in raw]
    for chop in empty_windows(btc, occupied):
        eid = f"CHOP_NONE_{chop['observation_start_ms']}"
        raw.append(
            CanonicalEvent(
                event_id=eid,
                observation_start_ms=chop["observation_start_ms"],
                observation_end_ms=chop["observation_end_ms"],
                warmup_start_ms=chop["warmup_start_ms"],
                operational_side="NONE",
                registered_level=None,
                breakout_time_ms=None,
                invalidation_time_ms=None,
                evaluation_end_ms=chop["evaluation_end_ms"],
                event_label="CHOP",
                source_hash=_hash({"span": span_hash, "event": chop}),
                overlap_group=None,
                model_usage="DEV",
            )
        )
    events = assign_overlap_groups(raw)
    return {
        "algorithm": ALGO,
        "label_order": [
            "register_structure",
            "same_side_runtime_breakout",
            "future_window_continuation_or_false_break",
        ],
        "span_start_ms": start_ms,
        "span_end_ms": end_ms,
        "span_hash": span_hash,
        "btc_15m_bars": len(btc),
        "events": events,
    }
