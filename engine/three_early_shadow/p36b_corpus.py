"""P3.6B corpus: extended BTC span + dynamic as-of eligible pool."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p36_corpus import ALGO, _hash
from engine.three_early_shadow.p36_data import aggregate_15m, extended_btc_span, load_symbol_3m
from engine.three_early_shadow.p36_label import empty_windows, label_breakout, structure_at
from engine.three_early_shadow.p36_overlap import assign_overlap_groups
from engine.three_early_shadow.p36_schema import CanonicalEvent
import pandas as pd

from engine.three_early_shadow.p36b_universe import (
    UNIVERSE_VERSION,
    eligible_symbols_at,
    load_symbol_metas,
)


def _build_universe_timeline(
    bar_times: list[int],
    metas: dict,
    *,
    min_history_days: int,
    liquidity_window_days: int,
    min_median_notional: float,
    sample_every: int = 96,
) -> list[tuple[int, list[str]]]:
    timeline: list[tuple[int, list[str]]] = []
    for idx, as_of in enumerate(bar_times):
        if idx % sample_every != 0 and idx != len(bar_times) - 1:
            continue
        eligible = eligible_symbols_at(
            as_of,
            metas,
            min_history_days=min_history_days,
            liquidity_window_days=liquidity_window_days,
            min_median_notional=min_median_notional,
        )
        timeline.append((as_of, eligible))
    return timeline


def _eligible_as_of(timeline: list[tuple[int, list[str]]], as_of_ms: int) -> list[str]:
    eligible: list[str] = []
    for ts, syms in timeline:
        if ts <= as_of_ms:
            eligible = syms
        else:
            break
    return eligible


def _prebuild_close_lookup(metas: dict) -> dict[str, dict[int, float]]:
    return {
        symbol: {int(b["start_ms"]): float(b["close"]) for b in meta.bars_15m}
        for symbol, meta in metas.items()
    }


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


def scan_corpus_extended(
    *,
    min_history_days: int = 90,
    liquidity_window_days: int = 30,
    min_median_notional: float = 5_000_000.0,
) -> dict[str, Any]:
    start_ms, end_ms = extended_btc_span()
    btc = aggregate_15m(load_symbol_3m("BTCUSDT", start_ms, end_ms))
    metas = load_symbol_metas(list(DEFAULT_SYMBOLS_ORDER))
    span_hash = _hash({
        "start": start_ms,
        "end": end_ms,
        "algo": ALGO,
        "universe": UNIVERSE_VERSION,
        "min_history_days": min_history_days,
        "liquidity_window_days": liquidity_window_days,
        "min_median_notional": min_median_notional,
    })
    bar_times = [int(b["start_ms"]) for b in btc]
    close_lookup = _prebuild_close_lookup(metas)
    universe_timeline = _build_universe_timeline(
        bar_times,
        metas,
        min_history_days=min_history_days,
        liquidity_window_days=liquidity_window_days,
        min_median_notional=min_median_notional,
    )
    raw: list[CanonicalEvent] = []
    for idx in range(len(btc)):
        struct = structure_at(btc, idx)
        if not struct or struct["side"] == "NONE":
            continue
        bar_start = int(struct["bar"]["start_ms"])
        as_of = int(struct["bar"]["available_at_ms"])
        eligible = _eligible_as_of(universe_timeline, as_of)
        close_map = {sym: close_lookup[sym] for sym in eligible if sym in close_lookup}
        against = _breadth_against(close_map, bar_start, struct["side"])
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
                source_hash=_hash({"span": span_hash, "event": labeled, "as_of": as_of}),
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
    counts = [len(syms) for _, syms in universe_timeline]
    universe = {
        "universe_version": UNIVERSE_VERSION,
        "samples": [
            {
                "as_of_ms": ts,
                "eligible_symbol_count": len(syms),
                "dynamic_market_breadth": len([s for s in syms if s != "BTCUSDT"]),
                "core_pool_sync": {sym: sym in syms for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")},
            }
            for ts, syms in universe_timeline
        ],
        "median_eligible_symbol_count": float(pd.Series(counts).median()) if counts else 0.0,
        "min_eligible_symbol_count": min(counts) if counts else 0,
        "max_eligible_symbol_count": max(counts) if counts else 0,
    }
    return {
        "algorithm": ALGO,
        "universe_version": UNIVERSE_VERSION,
        "span_mode": "extended_btc_longest_available",
        "span_start_ms": start_ms,
        "span_end_ms": end_ms,
        "span_days": round((end_ms - start_ms) / (24 * 60 * 60 * 1000), 2),
        "span_hash": span_hash,
        "btc_15m_bars": len(btc),
        "events": events,
        "universe": universe,
        "universe_gate": {
            "min_history_days": min_history_days,
            "liquidity_window_days": liquidity_window_days,
            "min_median_notional": min_median_notional,
            "no_survivor_backfill": True,
        },
    }


def corpus_input_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
