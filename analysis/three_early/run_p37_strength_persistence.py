"""P3.7 Strength and Persistence selection on Macro Regime units."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p32_replay import load_p32_preregistration
from engine.three_early_shadow.p36a_independence import cluster_events
from engine.three_early_shadow.p36b_corpus import scan_corpus_extended
from engine.three_early_shadow.p36b_hierarchy import assign_hierarchy, macro_regime_report
from engine.three_early_shadow.p36b_split import assign_macro_splits, macro_cross_split_leakage
from engine.three_early_shadow.p37_macro_features import build_macro_feature_table, feature_coverage_summary
from engine.three_early_shadow.p37_metrics import aggregate_version_metrics, evaluate_macro
from engine.three_early_shadow.p37_replay import load_replay_frames, macro_replay_checkpoints
from engine.three_early_shadow.p37_selection import select_persistence_model, select_strength_model
from engine.three_early_shadow.p37_versions import calibrate_threshold, frozen_versions

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p37_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p37_preregistration.json"
P36B_PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"
SPLIT_TRAIN = "DEV_TRAIN"
SPLIT_VAL = "DEV_VAL"


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    p36b = json.loads(P36B_PREREG.read_text(encoding="utf-8"))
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
    macro_report = macro_regime_report(split_events)
    leak = macro_cross_split_leakage(split_events)

    from collections import defaultdict

    macro_members: dict[str, list] = defaultdict(list)
    for ev in split_events:
        if ev.macro_regime_id:
            macro_members[ev.macro_regime_id].append(ev)

    frames = load_replay_frames(scanned["span_end_ms"])
    p32 = load_p32_preregistration()
    params = dict(p32["diagnostic_thresholds"])
    checkpoints_by_macro: dict[str, tuple] = {}
    for macro_id, members in macro_members.items():
        if not any(e.event_label == "TREND" for e in members):
            continue
        checkpoints_by_macro[macro_id] = macro_replay_checkpoints(
            macro_id, members, frames=frames, prereg_p32=p32,
        )

    feature_table = build_macro_feature_table(
        split_events,
        checkpoint_cache=checkpoints_by_macro,
        min_history_days=int(p36b["universe"]["min_history_days"]),
        liquidity_window_days=int(p36b["universe"]["liquidity_window_days"]),
        min_median_notional=float(p36b["universe"]["min_median_notional"]),
    )
    coverage = feature_coverage_summary(feature_table)

    train_rows = [r for r in feature_table if r["split"] == SPLIT_TRAIN and r["eligible_for_strength_calibration"]]
    val_rows = [r for r in feature_table if r["split"] == SPLIT_VAL and r["eligible_for_strength_calibration"]]
    calibrated = calibrate_threshold(train_rows, checkpoints_by_macro, default=65.0)
    versions = frozen_versions(calibrated_threshold=calibrated)

    per_version_train: dict[str, list] = {v: [] for v in versions}
    per_version_val: dict[str, list] = {v: [] for v in versions}
    for row in feature_table:
        if not row["eligible_for_strength_calibration"]:
            continue
        cps = checkpoints_by_macro.get(row["macro_regime_id"], ())
        if not cps:
            continue
        for vid, spec in versions.items():
            met = evaluate_macro(row, cps, spec, params)
            if row["split"] == SPLIT_TRAIN:
                per_version_train[vid].append(met)
            elif row["split"] == SPLIT_VAL:
                per_version_val[vid].append(met)

    train_agg = {v: aggregate_version_metrics(per_version_train[v]) for v in versions}
    val_agg = {v: aggregate_version_metrics(per_version_val[v]) for v in versions}
    strength_sel = select_strength_model(val_agg, prereg["selection"])
    persist_sel = select_persistence_model(val_agg, strength_sel.get("selected"), prereg["selection"])

    ruling = {
        "P36B_HIERARCHY_ENGINEERING": "PASS",
        "P36B_MACRO_COVERAGE": "PASS",
        "P36A_ENTRY_EVENT_COVERAGE": "FAIL",
        "P37_STRENGTH_PERSISTENCE": "COMPLETE",
        "STRENGTH_MODEL": strength_sel["decision"],
        "PERSISTENCE_MODEL": persist_sel["decision"],
        "ARM_LIFECYCLE_FIX": "RETAIN",
        "ARM_POLICY_SELECTION": "HOLD",
        "EXTENSION_SELECTION": "HOLD",
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
    }
    result = {
        "run_status": "P37_STRENGTH_PERSISTENCE_COMPLETE",
        "p37_version": prereg["diagnostic_version"],
        "parameter_changes": "HOLD",
        "data_boundary": prereg["data_boundary"],
        "span_start_utc": _iso(scanned["span_start_ms"]),
        "span_end_utc": _iso(scanned["span_end_ms"]),
        "span_days": scanned["span_days"],
        "macro_regime": macro_report,
        "feature_coverage_summary": coverage,
        "feature_coverage_table": [
            {**row, "start_utc": _iso(row["start_ms"]), "end_utc": _iso(row["end_ms"])}
            for row in feature_table
        ],
        "calibrated_early_confirmed_threshold": calibrated,
        "versions": {k: v.to_dict() for k, v in versions.items()},
        "cross_split_leakage": leak,
        "train_metrics": train_agg,
        "validation_metrics": val_agg,
        "strength_selection": strength_sel,
        "persistence_selection": persist_sel,
        "preregistration_sha256": sha256_file(PREREG),
        "ruling": ruling,
        "claims_not_made": prereg["claims_not_made"],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p37_strength_persistence_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p37_macro_feature_coverage.json").write_text(
        json.dumps(result["feature_coverage_table"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "macro_total": coverage["macro_regime_total"],
        "strength_eligible": coverage["eligible_for_strength_calibration"],
        "full_eval_eligible": coverage["eligible_for_full_candidate_evaluation"],
        "calibrated_threshold": calibrated,
        "validation_metrics_summary": {v: val_agg[v]["by_side"] for v in versions},
        "strength_selection": strength_sel,
        "persistence_selection": persist_sel,
        "cross_split_leakage": leak["cross_split_leakage"],
        "ruling": ruling,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
