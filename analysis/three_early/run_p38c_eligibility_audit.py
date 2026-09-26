"""P3.8C one-shot eligibility audit on the frozen 52 macros. No backfill. No gate changes."""
from __future__ import annotations

import json
from pathlib import Path

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p36b_universe import load_symbol_metas
from engine.three_early_shadow.p38a_eligibility import classify_symbol_eligibility, load_instrument_registry
from engine.three_early_shadow.p38c_eligibility_audit import (
    build_macro_diff_table,
    build_symbol_fail_table,
    summarize_audit,
)

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p38c_20260911"
P38A_GAP = ROOT / "analysis" / "three_early_p38a_20260911" / "p38a_gap_matrix.json"
P38B_FROZEN = ROOT / "analysis" / "three_early_p38b_20260911" / "p38b_frozen_gap_matrix.json"
P36B = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"


def main() -> None:
    uni = json.loads(P36B.read_text(encoding="utf-8"))["universe"]
    before = json.loads(P38A_GAP.read_text(encoding="utf-8"))
    after = json.loads(P38B_FROZEN.read_text(encoding="utf-8"))
    registry = load_instrument_registry()
    metas = load_symbol_metas()
    per_macro: dict[str, dict] = {}
    for row in after:
        as_of = int(row["as_of_ms"])
        classed = {}
        for sym in DEFAULT_SYMBOLS_ORDER:
            classed[sym] = classify_symbol_eligibility(
                sym, as_of, metas.get(sym), registry,
                min_history_days=int(uni["min_history_days"]),
                liquidity_window_days=int(uni["liquidity_window_days"]),
                min_median_notional=float(uni["min_median_notional"]),
            )
        per_macro[row["macro_regime_id"]] = classed

    macro_table = build_macro_diff_table(before, after, per_macro)
    symbol_table = build_symbol_fail_table(per_macro)
    summary = summarize_audit(macro_table, symbol_table)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p38c_macro_eligibility_diff.json").write_text(
        json.dumps(macro_table, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )
    (OUT / "p38c_symbol_fail_reasons.json").write_text(
        json.dumps(symbol_table, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p38c_eligibility_audit.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "frozen_macros": len(macro_table),
        "pass_to_fail": summary["pass_to_fail_ids"],
        "fail_to_pass": summary["fail_to_pass_ids"],
        "transition_counts": summary["transition_counts"],
        "official_full_eligible": summary["official_full_eligible"],
        "counterfactual_breadth_pass_macros": summary["counterfactual_breadth_pass_macros"],
        "symbols_history_missing_any": summary["symbols_history_missing_any"],
        "symbols_unqualified_only": summary["symbols_unqualified_only"],
        "recommendation": summary["recommendation"],
        "core_contract": summary["core_contract"],
        "liquidity_unit": summary["liquidity_unit"]["notional_unit"],
        "liquidity_window": summary["liquidity_unit"]["window"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
