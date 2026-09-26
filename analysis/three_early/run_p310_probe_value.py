"""P3.10: evaluate frozen BUILDING/PROBE candidates. No new signals, no Arm edits."""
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
from engine.three_early_shadow.p36_data import to_cross_bars
from engine.three_early_shadow.p37_replay import load_replay_frames, macro_replay_checkpoints
from engine.three_early_shadow.p310_candidates import evaluate_macro_probe, extract_emitted, first_probe
from engine.three_early_shadow.p310_decision import (
    confirmation_by_path,
    coverage_and_lead,
    decide,
    path_rates,
)
from engine.three_early_shadow.p310_decision import negative_probe_table
from engine.three_early_shadow.p310_paths import path_after_probe
from engine.three_early_shadow.p39_negatives import group_negative_clusters, replay_cluster

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p310_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p310_preregistration.json"
P36B_PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"
P38D_DIFF = ROOT / "analysis" / "three_early_p38d_20260911" / "p38d_macro_contract_diff.json"
P39_PER = ROOT / "analysis" / "three_early_p39_20260911" / "p39_per_macro.json"
P37_COV = ROOT / "analysis" / "three_early_p37_20260911" / "p37_macro_feature_coverage.json"


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _btc_price(rows, as_of_ms: int) -> float | None:
    visible = [r for r in rows if r.arrival_time_ms <= as_of_ms]
    return float(visible[-1].close) if visible else None


def _frozen_macros() -> list[dict]:
    p38d = json.loads(P38D_DIFF.read_text(encoding="utf-8"))
    p37 = {r["macro_regime_id"]: r for r in json.loads(P37_COV.read_text(encoding="utf-8"))}
    p39 = json.loads(P39_PER.read_text(encoding="utf-8"))
    p39_by = {r["macro_regime_id"]: r for r in p39["S_COMPOSITE__P_CKPT"]}
    rows = []
    for d in p38d:
        mid = d["macro_regime_id"]
        legacy = p37.get(mid) or {}
        split_row = p39_by.get(mid) or {}
        rows.append({
            "macro_regime_id": mid,
            "side": d["side"],
            "as_of_ms": d.get("as_of_ms"),
            "start_ms": legacy.get("start_ms") or d.get("as_of_ms"),
            "end_ms": legacy.get("end_ms") or d.get("as_of_ms"),
            "split": split_row.get("split"),
            "tercile": split_row.get("tercile"),
        })
    return rows


def _pack_side(rows: list[dict], side: str) -> dict:
    pool = [r for r in rows if r["side"] == side]
    return {
        "coverage": coverage_and_lead(pool),
        "path": path_rates(pool),
        "confirmation": confirmation_by_path(pool),
        "later_better_n": sum(
            1 for r in pool if (r.get("later_better_opportunity") or {}).get("consumed_blocked_later_confirm_entry")
        ),
    }


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    p36b = json.loads(P36B_PREREG.read_text(encoding="utf-8"))
    obs = prereg["path_observation"]
    uni = p36b["universe"]
    frozen = _frozen_macros()
    print(f"frozen_macros={len(frozen)}", flush=True)

    scanned = scan_corpus_extended(
        min_history_days=int(uni["min_history_days"]),
        liquidity_window_days=int(uni["liquidity_window_days"]),
        min_median_notional=float(uni["min_median_notional"]),
    )
    clustered = cluster_events(scanned["events"])
    hierarchical, _ = assign_hierarchy(clustered)
    members: dict[str, list] = defaultdict(list)
    for ev in hierarchical:
        if ev.macro_regime_id:
            members[ev.macro_regime_id].append(ev)

    print("loading frames...", flush=True)
    frames = load_replay_frames(scanned["span_end_ms"])
    btc_rows = to_cross_bars("BTCUSDT", frames["BTCUSDT"])
    p32 = load_p32_preregistration()
    ext_floor = float(p32["diagnostic_thresholds"]["extension_candidate_score"])

    trend_rows = []
    for i, row in enumerate(frozen, 1):
        mid = row["macro_regime_id"]
        mem = members.get(mid, [])
        trends = [e for e in mem if e.event_label == "TREND"]
        if trends:
            row = dict(row)
            row["breakout_time_ms"] = min(trends, key=lambda e: e.observation_start_ms).breakout_time_ms
        cps = macro_replay_checkpoints(mid, mem, frames=frames, prereg_p32=p32)
        ev = evaluate_macro_probe(row, cps, extension_floor=ext_floor)
        if ev["probe"]:
            price = _btc_price(btc_rows, int(ev["probe"]["as_of_ms"]))
            ev["path"] = path_after_probe(
                probe=ev["probe"],
                entry_price=price,
                btc_rows=btc_rows,
                horizon_ms=int(obs["candidate_horizon_ms"]),
                first_segment_ms=int(obs["first_segment_ms"]),
                valid_space_pct=float(obs["valid_space_pct"]),
            )
        else:
            ev["path"] = {"first_event": "NOT_EVALUATED", "detail": "MISS_NO_PROBE", "outcome": None}
        ev["as_of_utc"] = _iso(row.get("as_of_ms"))
        ev["probe_utc"] = _iso(ev["probe"]["as_of_ms"] if ev["probe"] else None)
        ev["breakout_utc"] = _iso(ev.get("breakout_ms"))
        trend_rows.append(ev)
        if i % 10 == 0 or i == len(frozen):
            print(f"replayed macros {i}/{len(frozen)}", flush=True)

    neg_src = group_negative_clusters(hierarchical)
    max_win = int(prereg["negatives"]["max_window_ms"])
    print(f"negative_clusters={len(neg_src)}", flush=True)
    neg_out = []
    for i, nrow in enumerate(neg_src, 1):
        cps = replay_cluster(nrow, frames=frames, prereg_p32=p32, max_window_ms=max_win)
        emitted = extract_emitted(cps)
        probe = first_probe(emitted)
        neg_out.append({
            "cluster_id": nrow["cluster_id"],
            "label": nrow["label"],
            "labels": nrow["labels"],
            "n_events": nrow["n_events"],
            "has_probe": probe is not None,
            "n_emitted": len(emitted),
            "emitted_actions": sorted({e["action"] for e in emitted if e.get("action")}),
            "probe_ms": probe["as_of_ms"] if probe else None,
            "probe_strength": probe["strength"] if probe else None,
        })
        if i % 25 == 0 or i == len(neg_src):
            print(f"replayed negative clusters {i}/{len(neg_src)}", flush=True)

    train = [r for r in trend_rows if r.get("split") == "DEV_TRAIN_P39"]
    val = [r for r in trend_rows if r.get("split") == "DEV_VAL_P39"]
    train_by = {s: _pack_side(train, s) for s in ("UP", "DOWN")}
    val_by = {s: _pack_side(val, s) for s in ("UP", "DOWN")}
    all_by = {s: _pack_side(trend_rows, s) for s in ("UP", "DOWN")}
    neg_tab = negative_probe_table(neg_out)
    trend_probe_rate = {s: all_by[s]["coverage"]["probe_rate"] for s in ("UP", "DOWN")}
    ruling = decide(
        val_by_side=val_by,
        train_by_side=train_by,
        trend_probe_rate=trend_probe_rate,
        negative=neg_tab,
        rule=prereg["tradeoff"],
    )
    result = {
        "run_status": "P310_PROBE_VALUE_EVALUATION",
        "p310_version": prereg["diagnostic_version"],
        "pass_meaning": prereg["pass_meaning"],
        "new_signals": "FORBIDDEN",
        "arm_edited": False,
        "threshold_search": "STOP",
        "n_macros": len(trend_rows),
        "n_negative_clusters": len(neg_out),
        "all_macros": all_by,
        "train": train_by,
        "validation": val_by,
        "negatives": neg_tab,
        "ruling": ruling,
        "follow_on": prereg["allowed_rulings"].get(ruling["ruling"]),
        "preregistration_sha256": sha256_file(PREREG),
        "claims_not_made": [
            "execution_ready",
            "add_on_validated",
            "risk_multiplier_validated",
            "formal_oos",
            "paper_ready",
            "live_approved",
        ],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p310_probe_value_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )
    (OUT / "p310_trend_probe_paths.json").write_text(
        json.dumps(trend_rows, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
    )
    (OUT / "p310_negative_probes.json").write_text(
        json.dumps(neg_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "all_macros": all_by,
        "validation": val_by,
        "negatives": neg_tab,
        "ruling": ruling,
    }, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
