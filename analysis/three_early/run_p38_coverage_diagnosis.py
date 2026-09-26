"""P3.8 full-feature coverage gap matrix + DOWN late-confirmation attribution."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p32_replay import load_p32_preregistration
from engine.three_early_shadow.p36a_independence import cluster_events
from engine.three_early_shadow.p36b_corpus import scan_corpus_extended
from engine.three_early_shadow.p36b_hierarchy import assign_hierarchy
from engine.three_early_shadow.p36b_split import assign_macro_splits
from engine.three_early_shadow.p36b_universe import load_symbol_metas
from engine.three_early_shadow.p37_metrics import evaluate_macro
from engine.three_early_shadow.p37_replay import load_replay_frames, macro_replay_checkpoints
from engine.three_early_shadow.p37_versions import frozen_versions
from engine.three_early_shadow.p38_coverage import full_macro_coverage_status, gap_summary
from engine.three_early_shadow.p38_gap_matrix import build_gap_matrix_row
from engine.three_early_shadow.p38_late_attribution import attribute_down_macro
from engine.three_early_shadow.p38_score_decomposition import compare_v2_v3

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p38_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p38_preregistration.json"
P36B_PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"
P37_RESULT = ROOT / "analysis" / "three_early_p37_20260911" / "p37_strength_persistence_result.json"
SPLIT_VAL = "DEV_VAL"


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    p36b = json.loads(P36B_PREREG.read_text(encoding="utf-8"))
    p37_ref = json.loads(P37_RESULT.read_text(encoding="utf-8")) if P37_RESULT.exists() else {}

    scanned = scan_corpus_extended(
        min_history_days=int(p36b["universe"]["min_history_days"]),
        liquidity_window_days=int(p36b["universe"]["liquidity_window_days"]),
        min_median_notional=float(p36b["universe"]["min_median_notional"]),
    )
    clustered = cluster_events(scanned["events"])
    hierarchical, _ = assign_hierarchy(clustered)
    split_events = assign_macro_splits(
        hierarchical,
        span_start_ms=scanned["span_start_ms"],
        span_end_ms=scanned["span_end_ms"],
        train_fraction=float(prereg["split"]["train_fraction"]),
        max_evaluation_window_ms=int(prereg["split"]["max_evaluation_window_ms"]),
    )
    macro_members: dict[str, list] = defaultdict(list)
    for ev in split_events:
        if ev.macro_regime_id:
            macro_members[ev.macro_regime_id].append(ev)

    metas = load_symbol_metas()
    frames = load_replay_frames(scanned["span_end_ms"])
    p32 = load_p32_preregistration()
    params = dict(p32["diagnostic_thresholds"])
    calibrated = float(p37_ref.get("calibrated_early_confirmed_threshold") or 65.0)
    versions = frozen_versions(calibrated_threshold=calibrated)
    v2, v3 = versions["V2"], versions["V3"]

    checkpoints_by_macro: dict[str, tuple] = {}
    gap_rows: list[dict] = []
    late_down: list[dict] = []
    val_v2: list[dict] = []
    val_v3: list[dict] = []

    for macro_id, members in sorted(macro_members.items()):
        if not any(e.event_label == "TREND" for e in members):
            continue
        cps = macro_replay_checkpoints(macro_id, members, frames=frames, prereg_p32=p32)
        checkpoints_by_macro[macro_id] = cps
        gap = build_gap_matrix_row(
            macro_id, members, cps, metas,
            min_history_days=int(p36b["universe"]["min_history_days"]),
            liquidity_window_days=int(p36b["universe"]["liquidity_window_days"]),
            min_median_notional=float(p36b["universe"]["min_median_notional"]),
        )
        gap["start_utc"] = _iso(gap.get("start_ms"))
        gap["as_of_utc"] = _iso(gap.get("as_of_ms"))
        gap_rows.append(gap)
        rep = min((e for e in members if e.event_label == "TREND"), key=lambda e: e.observation_start_ms)
        if rep.operational_side == "DOWN":
            attr = attribute_down_macro(macro_id, cps, v2, params, breakout_ms=rep.breakout_time_ms)
            attr["macro_pressure_start_utc"] = _iso(attr.get("macro_pressure_start_ms"))
            attr["early_confirmed_utc"] = _iso(attr.get("early_confirmed_ms"))
            attr["operational_breakout_utc"] = _iso(attr.get("operational_breakout_ms"))
            late_down.append(attr)
        if rep.split == SPLIT_VAL:
            row = {
                "macro_regime_id": macro_id,
                "side": rep.operational_side,
                "split": rep.split,
                "eligible_for_strength_calibration": gap.get("eligible_for_full_candidate_evaluation") or True,
                "eligible_for_full_candidate_evaluation": gap.get("eligible_for_full_candidate_evaluation"),
            }
            val_v2.append({**row, **evaluate_macro(row, cps, v2, params)})
            val_v3.append({**row, **evaluate_macro(row, cps, v3, params)})

    full_cov = full_macro_coverage_status(gap_rows)
    summary = gap_summary(gap_rows)
    raw_scores = (p37_ref.get("strength_selection") or {}).get("scores") or {
        "V2": (p37_ref.get("validation_metrics") or {}).get("V2", {}).get("aggregate_score"),
        "V3": (p37_ref.get("validation_metrics") or {}).get("V3", {}).get("aggregate_score"),
    }
    if raw_scores.get("V2") is None:
        from engine.three_early_shadow.p38_score_decomposition import decompose_version_scores
        raw_scores = {
            "V2": decompose_version_scores(val_v2, "V2")["aggregate_score"],
            "V3": decompose_version_scores(val_v3, "V3")["aggregate_score"],
        }
    score_decomp = compare_v2_v3(val_v2, val_v3, raw_scores=raw_scores)

    ruling = {
        "P37_ENGINEERING": "PASS",
        "V2": "LEADING_DEV_CANDIDATE",
        "STRENGTH_MODEL": "CONTINUE_RESEARCH",
        "PERSISTENCE_MODEL": "CONTINUE_RESEARCH",
        "P36B_MACRO_PRESSURE_COVERAGE": "PASS",
        "FULL_THREE_EARLY_CONTRACT_COVERAGE": full_cov["status"],
        "P38_COVERAGE_LATENESS_DIAGNOSIS": "COMPLETE",
        "ARM_POLICY": "HOLD",
        "EXTENSION": "HOLD",
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
    }
    result = {
        "run_status": "P38_COVERAGE_DIAGNOSIS_COMPLETE",
        "p38_version": prereg["diagnostic_version"],
        "parameter_changes": "HOLD",
        "no_v0_v3_parameter_changes": True,
        "validation_fold_consumed_by_p37": True,
        "p38_descriptive_only": True,
        "gap_summary": summary,
        "full_macro_coverage": full_cov,
        "gap_matrix": gap_rows,
        "down_late_attribution_v2": late_down,
        "score_decomposition_v2_v3": score_decomp,
        "p37_reference_scores": raw_scores,
        "preregistration_sha256": sha256_file(PREREG),
        "ruling": ruling,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p38_coverage_diagnosis_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p38_gap_matrix.json").write_text(
        json.dumps(gap_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p38_down_late_attribution.json").write_text(
        json.dumps(late_down, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "gap_summary": summary,
        "full_macro_coverage": full_cov,
        "down_late_tag_counts": _tag_counts(late_down),
        "score_decomposition": {
            "raw_delta": score_decomp.get("raw_delta_V2_minus_V3"),
            "rounded_delta": score_decomp.get("rounded_delta_3dp"),
            "V2_aggregate": score_decomp["V2"].get("aggregate_score"),
            "V3_aggregate": score_decomp["V3"].get("aggregate_score"),
        },
        "ruling": ruling,
    }, ensure_ascii=False, indent=2))


def _tag_counts(rows: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        for tag in row.get("late_attribution_tags") or []:
            out[tag] = out.get(tag, 0) + 1
    return out


if __name__ == "__main__":
    main()
