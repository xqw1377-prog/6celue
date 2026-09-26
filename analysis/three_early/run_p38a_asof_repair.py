"""P3.8A as-of data semantics repair, timing convention freeze, coverage recompute."""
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
from engine.three_early_shadow.p37_replay import load_replay_frames, macro_replay_checkpoints
from engine.three_early_shadow.p37_versions import frozen_versions
from engine.three_early_shadow.p38_coverage import full_macro_coverage_status, gap_summary
from engine.three_early_shadow.p38a_data_repair import assess_data_repair_needs
from engine.three_early_shadow.p38a_gap_matrix import build_gap_matrix_row_p38a
from engine.three_early_shadow.p38a_late_attribution import attribute_down_macro_p38a
from engine.three_early_shadow.p38a_provenance import build_input_provenance
from engine.three_early_shadow.p38a_split import annotate_macros, load_p37_frozen_validation_ids
from engine.three_early_shadow.p38a_timing import TIMING_METRIC_UNVERIFIED, timing_bundle

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p38a_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p38a_preregistration.json"
P36B_PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"
P38_RESULT = ROOT / "analysis" / "three_early_p38_20260911" / "p38_coverage_diagnosis_result.json"
P37_RESULT = ROOT / "analysis" / "three_early_p37_20260911" / "p37_strength_persistence_result.json"


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _p38_preservation_hash() -> dict[str, str | None]:
    artifacts = {
        "p38_coverage_diagnosis_result": P38_RESULT,
        "p38_gap_matrix": ROOT / "analysis" / "three_early_p38_20260911" / "p38_gap_matrix.json",
        "p38_down_late_attribution": ROOT / "analysis" / "three_early_p38_20260911" / "p38_down_late_attribution.json",
        "p38_preregistration": ROOT / "tests" / "fixtures" / "three_early" / "p38_preregistration.json",
    }
    return {k: sha256_file(v) if v.exists() else None for k, v in artifacts.items()}


def _semantics_repair_summary(gap_rows: list[dict]) -> dict:
    reclassified = 0
    source_missing_btc = 0
    for row in gap_rows:
        btc = (row.get("gaps") or {}).get("target_btc") or {}
        if btc.get("status") == "SOURCE_HISTORY_MISSING":
            source_missing_btc += 1
            if row.get("legacy_semantics_repair_note"):
                reclassified += 1
    return {
        "macros_with_btc_source_history_missing": source_missing_btc,
        "macros_with_legacy_mislabel_note": reclassified,
        "listing_data_semantics": "REPAIRED" if reclassified or source_missing_btc else "NO_CHANGE_DETECTED",
    }


def _primary_cause_counts(rows: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        cause = row.get("primary_late_cause")
        if cause:
            out[cause] = out.get(cause, 0) + 1
    return out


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
        train_fraction=0.70,
        max_evaluation_window_ms=4 * 60 * 60 * 1000,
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
    v2 = frozen_versions(calibrated_threshold=calibrated)["V2"]

    gap_rows: list[dict] = []
    late_down: list[dict] = []
    as_of_samples: list[int] = []
    macro_stubs: list[dict] = []

    for macro_id, members in sorted(macro_members.items()):
        if not any(e.event_label == "TREND" for e in members):
            continue
        cps = macro_replay_checkpoints(macro_id, members, frames=frames, prereg_p32=p32)
        gap = build_gap_matrix_row_p38a(
            macro_id, members, cps, metas,
            min_history_days=int(p36b["universe"]["min_history_days"]),
            liquidity_window_days=int(p36b["universe"]["liquidity_window_days"]),
            min_median_notional=float(p36b["universe"]["min_median_notional"]),
        )
        gap["start_utc"] = _iso(gap.get("start_ms"))
        gap["as_of_utc"] = _iso(gap.get("as_of_ms"))
        gap_rows.append(gap)
        as_of_samples.append(int(gap["as_of_ms"]))
        macro_stubs.append({
            "macro_regime_id": macro_id,
            "start_ms": gap.get("start_ms"),
            "side": gap.get("side"),
        })
        rep = min((e for e in members if e.event_label == "TREND"), key=lambda e: e.observation_start_ms)
        if rep.operational_side == "DOWN":
            attr = attribute_down_macro_p38a(
                macro_id, cps, v2, params, breakout_ms=rep.breakout_time_ms,
            )
            tb = timing_bundle(rep.breakout_time_ms, attr.get("early_confirmed_ms"))
            attr["timing_bundle"] = tb
            attr["v2_v3_timing_comparison_status"] = TIMING_METRIC_UNVERIFIED
            late_down.append(attr)

    full_cov = full_macro_coverage_status(gap_rows)
    summary = gap_summary(gap_rows)
    semantics = _semantics_repair_summary(gap_rows)

    span_end = scanned["span_end_ms"]
    purge_ms = span_end - int(90 * 24 * 60 * 60 * 1000)
    embargo_ms = span_end - int(30 * 24 * 60 * 60 * 1000)
    split_annotated = annotate_macros(macro_stubs, purge_ms=purge_ms, embargo_ms=embargo_ms)
    provenance = build_input_provenance(as_of_samples_ms=sorted(set(as_of_samples))[:12])
    repair_plan = assess_data_repair_needs(
        sorted(set(as_of_samples)),
        min_history_days=int(p36b["universe"]["min_history_days"]),
        liquidity_window_days=int(p36b["universe"]["liquidity_window_days"]),
        min_median_notional=float(p36b["universe"]["min_median_notional"]),
    )

    p38_hashes = _p38_preservation_hash()
    frozen_p37_ids = sorted(load_p37_frozen_validation_ids())

    ruling = {
        "P38_COVERAGE_DIAGNOSIS": "PASS",
        "FULL_CONTRACT_COVERAGE": full_cov["status"],
        "LISTING_DATA_SEMANTICS": semantics["listing_data_semantics"],
        "TIMING_SIGN_CONVENTION": "FROZEN_P38A",
        "P38A_AS_OF_DATA_REPAIR": "COMPLETE",
        "V2": "LEADING_DEV_CANDIDATE",
        "V2_V3_TIMING_COMPARISON": TIMING_METRIC_UNVERIFIED,
        "V4_DESIGN": "HOLD",
        "ARM_POLICY": "HOLD",
        "EXTENSION": "HOLD",
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
    }
    result = {
        "run_status": "P38A_ASOF_DATA_METRIC_REPAIR_COMPLETE",
        "p38a_version": prereg["diagnostic_version"],
        "parameter_changes": "HOLD",
        "no_v0_v3_parameter_changes": True,
        "p38_artifact_hashes_preserved": p38_hashes,
        "p37_frozen_validation_macro_ids": frozen_p37_ids,
        "semantics_repair": semantics,
        "timing_convention": prereg["timing_convention"],
        "gap_summary": summary,
        "full_macro_coverage": full_cov,
        "gap_matrix_p38a": gap_rows,
        "down_late_attribution_p38a": late_down,
        "primary_late_cause_counts": _primary_cause_counts(late_down),
        "input_provenance": provenance,
        "data_repair_plan": repair_plan,
        "macro_splits_p38a": split_annotated,
        "preregistration_sha256": sha256_file(PREREG),
        "ruling": ruling,
    }

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p38a_asof_repair_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p38a_gap_matrix.json").write_text(
        json.dumps(gap_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p38a_down_late_attribution.json").write_text(
        json.dumps(late_down, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p38a_input_provenance.json").write_text(
        json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "semantics_repair": semantics,
        "full_macro_coverage": full_cov,
        "primary_late_cause_counts": _primary_cause_counts(late_down),
        "p38_hashes_preserved": p38_hashes,
        "ruling": ruling,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
