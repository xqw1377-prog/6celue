"""P3.5 candidate reachability diagnosis (not model selection)."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p3_replay import group_cross_market, load_cross_market, load_market_dataset
from engine.three_early_shadow.p32_replay import load_p32_preregistration
from engine.three_early_shadow.p35_classify import classify_event
from engine.three_early_shadow.p35_event import diagnose_event, load_p35_preregistration

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p35_20260911"
P34_PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p34_preregistration.json"
P34_RESULT = ROOT / "analysis" / "three_early_p34_20260911" / "p34_selection_result.json"
P33_PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p33_preregistration.json"
INCIDENT = ROOT / "tests" / "fixtures" / "three_early" / "incident_20260910_2054.json"
CROSS = ROOT / "tests" / "fixtures" / "three_early" / "p3_cross_market_20260907_11.jsonl.gz"
PRESSURE = ROOT / "tests" / "fixtures" / "three_early" / "incident_20260910_2054_market.jsonl.gz"


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def verify_locked_hashes(prereg: dict) -> dict:
    locked = prereg["locked_dev_artifacts"]
    actual = {
        "p34_preregistration_sha256": sha256_file(P34_PREREG),
        "p34_selection_result_sha256": sha256_file(P34_RESULT),
        "incident_fixture_sha256": sha256_file(INCIDENT),
        "cross_market_sha256": sha256_file(CROSS),
        "pressure_dataset_sha256": sha256_file(PRESSURE),
    }
    mismatches = {k: {"expected": locked[k], "actual": actual[k]} for k in actual if actual[k] != locked[k]}
    return {"pass": not mismatches, "mismatches": mismatches, "actual": actual}


def load_scenarios() -> list[dict]:
    p33 = json.loads(P33_PREREG.read_text(encoding="utf-8"))
    p34 = json.loads(P34_PREREG.read_text(encoding="utf-8"))
    scenarios = []
    for item in p33["scenarios"]:
        row = dict(item)
        row["locked"] = True
        scenarios.append(row)
    for item in p34["p34_new_scenarios"]:
        row = dict(item)
        row["locked"] = False
        row.setdefault("legacy_reference_ms", None)
        scenarios.append(row)
    return scenarios


def summarize_events(events: list[dict]) -> dict:
    for event in events:
        funnel = event["ablations"]["CONTRACT"]["funnel"]
        added = event.get("ablation_added_labeled_side") or event["ablation_added"]
        labeled = event["side"]
        contract = event["ablations"]["CONTRACT"]
        by_side = contract.get("in_window_candidates_by_side") or {}
        labeled_contract = (
            by_side.get(labeled, 0) if labeled in {"UP", "DOWN"} else contract["in_window_candidates"]
        )
        event["classification"] = classify_event(
            scenario={"type": event["type"], "side": event["side"]},
            warmup_complete=bool(event["warmup_start"]["warmup_complete"]),
            warmup_notes=tuple(event["warmup_start"].get("notes") or ()),
            contract_candidates=labeled_contract,
            breakout_hits=tuple(funnel.get("operational_breakout_hits") or ()),
            ablation_added=added,
            evidence_intersection=int(funnel.get("evidence_intersection_count") or 0),
            first_blocker=funnel.get("first_blocker"),
            first_funnel_fail=funnel.get("first_funnel_fail"),
        )
    classes = Counter(e["classification"]["class"] for e in events)
    reachable_sides = sorted({
        e["side"] for e in events
        if e["classification"]["class"] == "REACHABLE" and e["side"] in {"UP", "DOWN"}
    })
    ablation_reachable_sides = sorted({
        e["side"] for e in events
        if e["side"] in {"UP", "DOWN"} and (
            e["classification"]["class"] == "REACHABLE"
            or any(
                k not in {"CONTRACT", "RELAX_TIME_ALIGN"} and v > 0
                for k, v in (e.get("ablation_added_labeled_side") or e["ablation_added"]).items()
            )
        )
    })
    return {
        "class_counts": dict(classes),
        "reachable_sides": reachable_sides,
        "ablation_reachable_sides": ablation_reachable_sides,
        "resume_arm_extension_selection": {"UP", "DOWN"} <= set(reachable_sides),
    }


def write_result(*, prereg: dict, lock: dict, events: list[dict], dataset_start: int) -> dict:
    summary = summarize_events(events)
    result = {
        "run_status": "P35_REACHABILITY_COMPLETE",
        "p35_version": prereg["diagnostic_version"],
        "locked_hash_check": lock,
        "evaluation_universe": "BTC_DIRECTION_ONLY",
        "terminology": prereg["terminology"],
        "arm_selection": "INSUFFICIENT_EVIDENCE",
        "extension_selection": "INSUFFICIENT_EVIDENCE",
        "arm_risk_comparison_prereq": prereg["arm_risk_comparison_prereq"],
        "extension_next_design": prereg["extension_next_design"],
        **summary,
        "events": events,
        "dataset_start_utc": _iso(dataset_start),
        "formal_oos": "HOLD",
        "paper": "HOLD",
        "live": "DENIED",
        "ruling": {
            "P34_DEVELOPMENT_EVALUATION": "PASS",
            "ARM_SELECTION": "INSUFFICIENT_EVIDENCE",
            "EXTENSION_SELECTION": "INSUFFICIENT_EVIDENCE",
            "P35_REACHABILITY_DIAGNOSIS": "COMPLETE",
            "FORMAL_OOS": "HOLD",
            "PAPER": "HOLD",
            "LIVE": "DENIED",
        },
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p35_reachability_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    return result


def main() -> None:
    prereg = load_p35_preregistration()
    p32 = load_p32_preregistration()
    lock = verify_locked_hashes(prereg)
    if not lock["pass"]:
        raise SystemExit(f"locked artifact hash mismatch: {lock['mismatches']}")

    cross = load_cross_market()
    pressure = load_market_dataset()
    grouped = group_cross_market(cross)
    dataset_start = min(r.arrival_time_ms for r in cross)
    events = []
    for scenario in load_scenarios():
        row = diagnose_event(
            scenario,
            cross=cross,
            pressure=pressure,
            grouped=grouped,
            prereg_p32=p32,
            prereg_p35=prereg,
            dataset_start_ms=dataset_start,
        )
        events.append(row)
        print(
            f"{row['scenario_id']}: {row['classification']['class']} "
            f"cand={row['ablations']['CONTRACT']['in_window_candidates']} "
            f"added_total={row['ablation_added']} "
            f"added_labeled={row['ablation_added_labeled_side']}",
            flush=True,
        )
    result = write_result(prereg=prereg, lock=lock, events=events, dataset_start=dataset_start)
    print(json.dumps({
        "hash_lock": lock["pass"],
        "class_counts": result["class_counts"],
        "reachable_sides": result["reachable_sides"],
        "ablation_reachable_sides": result["ablation_reachable_sides"],
        "resume_arm_extension_selection": result["resume_arm_extension_selection"],
        "events": [
            {
                "id": e["scenario_id"],
                "class": e["classification"]["class"],
                "detail": e["classification"]["detail"],
                "door": e["classification"]["primary_door"],
                "warmup": e["warmup_start"]["warmup_complete"],
                "contract_candidates": e["ablations"]["CONTRACT"]["in_window_candidates"],
                "added": e["ablation_added"],
                "funnel_fail": e["ablations"]["CONTRACT"]["funnel"]["first_funnel_fail"],
            }
            for e in events
        ],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
