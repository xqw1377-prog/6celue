"""P3.9 Strength/Persistence recompare on frozen P3.8D 52 macros."""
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
from engine.three_early_shadow.p36b_universe import load_symbol_metas
from engine.three_early_shadow.p37_replay import load_replay_frames, macro_replay_checkpoints
from engine.three_early_shadow.p37_versions import calibrate_threshold
from engine.three_early_shadow.p38a_eligibility import load_instrument_registry
from engine.three_early_shadow.p39_breadth_pool import classify_macro_pool, summarize_pools
from engine.three_early_shadow.p39_cells import (
    BASELINE_STRENGTH_CELL,
    LEGACY_V0,
    LEGACY_V1,
    LEGACY_V2,
    LEGACY_V3,
    build_grid,
    combination_report_cells,
    persistence_isolation_cells,
    strength_isolation_cells,
)
from engine.three_early_shadow.p39_metrics import (
    aggregate_rows,
    evaluate_macro,
    negative_false_confirm_rate,
)
from engine.three_early_shadow.p39_negatives import group_negative_clusters, replay_cluster
from engine.three_early_shadow.p39_selection import select_isolated
from engine.three_early_shadow.p39_split import SPLIT_TRAIN, SPLIT_VAL, assign_time_forward, chronological_tercile
from engine.three_early_shadow.p39_strength import ablate_core_from_breadth_propagation

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p39_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p39_preregistration.json"
P36B_PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"
P38D_DIFF = ROOT / "analysis" / "three_early_p38d_20260911" / "p38d_macro_contract_diff.json"
P37_COV = ROOT / "analysis" / "three_early_p37_20260911" / "p37_macro_feature_coverage.json"


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _frozen_rows() -> list[dict]:
    p38d = json.loads(P38D_DIFF.read_text(encoding="utf-8"))
    p37 = json.loads(P37_COV.read_text(encoding="utf-8")) if P37_COV.exists() else []
    p37_by = {r["macro_regime_id"]: r for r in p37}
    rows = []
    for d in p38d:
        mid = d["macro_regime_id"]
        legacy = p37_by.get(mid) or {}
        rows.append({
            "macro_regime_id": mid,
            "side": d["side"],
            "as_of_ms": d.get("as_of_ms"),
            "start_ms": legacy.get("start_ms") or d.get("as_of_ms"),
            "end_ms": legacy.get("end_ms") or d.get("as_of_ms"),
            "p37_split": legacy.get("split"),
            "eligible_for_strength_calibration": True,
            "eligible_for_full_candidate_evaluation": bool(d.get("new_full_eligible")),
            "p38d_change_reason": d.get("change_reason"),
        })
    return rows


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    p36b = json.loads(P36B_PREREG.read_text(encoding="utf-8"))
    uni = p36b["universe"]
    frozen = _frozen_rows()
    frozen_ids = {r["macro_regime_id"] for r in frozen}
    print(f"frozen_macros={len(frozen_ids)}", flush=True)

    tagged = assign_time_forward(
        frozen,
        train_fraction=float(prereg["split"]["train_fraction"]),
        purge_ms=int(prereg["split"]["purge_ms"]),
    )
    starts = [int(r["start_ms"]) for r in tagged]
    for row in tagged:
        row["p39_tercile"] = chronological_tercile(int(row["start_ms"]), starts)

    scanned = scan_corpus_extended(
        min_history_days=int(uni["min_history_days"]),
        liquidity_window_days=int(uni["liquidity_window_days"]),
        min_median_notional=float(uni["min_median_notional"]),
    )
    clustered = cluster_events(scanned["events"])
    hierarchical, _ = assign_hierarchy(clustered)
    macro_members: dict[str, list] = defaultdict(list)
    for ev in hierarchical:
        if ev.macro_regime_id:
            macro_members[ev.macro_regime_id].append(ev)

    print("loading frames and metas...", flush=True)
    frames = load_replay_frames(scanned["span_end_ms"])
    metas = load_symbol_metas()
    registry = load_instrument_registry()
    p32 = load_p32_preregistration()
    params = dict(p32["diagnostic_thresholds"])

    checkpoints_by_macro: dict[str, tuple] = {}
    for i, row in enumerate(tagged, 1):
        mid = row["macro_regime_id"]
        members = macro_members.get(mid, [])
        checkpoints_by_macro[mid] = macro_replay_checkpoints(
            mid, members, frames=frames, prereg_p32=p32,
        )
        if i % 10 == 0 or i == len(tagged):
            print(f"replayed macros {i}/{len(tagged)}", flush=True)

    train_macros = [r for r in tagged if r["p39_split"] == SPLIT_TRAIN]
    calibrated = calibrate_threshold(train_macros, checkpoints_by_macro, default=65.0)
    grid = build_grid(calibrated)
    print(f"calibrated_threshold={calibrated} train_n={len(train_macros)}", flush=True)

    rows_by_cell: dict[str, list] = {cid: [] for cid in grid}
    for row in tagged:
        cps = checkpoints_by_macro.get(row["macro_regime_id"], ())
        if not cps:
            continue
        for cid, spec in grid.items():
            met = evaluate_macro(row, cps, spec, params)
            rows_by_cell[cid].append(met)

    train_agg = {
        cid: aggregate_rows([r for r in rows if r.get("split") == SPLIT_TRAIN])
        for cid, rows in rows_by_cell.items()
    }
    val_agg = {
        cid: aggregate_rows([r for r in rows if r.get("split") == SPLIT_VAL])
        for cid, rows in rows_by_cell.items()
    }

    neg_rows = group_negative_clusters(hierarchical)
    max_win = int(prereg["negative_controls"]["max_window_ms"])
    print(f"negative_clusters={len(neg_rows)}", flush=True)
    neg_cps: dict[str, tuple] = {}
    for i, nrow in enumerate(neg_rows, 1):
        neg_cps[nrow["cluster_id"]] = replay_cluster(
            nrow, frames=frames, prereg_p32=p32, max_window_ms=max_win,
        )
        if i % 25 == 0 or i == len(neg_rows):
            print(f"replayed negative clusters {i}/{len(neg_rows)}", flush=True)
    neg_slim = [{k: v for k, v in r.items() if k != "members"} for r in neg_rows]
    false_by_cell = {
        cid: negative_false_confirm_rate(neg_slim, neg_cps, spec, params)
        for cid, spec in grid.items()
    }

    ablation_cells = list(dict.fromkeys([*strength_isolation_cells(), *persistence_isolation_cells()]))
    ablation_val = {}
    ablation_false = {}
    for cid in ablation_cells:
        spec = grid[cid]
        arows = []
        for row in tagged:
            cps = checkpoints_by_macro.get(row["macro_regime_id"], ())
            if not cps:
                continue
            arows.append(evaluate_macro(row, cps, spec, params, transform=ablate_core_from_breadth_propagation))
        ablation_val[cid] = aggregate_rows([r for r in arows if r.get("split") == SPLIT_VAL])
        ablation_false[cid] = negative_false_confirm_rate(
            neg_slim, neg_cps, spec, params, transform=ablate_core_from_breadth_propagation,
        )

    selection = select_isolated(
        val_by_cell=val_agg,
        train_by_cell=train_agg,
        false_by_cell=false_by_cell,
        rows_by_cell=rows_by_cell,
        rule=prereg["selection"],
    )

    pools = []
    for row in tagged:
        pack = classify_macro_pool(
            int(row["as_of_ms"] or row["start_ms"]),
            metas, registry,
            min_history_days=int(uni["min_history_days"]),
            liquidity_window_days=int(uni["liquidity_window_days"]),
            min_median_notional=float(uni["min_median_notional"]),
        )
        pools.append({
            "macro_regime_id": row["macro_regime_id"],
            "side": row["side"],
            **pack["pool"],
        })
    pool_summary = summarize_pools(pools)

    split_counts = {
        "DEV_TRAIN_P39": sum(1 for r in tagged if r["p39_split"] == SPLIT_TRAIN),
        "DEV_VAL_P39": sum(1 for r in tagged if r["p39_split"] == SPLIT_VAL),
        "PURGED_P39": sum(1 for r in tagged if r["p39_split"] == "PURGED_P39"),
        "p37_dev_val_overlap": sum(1 for r in tagged if r.get("p37_split") == "DEV_VAL"),
    }

    strength_sel = selection["strength_isolation"]["decision"]
    persist_sel = selection["persistence_isolation"]["decision"]
    ruling = {
        "ELIGIBILITY_CONTRACT": "FROZEN_P38D",
        "DATA_AND_EVIDENCE_INPUT_COVERAGE": "PASS",
        "EVIDENCE_PREDICTIVE_VALUE": "UNDER_TEST",
        "EXECUTION_FEASIBILITY": "NOT_EVALUATED",
        "STRENGTH_MODEL": strength_sel,
        "PERSISTENCE_MODEL": persist_sel,
        "ARM_POLICY_SELECTION": "HOLD",
        "EXTENSION_SELECTION": "HOLD",
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
        "tuned_after_validation": False,
    }
    result = {
        "run_status": "P39_STRENGTH_PERSISTENCE_RECOMPARE",
        "p39_version": prereg["diagnostic_version"],
        "pass_meaning": prereg["pass_meaning"],
        "calibrated_early_confirmed_threshold": calibrated,
        "split_counts": split_counts,
        "versions": {k: v.to_dict() for k, v in grid.items()},
        "legacy_map": {"V0": LEGACY_V0, "V1": LEGACY_V1, "V2": LEGACY_V2, "V3": LEGACY_V3},
        "strength_isolation_cells": list(strength_isolation_cells()),
        "persistence_isolation_cells": list(persistence_isolation_cells()),
        "combination_cells_report_only": list(combination_report_cells()),
        "train_metrics": train_agg,
        "validation_metrics": val_agg,
        "all_macros_metrics": {cid: aggregate_rows(rows) for cid, rows in rows_by_cell.items()},
        "negative_false_confirmation": false_by_cell,
        "ablation_remove_core_from_breadth_propagation": {
            "validation_metrics": ablation_val,
            "negative_false_confirmation": ablation_false,
        },
        "data_eligible_pool_breadth": pool_summary,
        "selection": selection,
        "ruling": ruling,
        "claims_not_made": prereg["claims_not_made"],
        "preregistration_sha256": sha256_file(PREREG),
        "n_macros": len(tagged),
        "n_negative_clusters": len(neg_slim),
        "span_start_utc": _iso(scanned["span_start_ms"]),
        "span_end_utc": _iso(scanned["span_end_ms"]),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p39_strength_persistence_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )
    (OUT / "p39_per_macro.json").write_text(
        json.dumps(rows_by_cell, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )
    (OUT / "p39_data_eligible_pool.json").write_text(
        json.dumps({"summary": pool_summary, "per_macro": pools}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "calibrated_threshold": calibrated,
        "split_counts": split_counts,
        "pool": pool_summary,
        "strength": selection["strength_isolation"],
        "persistence": selection["persistence_isolation"],
        "ruling": ruling,
        "baseline_val": val_agg.get(BASELINE_STRENGTH_CELL),
    }, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
