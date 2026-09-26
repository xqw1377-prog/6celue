"""P3.8A gap matrix — repaired listing/data semantics and split pool gates."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.p36b_universe import (
    DEFAULT_LIQUIDITY_WINDOW_DAYS,
    DEFAULT_MIN_HISTORY_DAYS,
    DEFAULT_MIN_MEDIAN_NOTIONAL,
)
from engine.three_early_shadow.p37_macro_features import (
    ASSUMED_DELAY_MS,
    _btc_daily_4h_complete,
    _btc_pressure_rows,
    _macro_rep,
)
from engine.three_early_shadow.p38_gap_matrix import (
    diagnose_evidence_families,
    diagnose_freshness,
    diagnose_structure,
)
from engine.three_early_shadow.p38a_eligibility import diagnose_pools, load_instrument_registry
from engine.three_early_shadow.p3_diagnostic import P3Diagnostic

MS_PER_DAY = 24 * 60 * 60 * 1000


def build_gap_matrix_row_p38a(
    macro_id: str,
    members: list[CanonicalEvent],
    checkpoints: tuple[P3Diagnostic, ...],
    metas: dict,
    *,
    min_history_days: int = DEFAULT_MIN_HISTORY_DAYS,
    liquidity_window_days: int = DEFAULT_LIQUIDITY_WINDOW_DAYS,
    min_median_notional: float = DEFAULT_MIN_MEDIAN_NOTIONAL,
    registry: dict | None = None,
) -> dict[str, Any]:
    rep = _macro_rep(members)
    if rep is None:
        return {}
    registry = registry or load_instrument_registry()
    as_of = int(rep.observation_start_ms)
    pressure_rows = _btc_pressure_rows(as_of - 48 * 60 * 60 * 1000, rep.evaluation_end_ms)
    pools = diagnose_pools(
        as_of, metas, registry,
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
        pools["target_btc_complete"]
        and pools["core_confirmation_pool_complete"]
        and pools["dynamic_breadth_pool_complete"]
        and structure["complete"]
        and evidence["structure"]["complete"]
        and evidence["propagation"]["complete"]
        and behavior_detail["complete"]
        and freshness["complete"]
    )
    blocking = []
    if not pools["target_btc_complete"]:
        blocking.append("target_btc")
    if not pools["core_confirmation_pool_complete"]:
        blocking.append("core_confirmation_pool")
    if not pools["dynamic_breadth_pool_complete"]:
        blocking.append("dynamic_breadth")
    if not structure["complete"]:
        blocking.append("structure")
    if not evidence["propagation"]["complete"]:
        blocking.append("propagation")
    if not behavior_detail["complete"]:
        blocking.append("behavior")
    if not freshness["complete"]:
        blocking.append("freshness")

    legacy_semantics_note = None
    if not pools["target_btc_complete"]:
        st = pools["target_btc"].get("status")
        if st == "SOURCE_HISTORY_MISSING":
            legacy_semantics_note = "P3.8 may have mislabeled as listing_history_insufficient"

    return {
        "macro_regime_id": macro_id,
        "side": rep.operational_side,
        "split": rep.split,
        "as_of_ms": as_of,
        "start_ms": min(e.observation_start_ms for e in members),
        "end_ms": max(e.evaluation_end_ms for e in members),
        "gaps": {
            "target_btc": pools["target_btc"],
            "core_confirmation_pool": pools["core_confirmation_pool"],
            "dynamic_breadth": {
                "complete": pools["dynamic_breadth_pool_complete"],
                "status": pools["dynamic_breadth_status"],
                "eligible_alt_count": pools["eligible_alt_count"],
                "breadth_threshold_alts": pools["breadth_threshold_alts"],
                "eligible_alts_sample": pools["eligible_alts_sample"],
            },
            "structure": structure,
            "propagation": evidence["propagation"],
            "behavior": behavior_detail,
            "freshness": freshness,
        },
        "pool_completeness": {
            "target_btc_complete": pools["target_btc_complete"],
            "core_confirmation_pool_complete": pools["core_confirmation_pool_complete"],
            "dynamic_breadth_pool_complete": pools["dynamic_breadth_pool_complete"],
        },
        "legacy_semantics_repair_note": legacy_semantics_note,
        "blocking_dimensions": blocking,
        "eligible_for_full_candidate_evaluation": eligible_full,
    }
