"""P3.8D: register eligibility contract, then reverify frozen 52 macros once."""
from __future__ import annotations

import json
from pathlib import Path

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p36b_universe import load_symbol_metas
from engine.three_early_shadow.p38a_eligibility import load_instrument_registry
from engine.three_early_shadow.p38d_eligibility import (
    apply_new_contract_to_frozen_row,
    classify_symbol_layers,
    side_by_side,
)

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p38d_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p38d_preregistration.json"
P38B_FROZEN = ROOT / "analysis" / "three_early_p38b_20260911" / "p38b_frozen_gap_matrix.json"
P36B = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    uni = json.loads(P36B.read_text(encoding="utf-8"))["universe"]
    frozen = json.loads(P38B_FROZEN.read_text(encoding="utf-8"))
    registry = load_instrument_registry()
    metas = load_symbol_metas()

    rows = []
    for fr in frozen:
        as_of = int(fr["as_of_ms"])
        layers = {
            sym: classify_symbol_layers(
                sym, as_of, metas.get(sym), registry,
                min_history_days=int(uni["min_history_days"]),
                liquidity_window_days=int(uni["liquidity_window_days"]),
                min_median_notional=float(uni["min_median_notional"]),
            )
            for sym in DEFAULT_SYMBOLS_ORDER
        }
        rows.append(apply_new_contract_to_frozen_row(fr, layers))

    comparison = side_by_side(rows)
    ruling = {
        "SAME_SPAN_BACKFILL": "ENDED",
        "ELIGIBILITY_CONTRACT_REVISION": "COMPLETE",
        "FULL_CONTRACT_COVERAGE": comparison["new_status"],
        "MODEL_PARAMETER_SELECTION": "HOLD",
        "STRENGTH_PERSISTENCE": (
            "UNBLOCK_RESEARCH" if comparison["new_status"] == "PASS" else "HOLD"
        ),
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
        "execution_layer": "EXECUTION_NOT_EVALUATED",
        "tuned_to_ten": False,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p38d_macro_contract_diff.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )
    result = {
        "run_status": "P38D_ELIGIBILITY_CONTRACT_REVERIFY_ONCE",
        "p38d_version": prereg["diagnostic_version"],
        "rule_changes": prereg["rule_changes"],
        "side_by_side": comparison,
        "ruling": ruling,
        "n_macros": len(rows),
    }
    (OUT / "p38d_contract_reverify.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "side_by_side": comparison,
        "ruling": ruling,
        "n_macros": len(rows),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
