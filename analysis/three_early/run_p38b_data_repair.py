"""P3.8B historical data backfill and coverage re-verification."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p38_coverage import full_macro_coverage_status
from engine.three_early_shadow.p38b_quality import run_quality_acceptance
from engine.three_early_shadow.p38b_repair_manifest import build_repair_manifest
from engine.three_early_shadow.p38b_reverify import compare_coverage
from engine.three_early_shadow.p38b_runner import compute_gap_matrix_corpus
from engine.three_early_shadow.p38b_sync_audit import audit_sync_script
from engine.three_early_shadow.p38b_upsert import run_backfill_batch

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p38b_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p38b_preregistration.json"
P38A_GAP = ROOT / "analysis" / "three_early_p38a_20260911" / "p38a_gap_matrix.json"
P38A_RESULT = ROOT / "analysis" / "three_early_p38a_20260911" / "p38a_asof_repair_result.json"


def _load_baseline_rows() -> list[dict]:
    if P38A_GAP.exists():
        return json.loads(P38A_GAP.read_text(encoding="utf-8"))
    rows, _ = compute_gap_matrix_corpus()
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="P3.8B data repair and coverage re-verify")
    parser.add_argument("--skip-backfill", action="store_true", help="Manifest + quality + reverify only")
    parser.add_argument("--backfill-round", type=int, default=0, help="0=all repair rounds, 1=priority, 2=dynamic")
    parser.add_argument("--dry-run", action="store_true", help="Write manifest only")
    parser.add_argument(
        "--use-existing-manifest",
        action="store_true",
        help="Reuse frozen p38b_repair_manifest.json; skip corpus scan before backfill",
    )
    args = parser.parse_args()

    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    manifest_path = OUT / "p38b_repair_manifest.json"

    audit = audit_sync_script()
    (OUT / "p38b_sync_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )

    baseline_rows = _load_baseline_rows()
    baseline_hashes = {
        "p38a_gap_matrix": sha256_file(P38A_GAP) if P38A_GAP.exists() else None,
        "p38a_asof_repair_result": sha256_file(P38A_RESULT) if P38A_RESULT.exists() else None,
    }

    if args.use_existing_manifest and manifest_path.exists() and not args.dry_run:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        _, scanned = compute_gap_matrix_corpus()
        manifest = build_repair_manifest(
            baseline_rows,
            span_end_ms=int(scanned["span_end_ms"]),
            min_history_days=90,
            liquidity_window_days=30,
        )
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.dry_run:
        print(json.dumps({"status": "DRY_RUN_MANIFEST_ONLY", "manifest": str(manifest_path)}, indent=2))
        return

    backfill_results: list[dict] = []
    conflict_report: list[dict] = []
    if not args.skip_backfill:
        rounds = [1, 2] if args.backfill_round == 0 else [args.backfill_round]
        for rnd in rounds:
            if rnd not in (1, 2):
                continue
            batch = asyncio.run(
                run_backfill_batch(
                    manifest["entries"],
                    priority_round=rnd,
                    retention_years=4.0,
                    trim=False,
                )
            )
            backfill_results.extend(batch)
            for row in batch:
                if row.get("conflict_count"):
                    conflict_report.append({
                        "symbol": row["symbol"],
                        "conflict_count": row["conflict_count"],
                        "conflicts_sample": row.get("conflicts_sample"),
                    })
        (OUT / "p38b_backfill_results.json").write_text(
            json.dumps(backfill_results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        if conflict_report:
            (OUT / "p38b_ohlcv_conflicts.json").write_text(
                json.dumps(conflict_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )

    bounds = manifest["corpus_bounds"]
    quality_symbols = manifest["priority_round_1_symbols"] + [
        e["instrument"] for e in manifest["entries"]
        if e.get("data_layer_role") == "dynamic_breadth_candidate" and e.get("repair_reason") != ["none"]
    ][:12]
    quality = run_quality_acceptance(
        sorted(set(quality_symbols)),
        required_start_ms=int(bounds["required_start_ms"]),
        required_end_ms=int(bounds["required_end_ms"]),
        observation_cutoff_ms=int(bounds["required_end_ms"]),
    )
    (OUT / "p38b_quality_report.json").write_text(
        json.dumps(quality, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )

    after_rows, _ = compute_gap_matrix_corpus()
    comparison = compare_coverage(baseline_rows, after_rows)
    after_cov = full_macro_coverage_status(after_rows)

    data_hashes = {}
    hash_paths = []
    for row in backfill_results:
        if row.get("path"):
            hash_paths.append((row["symbol"], Path(row["path"])))
    if not hash_paths:
        for entry in manifest["entries"]:
            p = (entry.get("existing_range") or {}).get("path")
            if p:
                hash_paths.append((entry["instrument"], Path(p)))
    for sym, path in hash_paths:
        if path.exists():
            data_hashes[sym] = sha256_file(path)

    ruling = {
        "P38B_DATA_REPAIR": "COMPLETE" if not args.skip_backfill else "REVERIFY_ONLY",
        "MODEL_PARAMETER_CHANGES": "FORBIDDEN",
        "LEGACY_VALIDATION_REUSE": "FORBIDDEN",
        "FULL_CONTRACT_COVERAGE": after_cov["status"],
        "STRENGTH_PERSISTENCE": "HOLD",
        "ARM_EXTENSION": "HOLD",
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
    }
    if not after_cov["status"] == "PASS":
        breadth_fail = comparison["after"]["primary_blocking"].get("dynamic_breadth", 0)
        if breadth_fail > 0:
            ruling["BREADTH_STATUS"] = "BREADTH_INSUFFICIENT"

    result = {
        "run_status": "P38B_DATA_REPAIR_AND_REVERIFY_COMPLETE",
        "p38b_version": prereg["diagnostic_version"],
        "sync_audit": audit,
        "baseline_artifact_hashes": baseline_hashes,
        "repair_manifest_sha256": sha256_file(manifest_path),
        "backfill_results_count": len(backfill_results),
        "ohlcv_conflict_symbols": len(conflict_report),
        "quality_acceptance": quality,
        "coverage_comparison": comparison,
        "data_file_hashes_sample": data_hashes,
        "result_sha256_will_be": None,
        "ruling": ruling,
    }
    result_path = OUT / "p38b_data_repair_result.json"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result["result_sha256"] = sha256_file(result_path)
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT / "p38b_gap_matrix.json").write_text(
        json.dumps(after_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )

    print(json.dumps({
        "coverage_before": comparison["before"]["eligible_by_side"],
        "coverage_after": comparison["after"]["eligible_by_side"],
        "pool_counts_after": comparison["after"]["pool_counts"],
        "primary_blocking_after": comparison["after"]["primary_blocking"],
        "full_macro_coverage": after_cov,
        "quality_all_pass": quality["all_pass"],
        "backfill_symbols": len(backfill_results),
        "ruling": ruling,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
