"""P3.6B macro/episode hierarchy + extended history + dynamic universe."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p36_coverage import coverage_counts, coverage_status
from engine.three_early_shadow.p36a_coverage import independence_coverage_status
from engine.three_early_shadow.p36a_independence import (
    cluster_events,
    independence_report,
    signed_bucket,
)
from engine.three_early_shadow.p36b_corpus import corpus_input_hash, scan_corpus_extended
from engine.three_early_shadow.p36b_coverage import clustering_verdict, macro_coverage_status
from engine.three_early_shadow.p36b_hierarchy import assign_hierarchy, macro_regime_report
from engine.three_early_shadow.p36b_split import assign_macro_splits, macro_cross_split_leakage

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p36b_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"
MS_PER_DAY = 24 * 60 * 60 * 1000


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    scanned = scan_corpus_extended(
        min_history_days=int(prereg["universe"]["min_history_days"]),
        liquidity_window_days=int(prereg["universe"]["liquidity_window_days"]),
        min_median_notional=float(prereg["universe"]["min_median_notional"]),
    )
    clustered = cluster_events(scanned["events"])
    hierarchical, macro_diag = assign_hierarchy(clustered)
    split_events = assign_macro_splits(
        hierarchical,
        span_start_ms=scanned["span_start_ms"],
        span_end_ms=scanned["span_end_ms"],
        train_fraction=float(prereg["split"]["train_fraction"]),
        max_evaluation_window_ms=int(prereg["split"]["max_evaluation_window_ms"]),
    )
    ind_report = independence_report(split_events)
    macro_report = macro_regime_report(split_events)
    raw_cov = coverage_status(coverage_counts(split_events))
    ind_cov = independence_coverage_status(ind_report)
    macro_cov = macro_coverage_status(macro_report)
    leak = macro_cross_split_leakage(split_events)
    verdict = clustering_verdict(
        macro_diag,
        macro_report,
        raw_up=macro_report["raw_trend_up"],
        raw_down=macro_report["raw_trend_down"],
    )
    span_days = (scanned["span_end_ms"] - scanned["span_start_ms"]) / MS_PER_DAY
    ruling = {
        "P36_LABEL_CONTRACT": "PASS",
        "P36A_CLUSTERING_ENGINEERING": "PASS",
        "P36A_CROSS_SPLIT_LEAKAGE": "PASS" if leak["cross_split_leakage"] == 0 else "FAIL",
        "P36A_INDEPENDENT_COVERAGE": ind_cov["status"],
        "P36B_HIERARCHY_AND_HISTORY": "COMPLETE",
        "P36B_MACRO_COVERAGE": macro_cov["status"],
        "P36B_CLUSTERING_VERDICT": verdict,
        "STRENGTH_PERSISTENCE": "HOLD",
        "EXTENSION": "HOLD",
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
    }
    p36a_ref = {
        "candidate_precision_descriptive": 0.80,
        "false_candidate_rate_per_day": 0.0066,
        "early_confirmed_to_early_entry": "0/2",
        "unit_warning": "P36A 50-cluster regression set; only 6 independent trend clusters — not valid for strength model",
        "false_candidate_denominator": "full_continuous_monitoring_days",
        "false_candidate_denominator_days": round(span_days, 2),
        "do_not_dilute_with_unsampled_blank_time": True,
    }
    result = {
        "run_status": "P36B_HIERARCHY_COMPLETE",
        "p36b_version": prereg["diagnostic_version"],
        "parameter_changes": "HOLD",
        "span_start_utc": _iso(scanned["span_start_ms"]),
        "span_end_utc": _iso(scanned["span_end_ms"]),
        "span_days": scanned["span_days"],
        "span_mode": scanned["span_mode"],
        "universe": scanned["universe"],
        "universe_gate": scanned["universe_gate"],
        "raw_coverage": raw_cov,
        "independence": ind_report,
        "independence_coverage": ind_cov,
        "macro_regime": macro_report,
        "macro_coverage": macro_cov,
        "macro_regime_diagnostics": [
            {
                **row,
                "start_utc": _iso(row["start_ms"]),
                "end_utc": _iso(row["end_ms"]),
            }
            for row in macro_diag
        ],
        "cross_split_leakage": leak,
        "clustering_verdict": verdict,
        "p36a_regression_set_limits": p36a_ref,
        "corpus_input_hash": corpus_input_hash({
            "span_hash": scanned["span_hash"],
            "universe_version": scanned["universe_version"],
            "event_count": len(scanned["events"]),
        }),
        "preregistration_sha256": sha256_file(PREREG),
        "ruling": ruling,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p36b_hierarchy_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p36b_macro_diagnostics.json").write_text(
        json.dumps(result["macro_regime_diagnostics"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "span_days": scanned["span_days"],
        "raw_trend_up": macro_report["raw_trend_up"],
        "raw_trend_down": macro_report["raw_trend_down"],
        "macro_trend_up": macro_report["macro_trend_up"],
        "macro_trend_down": macro_report["macro_trend_down"],
        "entry_episode_up": macro_report["entry_episode_up"],
        "entry_episode_down": macro_report["entry_episode_down"],
        "macro_coverage": macro_cov,
        "independence_coverage": ind_cov["status"],
        "cross_split_leakage": leak["cross_split_leakage"],
        "clustering_verdict": verdict,
        "ruling": ruling,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
