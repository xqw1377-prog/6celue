"""P3.8 full macro evaluation coverage gate."""
from __future__ import annotations

from typing import Any

FULL_MACRO_GATES = {"TREND_UP": 10, "TREND_DOWN": 10}


def full_macro_coverage_status(gap_rows: list[dict[str, Any]]) -> dict[str, Any]:
    up = sum(1 for r in gap_rows if r.get("side") == "UP" and r.get("eligible_for_full_candidate_evaluation"))
    down = sum(1 for r in gap_rows if r.get("side") == "DOWN" and r.get("eligible_for_full_candidate_evaluation"))
    counts = {"TREND_UP": up, "TREND_DOWN": down}
    missing = {k: max(0, FULL_MACRO_GATES[k] - counts[k]) for k in FULL_MACRO_GATES}
    ok = all(v == 0 for v in missing.values())
    return {
        "status": "PASS" if ok else "FULL_FEATURE_MACRO_COVERAGE_FAIL",
        "counts": counts,
        "gates": dict(FULL_MACRO_GATES),
        "missing": missing,
        "unit": "independent_macro_regime_full_evaluation",
        "do_not_lower_gates": True,
    }


def gap_summary(gap_rows: list[dict[str, Any]]) -> dict[str, Any]:
    blocking: dict[str, int] = {}
    for row in gap_rows:
        for dim in row.get("blocking_dimensions") or []:
            blocking[dim] = blocking.get(dim, 0) + 1
    return {
        "macro_count": len(gap_rows),
        "full_eligible": sum(1 for r in gap_rows if r.get("eligible_for_full_candidate_evaluation")),
        "blocking_dimension_counts": blocking,
    }
