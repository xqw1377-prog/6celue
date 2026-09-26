"""P3.6B macro regime coverage gate — separate from entry episode counts."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p36_schema import MACRO_COVERAGE_GATES
from engine.three_early_shadow.p36b_hierarchy import macro_regime_report


def macro_coverage_status(report: dict[str, Any]) -> dict[str, Any]:
    counts = {
        "TREND_UP": int(report.get("macro_trend_up", 0)),
        "TREND_DOWN": int(report.get("macro_trend_down", 0)),
    }
    missing = {k: max(0, need - counts[k]) for k, need in MACRO_COVERAGE_GATES.items()}
    ok = all(v == 0 for v in missing.values())
    return {
        "status": "PASS" if ok else "MACRO_COVERAGE_GATE_FAIL",
        "counts": counts,
        "gates": dict(MACRO_COVERAGE_GATES),
        "missing": missing,
        "unit": "macro_trend_regime",
        "do_not_lower_gates": True,
        "do_not_use_entry_episodes_for_macro_gate": True,
        "entry_episode_counts": {
            "TREND_UP": int(report.get("entry_episode_up", 0)),
            "TREND_DOWN": int(report.get("entry_episode_down", 0)),
        },
    }


def clustering_verdict(
    macro_diag: list[dict[str, Any]],
    macro_report: dict[str, Any],
    *,
    raw_up: int,
    raw_down: int,
) -> str:
    """A = over-merge suspected; B = clustering plausible but history thin."""
    macro_up = int(macro_report.get("macro_trend_up", 0))
    macro_down = int(macro_report.get("macro_trend_down", 0))
    if macro_up >= MACRO_COVERAGE_GATES["TREND_UP"] and macro_down >= MACRO_COVERAGE_GATES["TREND_DOWN"]:
        return "COVERAGE_OK"
    over_merge_signals = 0
    for row in macro_diag:
        if not row.get("spans_multiple_weeks"):
            continue
        if row.get("entry_episode_count", 0) <= 1 and (
            row.get("had_confirmed_pullback")
            or row.get("had_confirmed_compression")
            or row.get("had_confirmed_chop")
            or row.get("candidate_episode_splits")
        ):
            over_merge_signals += 1
        if row.get("four_h_band_count", 0) >= 8 and row.get("entry_episode_count", 0) <= 1:
            over_merge_signals += 1
    if over_merge_signals > 0 and (raw_up > macro_up * 3 or raw_down > macro_down * 3):
        return "A_CLUSTERING_OVER_MERGE"
    return "B_CLUSTERING_PLAUSIBLE_HISTORY_THIN"
