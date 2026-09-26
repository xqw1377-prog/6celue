"""P3.7 macro regime feature coverage — as-of eligibility, no survivor backfill."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.p36b_universe import (
    CORE_POOL_SYMBOLS,
    eligible_symbols_at,
    load_symbol_metas,
)
from engine.three_early_shadow.p36_data import aggregate_15m, load_symbol_3m
from engine.three_early_shadow.pressure import pressure_snapshot
from engine.three_early_shadow.p3_diagnostic import P3Diagnostic

ASSUMED_DELAY_MS = 1000
MIN_BREADTH_SYMBOLS = 4


def _macro_members(events: list[CanonicalEvent]) -> dict[str, list[CanonicalEvent]]:
    groups: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for ev in events:
        if ev.macro_regime_id:
            groups[ev.macro_regime_id].append(ev)
    return dict(groups)


def _macro_rep(members: list[CanonicalEvent]) -> CanonicalEvent | None:
    trends = [e for e in members if e.event_label == "TREND"]
    if not trends:
        return None
    return min(trends, key=lambda e: (e.observation_start_ms, e.event_id))


def _btc_pressure_rows(start_ms: int, end_ms: int) -> tuple:
    from engine.three_early_shadow.pressure import TimedBar

    frame = load_symbol_3m("BTCUSDT", start_ms - 10 * 24 * 60 * 60 * 1000, end_ms)
    out = []
    for row in frame.itertuples(index=False):
        out.append(
            TimedBar(
                open_time_ms=int(row.timestamp),
                close_time_ms=int(row.close_time),
                arrival_time_ms=int(row.close_time) + ASSUMED_DELAY_MS,
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                volume=float(row.volume),
            )
        )
    return tuple(out)


def _pressure_level(tf) -> float:
    conf = tf.confirmed
    return max(float(conf.up_level), float(conf.down_level))


def _btc_daily_4h_complete(as_of_ms: int, pressure_rows: tuple) -> bool:
    snap = pressure_snapshot(
        tuple(r for r in pressure_rows if r.arrival_time_ms <= as_of_ms),
        as_of_ms=as_of_ms,
        arrival_assumption_ms=ASSUMED_DELAY_MS,
    )
    daily = _pressure_level(snap.daily)
    four_h = _pressure_level(snap.four_hour)
    return daily > 0.0 and four_h > 0.0


def _behavior_complete(checkpoints: tuple[P3Diagnostic, ...], side: str) -> bool:
    for cp in checkpoints:
        for ev in cp.evidence:
            if ev.side == side and ev.family == "behavior" and ev.passed:
                return True
    return False


def build_macro_feature_table(
    events: list[CanonicalEvent],
    *,
    metas: dict | None = None,
    min_history_days: int = 90,
    liquidity_window_days: int = 30,
    min_median_notional: float = 5_000_000.0,
    checkpoint_cache: dict[str, tuple[P3Diagnostic, ...]] | None = None,
) -> list[dict[str, Any]]:
    metas = metas or load_symbol_metas()
    groups = _macro_members(events)
    rows: list[dict[str, Any]] = []
    for macro_id, members in sorted(groups.items()):
        rep = _macro_rep(members)
        if rep is None:
            continue
        as_of = int(rep.observation_start_ms)
        eligible = eligible_symbols_at(
            as_of,
            metas,
            min_history_days=min_history_days,
            liquidity_window_days=liquidity_window_days,
            min_median_notional=min_median_notional,
        )
        core_sync = {sym: sym in eligible for sym in CORE_POOL_SYMBOLS}
        core_pool_complete = all(core_sync.values())
        dynamic_breadth_available = len([s for s in eligible if s != "BTCUSDT"]) >= MIN_BREADTH_SYMBOLS
        pressure_rows = _btc_pressure_rows(as_of - 48 * 60 * 60 * 1000, rep.evaluation_end_ms)
        btc_daily_4h_complete = _btc_daily_4h_complete(as_of, pressure_rows)
        cps = checkpoint_cache.get(macro_id, ()) if checkpoint_cache else ()
        behavior_features_complete = _behavior_complete(cps, rep.operational_side) if cps else False
        eligible_strength = btc_daily_4h_complete
        eligible_full = (
            btc_daily_4h_complete
            and core_pool_complete
            and dynamic_breadth_available
            and behavior_features_complete
        )
        rows.append({
            "macro_regime_id": macro_id,
            "side": rep.operational_side,
            "split": rep.split,
            "start_ms": min(e.observation_start_ms for e in members),
            "end_ms": max(e.evaluation_end_ms for e in members),
            "raw_trend_event_count": len([e for e in members if e.event_label == "TREND"]),
            "entry_episode_count": len({e.entry_episode_id for e in members if e.entry_episode_id}),
            "btc_daily_4h_complete": btc_daily_4h_complete,
            "core_pool_complete": core_pool_complete,
            "dynamic_breadth_available": dynamic_breadth_available,
            "behavior_features_complete": behavior_features_complete,
            "eligible_for_strength_calibration": eligible_strength,
            "eligible_for_full_candidate_evaluation": eligible_full,
            "eligible_symbol_count": len(eligible),
            "core_pool_sync": core_sync,
        })
    return rows


def feature_coverage_summary(table: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(table)
    trend = [r for r in table if r.get("side") in {"UP", "DOWN"}]
    return {
        "macro_regime_total": total,
        "with_pressure_features": sum(1 for r in trend if r["btc_daily_4h_complete"]),
        "with_full_structure_propagation_behavior": sum(
            1 for r in trend if r["eligible_for_full_candidate_evaluation"]
        ),
        "eligible_for_strength_calibration": sum(1 for r in trend if r["eligible_for_strength_calibration"]),
        "eligible_for_full_candidate_evaluation": sum(
            1 for r in trend if r["eligible_for_full_candidate_evaluation"]
        ),
        "by_side": {
            "UP": sum(1 for r in trend if r["side"] == "UP"),
            "DOWN": sum(1 for r in trend if r["side"] == "DOWN"),
        },
    }
