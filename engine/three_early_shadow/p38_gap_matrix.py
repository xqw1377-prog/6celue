"""P3.8 per-macro gap matrix — as-of only, no survivor backfill."""
from __future__ import annotations

from typing import Any

import pandas as pd

from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.p36b_universe import (
    CORE_POOL_SYMBOLS,
    DEFAULT_LIQUIDITY_WINDOW_DAYS,
    DEFAULT_MIN_HISTORY_DAYS,
    DEFAULT_MIN_MEDIAN_NOTIONAL,
    eligible_symbols_at,
    load_symbol_metas,
)
from engine.three_early_shadow.p37_macro_features import (
    ASSUMED_DELAY_MS,
    MIN_BREADTH_SYMBOLS,
    _btc_daily_4h_complete,
    _btc_pressure_rows,
    _macro_rep,
)
from engine.three_early_shadow.p3_diagnostic import P3Diagnostic

BAR_15M_MS = 15 * 60 * 1000
MS_PER_DAY = 24 * 60 * 60 * 1000


def _median_notional(bars: tuple, as_of_ms: int, window_days: int) -> float | None:
    window_ms = window_days * MS_PER_DAY
    lo = as_of_ms - window_ms
    vals = []
    for bar in bars:
        if bar["end_ms"] > as_of_ms or bar["start_ms"] < lo:
            continue
        vals.append(float(bar["close"]) * float(bar["volume"]))
    if not vals:
        return None
    return float(pd.Series(vals).median())


def _continuity_detail(bars: tuple, as_of_ms: int, window_days: int) -> dict[str, Any]:
    window_ms = window_days * MS_PER_DAY
    lo = as_of_ms - window_ms
    seen = {int(b["start_ms"]) for b in bars if lo <= b["start_ms"] < as_of_ms}
    expected = int(window_ms // BAR_15M_MS)
    ratio = len(seen) / expected if expected else 1.0
    return {
        "expected_bars": expected,
        "seen_bars": len(seen),
        "continuity_ratio": round(ratio, 4),
        "pass": ratio >= 0.92,
    }


def _coin_gap_reason(
    symbol: str,
    as_of_ms: int,
    meta,
    *,
    min_history_days: int,
    liquidity_window_days: int,
    min_median_notional: float,
) -> dict[str, Any] | None:
    if as_of_ms < meta.listing_start_ms + min_history_days * MS_PER_DAY:
        return {
            "symbol": symbol,
            "reason": "listing_history_insufficient",
            "detail": f"as_of before listing+{min_history_days}d",
            "listing_start_ms": meta.listing_start_ms,
            "as_of_ms": as_of_ms,
        }
    if as_of_ms > meta.listing_end_ms:
        return {
            "symbol": symbol,
            "reason": "symbol_not_yet_visible_at_as_of",
            "detail": "as_of after local parquet end (not survivor backfill)",
            "listing_end_ms": meta.listing_end_ms,
        }
    med = _median_notional(meta.bars_15m, as_of_ms, liquidity_window_days)
    if med is None:
        return {
            "symbol": symbol,
            "reason": "liquidity_window_empty",
            "detail": "no bars in liquidity lookback at as_of",
        }
    if med < min_median_notional:
        return {
            "symbol": symbol,
            "reason": "liquidity_below_threshold",
            "detail": f"median_notional={med:.0f} < {min_median_notional}",
        }
    cont = _continuity_detail(meta.bars_15m, as_of_ms, liquidity_window_days)
    if not cont["pass"]:
        return {
            "symbol": symbol,
            "reason": "data_continuity_fail",
            "detail": cont,
        }
    return None


def diagnose_core_pool(
    as_of_ms: int,
    metas: dict,
    *,
    min_history_days: int = DEFAULT_MIN_HISTORY_DAYS,
    liquidity_window_days: int = DEFAULT_LIQUIDITY_WINDOW_DAYS,
    min_median_notional: float = DEFAULT_MIN_MEDIAN_NOTIONAL,
) -> dict[str, Any]:
    gaps = []
    for sym in CORE_POOL_SYMBOLS:
        meta = metas.get(sym)
        if meta is None:
            gaps.append({"symbol": sym, "reason": "parquet_missing", "detail": "no local series"})
            continue
        hit = _coin_gap_reason(
            sym, as_of_ms, meta,
            min_history_days=min_history_days,
            liquidity_window_days=liquidity_window_days,
            min_median_notional=min_median_notional,
        )
        if hit:
            gaps.append(hit)
    return {
        "complete": len(gaps) == 0,
        "missing": gaps,
        "sync": {sym: sym not in {g["symbol"] for g in gaps} for sym in CORE_POOL_SYMBOLS},
    }


def diagnose_dynamic_breadth(
    as_of_ms: int,
    metas: dict,
    *,
    min_history_days: int = DEFAULT_MIN_HISTORY_DAYS,
    liquidity_window_days: int = DEFAULT_LIQUIDITY_WINDOW_DAYS,
    min_median_notional: float = DEFAULT_MIN_MEDIAN_NOTIONAL,
) -> dict[str, Any]:
    eligible = eligible_symbols_at(
        as_of_ms, metas,
        min_history_days=min_history_days,
        liquidity_window_days=liquidity_window_days,
        min_median_notional=min_median_notional,
    )
    alts = [s for s in eligible if s != "BTCUSDT"]
    if not eligible:
        reason = "eligible_pool_empty"
    elif len(alts) < MIN_BREADTH_SYMBOLS:
        reason = "alt_count_below_threshold"
    else:
        reason = None
    return {
        "complete": reason is None,
        "reason": reason,
        "eligible_symbol_count": len(eligible),
        "dynamic_market_breadth": len(alts),
        "threshold_alts": MIN_BREADTH_SYMBOLS,
        "eligible_symbols_sample": eligible[:12],
    }


def diagnose_structure(rep: CanonicalEvent) -> dict[str, Any]:
    if rep.registered_level is None:
        return {"complete": False, "reason": "structure_level_missing", "detail": "no registered_level on trend rep"}
    if rep.observation_start_ms >= rep.observation_end_ms:
        return {"complete": False, "reason": "invalid_observation_window", "detail": "start>=end"}
    if rep.breakout_time_ms is None:
        return {"complete": False, "reason": "breakout_time_missing", "detail": "structure never broke out at label time"}
    return {"complete": True, "reason": None, "registered_level": rep.registered_level}


def diagnose_freshness(
    as_of_ms: int,
    pressure_rows: tuple,
    metas: dict,
    rep: CanonicalEvent,
) -> dict[str, Any]:
    issues = []
    btc = metas.get("BTCUSDT")
    if btc and as_of_ms > btc.listing_end_ms - ASSUMED_DELAY_MS:
        issues.append({
            "kind": "freshness",
            "reason": "btc_series_ends_before_macro",
            "detail": f"as_of={as_of_ms} parquet_end={btc.listing_end_ms}",
        })
    if not _btc_daily_4h_complete(as_of_ms, pressure_rows):
        issues.append({
            "kind": "freshness",
            "reason": "pressure_not_visible_at_as_of",
            "detail": "daily/4h pressure zero at as_of under arrival assumption",
        })
    if rep.breakout_time_ms and rep.breakout_time_ms < as_of_ms - 7 * MS_PER_DAY:
        issues.append({
            "kind": "freshness",
            "reason": "stale_breakout_relative_to_observation",
            "detail": "breakout older than 7d before obs start",
        })
    return {"complete": len(issues) == 0, "issues": issues}


def diagnose_evidence_families(
    checkpoints: tuple[P3Diagnostic, ...],
    side: str,
) -> dict[str, Any]:
    if not checkpoints:
        return {
            "structure": {"complete": False, "reason": "no_replay_checkpoints", "first_ms": None},
            "propagation": {"complete": False, "reason": "no_replay_checkpoints", "first_ms": None},
            "behavior": {"complete": False, "reason": "no_replay_checkpoints", "first_ms": None},
        }

    def _first(family: str) -> dict[str, Any]:
        for cp in checkpoints:
            for ev in cp.evidence:
                if ev.side == side and ev.family == family and ev.passed:
                    return {"complete": True, "reason": None, "first_ms": cp.as_of_ms}
            if family == "propagation":
                for ev in cp.evidence:
                    if ev.side == side and ev.family == "propagation_hold" and ev.passed:
                        return {"complete": True, "reason": None, "first_ms": cp.as_of_ms}
        return {"complete": False, "reason": "never_passed_in_replay", "first_ms": None}

    return {
        "structure": _first("structure"),
        "propagation": _first("propagation_hold"),
        "behavior": _first("behavior"),
    }


def build_gap_matrix_row(
    macro_id: str,
    members: list[CanonicalEvent],
    checkpoints: tuple[P3Diagnostic, ...],
    metas: dict,
    *,
    min_history_days: int = DEFAULT_MIN_HISTORY_DAYS,
    liquidity_window_days: int = DEFAULT_LIQUIDITY_WINDOW_DAYS,
    min_median_notional: float = DEFAULT_MIN_MEDIAN_NOTIONAL,
) -> dict[str, Any]:
    rep = _macro_rep(members)
    if rep is None:
        return {}
    as_of = int(rep.observation_start_ms)
    pressure_rows = _btc_pressure_rows(as_of - 48 * 60 * 60 * 1000, rep.evaluation_end_ms)
    core = diagnose_core_pool(
        as_of, metas,
        min_history_days=min_history_days,
        liquidity_window_days=liquidity_window_days,
        min_median_notional=min_median_notional,
    )
    breadth = diagnose_dynamic_breadth(
        as_of, metas,
        min_history_days=min_history_days,
        liquidity_window_days=liquidity_window_days,
        min_median_notional=min_median_notional,
    )
    structure = diagnose_structure(rep)
    freshness = diagnose_freshness(as_of, pressure_rows, metas, rep)
    evidence = diagnose_evidence_families(checkpoints, rep.operational_side)
    behavior_gap = evidence["behavior"]
    if behavior_gap["complete"]:
        behavior_detail = {"complete": True, "reason": None}
    elif checkpoints and structure["complete"] and evidence["propagation"]["complete"]:
        behavior_detail = {"complete": False, "reason": "feature_not_generated", "detail": behavior_gap}
    elif not checkpoints:
        behavior_detail = {"complete": False, "reason": "replay_missing", "detail": behavior_gap}
    else:
        behavior_detail = {"complete": False, "reason": "raw_path_insufficient", "detail": behavior_gap}

    eligible_full = (
        core["complete"]
        and breadth["complete"]
        and structure["complete"]
        and evidence["structure"]["complete"]
        and evidence["propagation"]["complete"]
        and behavior_detail["complete"]
        and freshness["complete"]
    )
    blocking = []
    if not core["complete"]:
        blocking.append("core_pool")
    if not breadth["complete"]:
        blocking.append("dynamic_breadth")
    if not structure["complete"]:
        blocking.append("structure")
    if not evidence["propagation"]["complete"]:
        blocking.append("propagation")
    if not behavior_detail["complete"]:
        blocking.append("behavior")
    if not freshness["complete"]:
        blocking.append("freshness")

    return {
        "macro_regime_id": macro_id,
        "side": rep.operational_side,
        "split": rep.split,
        "as_of_ms": as_of,
        "start_ms": min(e.observation_start_ms for e in members),
        "end_ms": max(e.evaluation_end_ms for e in members),
        "gaps": {
            "core_pool": core,
            "dynamic_breadth": breadth,
            "structure": structure,
            "propagation": evidence["propagation"],
            "behavior": behavior_detail,
            "freshness": freshness,
        },
        "blocking_dimensions": blocking,
        "eligible_for_full_candidate_evaluation": eligible_full,
    }
