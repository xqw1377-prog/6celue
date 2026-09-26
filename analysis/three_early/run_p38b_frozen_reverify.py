"""Recompute P3.8A frozen macro eligibility after P3.8B backfill — no corpus expansion."""
from __future__ import annotations

import json
from pathlib import Path

from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p36b_universe import load_symbol_metas
from engine.three_early_shadow.p38_coverage import full_macro_coverage_status
from engine.three_early_shadow.p38b_reverify import compare_coverage, recompute_frozen_macros

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p38b_20260911"
P38A_GAP = ROOT / "analysis" / "three_early_p38a_20260911" / "p38a_gap_matrix.json"
P36B = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"


def main() -> None:
    p36b = json.loads(P36B.read_text(encoding="utf-8"))["universe"]
    before = json.loads(P38A_GAP.read_text(encoding="utf-8"))
    metas = load_symbol_metas()
    after = recompute_frozen_macros(
        before, metas,
        min_history_days=int(p36b["min_history_days"]),
        liquidity_window_days=int(p36b["liquidity_window_days"]),
        min_median_notional=float(p36b["min_median_notional"]),
    )
    comparison = compare_coverage(before, after)
    after_cov = full_macro_coverage_status(after)
    ruling = {
        "P38B_DATA_REPAIR": "COMPLETE",
        "REVERIFY_UNIT": "P38A_FROZEN_52_MACROS",
        "CORPUS_EXPANSION": "FORBIDDEN",
        "MODEL_PARAMETER_CHANGES": "FORBIDDEN",
        "FULL_CONTRACT_COVERAGE": after_cov["status"],
        "STRENGTH_PERSISTENCE": "HOLD",
        "ARM_EXTENSION": "HOLD",
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
    }
    if after_cov["status"] != "PASS":
        if comparison["after"]["primary_blocking"].get("dynamic_breadth"):
            ruling["BREADTH_STATUS"] = "BREADTH_INSUFFICIENT"
    payload = {
        "run_status": "P38B_FROZEN_MACRO_REVERIFY_COMPLETE",
        "frozen_macro_count": len(before),
        "p38a_gap_sha256": sha256_file(P38A_GAP),
        "coverage_comparison": comparison,
        "ruling": ruling,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    out_path = OUT / "p38b_frozen_coverage.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT / "p38b_frozen_gap_matrix.json").write_text(
        json.dumps(after, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "frozen_macro_count": len(before),
        "coverage_before": comparison["before"]["eligible_by_side"],
        "coverage_after": comparison["after"]["eligible_by_side"],
        "pool_counts_before": comparison["before"]["pool_counts"],
        "pool_counts_after": comparison["after"]["pool_counts"],
        "primary_blocking_after": comparison["after"]["primary_blocking"],
        "full_macro_coverage": after_cov,
        "diff_count": comparison["diff_count"],
        "ruling": ruling,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
