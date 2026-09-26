"""P3.8B coverage re-verification vs P3.8A baseline."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from engine.three_early_shadow.p38_coverage import full_macro_coverage_status, gap_summary


def _pool_counts(rows: list[dict]) -> dict[str, int]:
    return {
        "target_btc_complete": sum(1 for r in rows if (r.get("pool_completeness") or {}).get("target_btc_complete")),
        "core_confirmation_pool_complete": sum(
            1 for r in rows if (r.get("pool_completeness") or {}).get("core_confirmation_pool_complete")
        ),
        "dynamic_breadth_pool_complete": sum(
            1 for r in rows if (r.get("pool_completeness") or {}).get("dynamic_breadth_pool_complete")
        ),
    }


def _eligible_by_side(rows: list[dict]) -> dict[str, int]:
    return {
        "UP": sum(1 for r in rows if r.get("side") == "UP" and r.get("eligible_for_full_candidate_evaluation")),
        "DOWN": sum(1 for r in rows if r.get("side") == "DOWN" and r.get("eligible_for_full_candidate_evaluation")),
    }


def _primary_blocking(rows: list[dict]) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for r in rows:
        if r.get("eligible_for_full_candidate_evaluation"):
            continue
        dims = r.get("blocking_dimensions") or []
        if dims:
            out[str(dims[0])] += 1
    return dict(out)


def compare_coverage(
    before_rows: list[dict[str, Any]],
    after_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    before_by_id = {r["macro_regime_id"]: r for r in before_rows}
    after_by_id = {r["macro_regime_id"]: r for r in after_rows}
    diffs: list[dict[str, Any]] = []

    for mid in sorted(set(before_by_id) | set(after_by_id)):
        b = before_by_id.get(mid, {})
        a = after_by_id.get(mid, {})
        b_elig = bool(b.get("eligible_for_full_candidate_evaluation"))
        a_elig = bool(a.get("eligible_for_full_candidate_evaluation"))
        b_pools = b.get("pool_completeness") or {}
        a_pools = a.get("pool_completeness") or {}
        if b_elig != a_elig or b_pools != a_pools:
            diffs.append({
                "macro_regime_id": mid,
                "side": a.get("side") or b.get("side"),
                "before_eligible": b_elig,
                "after_eligible": a_elig,
                "before_pools": b_pools,
                "after_pools": a_pools,
                "before_blocking": b.get("blocking_dimensions"),
                "after_blocking": a.get("blocking_dimensions"),
            })

    before_cov = full_macro_coverage_status(before_rows)
    after_cov = full_macro_coverage_status(after_rows)
    return {
        "before": {
            "pool_counts": _pool_counts(before_rows),
            "eligible_by_side": _eligible_by_side(before_rows),
            "full_macro_coverage": before_cov,
            "gap_summary": gap_summary(before_rows),
            "primary_blocking": _primary_blocking(before_rows),
        },
        "after": {
            "pool_counts": _pool_counts(after_rows),
            "eligible_by_side": _eligible_by_side(after_rows),
            "full_macro_coverage": after_cov,
            "gap_summary": gap_summary(after_rows),
            "primary_blocking": _primary_blocking(after_rows),
        },
        "macro_eligibility_diffs": diffs,
        "diff_count": len(diffs),
    }


def apply_pools_to_frozen_row(row: dict[str, Any], pools: dict[str, Any]) -> dict[str, Any]:
    """Update only data-layer gates; keep P3.8A structure/evidence on the same macro."""
    out = dict(row)
    gaps = dict(out.get("gaps") or {})
    gaps["target_btc"] = pools["target_btc"]
    gaps["core_confirmation_pool"] = pools["core_confirmation_pool"]
    gaps["dynamic_breadth"] = {
        "complete": pools["dynamic_breadth_pool_complete"],
        "status": pools["dynamic_breadth_status"],
        "eligible_alt_count": pools["eligible_alt_count"],
        "breadth_threshold_alts": pools["breadth_threshold_alts"],
        "eligible_alts_sample": pools["eligible_alts_sample"],
    }
    out["gaps"] = gaps
    out["pool_completeness"] = {
        "target_btc_complete": pools["target_btc_complete"],
        "core_confirmation_pool_complete": pools["core_confirmation_pool_complete"],
        "dynamic_breadth_pool_complete": pools["dynamic_breadth_pool_complete"],
    }
    blocking: list[str] = []
    if not pools["target_btc_complete"]:
        blocking.append("target_btc")
    if not pools["core_confirmation_pool_complete"]:
        blocking.append("core_confirmation_pool")
    if not pools["dynamic_breadth_pool_complete"]:
        blocking.append("dynamic_breadth")
    for dim in ("structure", "propagation", "behavior", "freshness"):
        gap = gaps.get(dim) or {}
        if gap.get("complete") is False:
            blocking.append(dim)
    out["blocking_dimensions"] = blocking
    out["eligible_for_full_candidate_evaluation"] = len(blocking) == 0
    return out


def recompute_frozen_macros(
    before_rows: list[dict[str, Any]],
    metas: dict,
    *,
    min_history_days: int = 90,
    liquidity_window_days: int = 30,
    min_median_notional: float = 5_000_000.0,
) -> list[dict[str, Any]]:
    from engine.three_early_shadow.p38a_eligibility import diagnose_pools, load_instrument_registry

    registry = load_instrument_registry()
    after: list[dict[str, Any]] = []
    for row in before_rows:
        as_of = int(row["as_of_ms"])
        pools = diagnose_pools(
            as_of, metas, registry,
            min_history_days=min_history_days,
            liquidity_window_days=liquidity_window_days,
            min_median_notional=min_median_notional,
        )
        after.append(apply_pools_to_frozen_row(row, pools))
    return after
