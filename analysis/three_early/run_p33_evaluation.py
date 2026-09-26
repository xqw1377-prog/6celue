"""P3.3 evaluation completion and extension origin candidate model diagnosis."""
from __future__ import annotations

import json
from pathlib import Path

from engine.three_early_shadow.p3_replay import group_cross_market, load_cross_market, load_market_dataset
from engine.three_early_shadow.p32_replay import load_p32_preregistration
from engine.three_early_shadow.p33_evaluation import evaluate_scenario
from engine.three_early_shadow.p33_extension_origin import build_origin_state_causal, diagnose_position
from engine.three_early_shadow.p33_isolated_2054 import cold_start_diagnosis_2054, position_gate_diagnosis_2054
from engine.three_early_shadow.p3_diagnostic import aggregate_complete

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p33_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p33_preregistration.json"


def load_p33() -> dict:
    return json.loads(PREREG.read_text(encoding="utf-8"))


def _no_repaint_check(cross, prereg) -> dict:
    grouped = group_cross_market(cross)
    btc = grouped["BTCUSDT"]
    params = prereg["extension_origin_params"]
    as_of = int(prereg["isolated_2054_ms"])
    past = tuple(r for r in btc if r.arrival_time_ms <= as_of)
    before = build_origin_state_causal(
        aggregate_complete(past, as_of_ms=as_of, width_ms=15 * 60 * 1000),
        side="DOWN", as_of_ms=as_of, params=params,
    )
    after = build_origin_state_causal(
        aggregate_complete(btc, as_of_ms=as_of, width_ms=15 * 60 * 1000),
        side="DOWN", as_of_ms=as_of, params=params,
    )
    same = (
        before is not None and after is not None
        and before.registered_at_ms == after.registered_at_ms
        and before.input_hash == after.input_hash
    )
    return {"pass": same, "before_hash": before.input_hash if before else None, "after_hash": after.input_hash if after else None}


def main() -> None:
    prereg = load_p33()
    prereg_p32 = load_p32_preregistration()
    cross = load_cross_market()
    pressure = load_market_dataset()
    grouped = group_cross_market(cross)
    btc_rows = [r for r in cross if r.symbol == "BTCUSDT"]

    evaluations = []
    for exp in prereg["experiments"]:
        for scenario in prereg["scenarios"]:
            evaluations.append(
                evaluate_scenario(
                    exp, scenario, cross=cross, pressure=pressure,
                    prereg_p32=prereg_p32, prereg_p33=prereg, btc_rows=btc_rows,
                ).to_dict()
            )

    as_of = int(prereg["isolated_2054_ms"])
    isolated = {
        "cold_start": cold_start_diagnosis_2054(
            as_of_ms=as_of, cross_rows=cross, pressure_rows=pressure,
            prereg_p32=prereg_p32, prereg_p33=prereg,
        ),
        "position_gate": position_gate_diagnosis_2054(
            as_of_ms=as_of, cross_rows=cross, pressure_rows=pressure,
            prereg_p32=prereg_p32, prereg_p33=prereg,
        ),
    }

    extension_parallel = {
        "p3_formula": "UNCHANGED",
        "origin_candidate_model": prereg["extension_origin_model"],
        "replacement": prereg["extension_replacement"],
        "no_repaint": _no_repaint_check(cross, prereg),
        "origin_rules": {
            "new_extreme_resets_origin": False,
            "pullback_compression_confirmed_separately": True,
            "local_segments_keep_parent_path": True,
            "btc_vs_symbol_layers": "PORTFOLIO vs SYMBOL_REFERENCE_ONLY",
        },
        "at_2054_btc_parallel": diagnose_position(
            "BTCUSDT", grouped["BTCUSDT"], as_of_ms=as_of, side="DOWN", layer="PORTFOLIO",
            params=prereg["extension_origin_params"],
            p3_extension_score=isolated["position_gate"]["p3_extension_score"],
        ).to_dict(),
    }

    result = {
        "run_status": "P33_EVALUATION_COMPLETE",
        "p33_version": prereg["diagnostic_version"],
        "extension_replacement": "HOLD",
        "sample_role": prereg["sample_role"],
        "evaluations": evaluations,
        "isolated_2054": isolated,
        "extension_parallel_model": extension_parallel,
        "reload_policy": prereg["reload_requirements"],
        "formal_oos": "HOLD",
        "paper": "HOLD",
        "live": "DENIED",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p33_evaluation_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "eval_count": len(evaluations),
        "isolated_cold_start": isolated["cold_start"]["arm_end"],
        "isolated_position_gates": isolated["position_gate"]["gates"],
        "no_repaint": extension_parallel["no_repaint"]["pass"],
    }, indent=2))


if __name__ == "__main__":
    main()
