"""P3.5 per-event reachability: contract funnel + one-door ablations."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from engine.three_early_shadow.p3_replay import checkpoint_range, parse_utc_ms
from engine.three_early_shadow.p32_replay import P32Flags, run_timeline_p32
from engine.three_early_shadow.p35_classify import classify_event
from engine.three_early_shadow.p35_funnel import extract_funnel
from engine.three_early_shadow.p35_warmup import warmup_at

ROOT = Path(__file__).resolve().parents[2]
PREREG_PATH = ROOT / "tests" / "fixtures" / "three_early" / "p35_preregistration.json"
ABLATION_THRESHOLD = {
    "RELAX_BUILD",
    "RELAX_PERSISTENCE",
    "RELAX_STRUCTURE",
    "RELAX_PROPAGATION",
    "RELAX_BEHAVIOR",
}


def load_p35_preregistration(path: Path | None = None) -> dict[str, Any]:
    return json.loads((path or PREREG_PATH).read_text(encoding="utf-8"))


def in_window_candidates(checkpoints, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    out = []
    for cp in checkpoints:
        if cp.candidate.status != "ENTRY_CANDIDATE":
            continue
        if start_ms <= cp.as_of_ms <= end_ms:
            out.append({
                "as_of_ms": cp.as_of_ms,
                "side": cp.side,
                "action": cp.candidate.candidate_action,
                "strength": cp.strength,
            })
    return out


def diagnose_event(
    scenario: dict[str, Any],
    *,
    cross,
    pressure,
    grouped: dict,
    prereg_p32: dict[str, Any],
    prereg_p35: dict[str, Any],
    dataset_start_ms: int,
) -> dict[str, Any]:
    start = parse_utc_ms(scenario["start_utc"])
    end = parse_utc_ms(scenario["end_utc"])
    warmup_params = prereg_p35["warmup"]
    warm_start = warmup_at(
        as_of_ms=start, pressure_rows=pressure, grouped=grouped, params=warmup_params,
    )
    warm_end = warmup_at(
        as_of_ms=end, pressure_rows=pressure, grouped=grouped, params=warmup_params,
    )
    extend_ms = int(
        next(a["extend_start_ms"] for a in prereg_p35["ablations"] if a["id"] == "RELAX_TIME_ALIGN")
    )
    ablations: dict[str, Any] = {}
    for spec in prereg_p35["ablations"]:
        ablation_id = spec["id"]
        run_start = start
        replay_ablation = ablation_id if ablation_id in ABLATION_THRESHOLD else None
        if ablation_id == "RELAX_TIME_ALIGN":
            run_start = max(dataset_start_ms, start - extend_ms)
        points = checkpoint_range(run_start, end, 15)
        legacy = scenario.get("legacy_reference_ms")
        if legacy:
            points.append(int(legacy))
        tl = run_timeline_p32(
            name=f"P35_{ablation_id}",
            checkpoints_ms=points,
            flags=P32Flags.combined(),
            old_fast_probe_ms=int(legacy) if legacy else None,
            cross_rows=cross,
            pressure_rows=pressure,
            prereg=prereg_p32,
            ablation=replay_ablation,
        )
        cands = in_window_candidates(tl.checkpoints, start, end)
        by_side = {"UP": 0, "DOWN": 0}
        for row in cands:
            if row["side"] in by_side:
                by_side[row["side"]] += 1
        funnel = extract_funnel(tl.checkpoints)
        ablations[ablation_id] = {
            "run_start_ms": run_start,
            "in_window_candidates": len(cands),
            "in_window_candidates_by_side": by_side,
            "candidates": cands,
            "funnel": funnel.to_dict(),
        }
    contract = ablations["CONTRACT"]
    added = {
        key: max(0, row["in_window_candidates"] - contract["in_window_candidates"])
        for key, row in ablations.items()
    }
    labeled = scenario.get("side")
    added_labeled = {
        key: max(
            0,
            row["in_window_candidates_by_side"].get(labeled, 0)
            - contract["in_window_candidates_by_side"].get(labeled, 0),
        ) if labeled in {"UP", "DOWN"} else added[key]
        for key, row in ablations.items()
    }
    labeled_contract = (
        contract["in_window_candidates_by_side"].get(labeled, 0)
        if labeled in {"UP", "DOWN"} else contract["in_window_candidates"]
    )
    funnel_contract = contract["funnel"]
    classification = classify_event(
        scenario=scenario,
        warmup_complete=bool(warm_start.warmup_complete),
        warmup_notes=warm_start.notes,
        contract_candidates=labeled_contract,
        breakout_hits=tuple(funnel_contract["operational_breakout_hits"]),
        ablation_added=added_labeled,
        evidence_intersection=int(funnel_contract["evidence_intersection_count"]),
        first_blocker=funnel_contract["first_blocker"],
        first_funnel_fail=funnel_contract["first_funnel_fail"],
    )
    return {
        "scenario_id": scenario["id"],
        "type": scenario["type"],
        "side": scenario["side"],
        "start_utc": scenario["start_utc"],
        "end_utc": scenario["end_utc"],
        "warmup_start": warm_start.to_dict(),
        "warmup_end": warm_end.to_dict(),
        "ablations": ablations,
        "ablation_added": added,
        "ablation_added_labeled_side": added_labeled,
        "classification": classification,
    }
