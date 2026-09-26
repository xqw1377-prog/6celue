"""Run the frozen P3 incident, control, and false-break diagnostics."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p2_replay import MARKET_DATASET, load_market_dataset
from engine.three_early_shadow.p3_replay import (
    CROSS_DATASET,
    CROSS_MANIFEST,
    PREREG_PATH,
    checkpoint_range,
    find_false_break_case,
    load_cross_market,
    load_preregistration,
    parse_utc_ms,
    run_timeline,
    sha256_file,
)

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "analysis" / "three_early_p3_20260911"
RESULT = OUT_DIR / "p3_diagnostic_result.json"
OLD_FAST_PROBE_MS = 1789044844466


def iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def compact_checkpoint(item) -> dict:
    selected = item.build_down if item.side == "DOWN" else item.build_up
    return {
        "as_of_ms": item.as_of_ms,
        "as_of_utc": iso(item.as_of_ms),
        "side": item.side,
        "strength": item.strength,
        "phase": item.phase,
        "selected_build_score": selected.score,
        "fast_velocity": selected.fast_velocity,
        "medium_velocity": selected.medium_velocity,
        "slow_velocity": selected.slow_velocity,
        "extension_score": item.extension.adjusted_score,
        "evidence_complete": item.evidence_complete,
        "counter_evidence": [
            evidence.counter_evidence
            for evidence in item.evidence
            if evidence.side == item.side and evidence.counter_evidence
        ],
        "arm_before": item.arm_before,
        "arm_after": item.arm_after,
        "arm_transitions": list(item.arm_transitions),
        "candidate": item.candidate.to_dict(),
        "operational_breakout": item.operational_breakout,
    }


def main() -> None:
    prereg = load_preregistration()
    windows = prereg["windows"]
    params = prereg["diagnostic_thresholds"]
    cross = load_cross_market()
    pressure = load_market_dataset()

    incident_points = checkpoint_range(
        parse_utc_ms(windows["incident_start_utc"]),
        parse_utc_ms(windows["incident_end_utc"]),
        int(windows["checkpoint_minutes"]),
    )
    incident_points.append(OLD_FAST_PROBE_MS)
    incident = run_timeline(
        name="INCIDENT_20260910",
        checkpoints_ms=incident_points,
        old_fast_probe_ms=OLD_FAST_PROBE_MS,
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg,
    )
    untriggered = run_timeline(
        name="PREREGISTERED_UNTRIGGERED_CONTROL",
        checkpoints_ms=checkpoint_range(
            parse_utc_ms(windows["untriggered_start_utc"]),
            parse_utc_ms(windows["untriggered_end_utc"]),
            int(windows["checkpoint_minutes"]),
        ),
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg,
    )
    false_case = find_false_break_case(cross, params=params)
    false_timeline = None
    if false_case:
        false_timeline = run_timeline(
            name="RULE_SELECTED_FALSE_BREAK",
            checkpoints_ms=checkpoint_range(
                int(false_case["breakout_ms"]) - 60 * 60 * 1000,
                int(false_case["reclaim_ms"]) + 60 * 60 * 1000,
                int(windows["checkpoint_minutes"]),
            ),
            cross_rows=cross,
            pressure_rows=pressure,
            prereg=prereg,
        )

    exact_2054 = next(item for item in incident.checkpoints if item.as_of_ms == OLD_FAST_PROBE_MS)
    result = {
        "run_status": "P3_OFFLINE_DIAGNOSTIC_COMPLETE",
        "result_generator": "analysis.three_early.run_p3_diagnostic",
        "contracts": {
            "p3_version": "three-early-p3-diagnostic-v1-20260911",
            "preregistration_sha256": sha256_file(PREREG_PATH),
            "pressure_dataset_sha256": sha256_file(MARKET_DATASET),
            "cross_dataset_sha256": sha256_file(CROSS_DATASET),
            "cross_manifest_sha256": sha256_file(CROSS_MANIFEST),
            "incident_fixture_sha256": prereg["data"]["incident_fixture_sha256"],
            "replay_mode": prereg["data"]["arrival_mode"],
            "formal_oos_evaluation": "HOLD",
            "paper": "HOLD",
            "live": "DENIED",
        },
        "answers": {
            "first_building_ms": incident.first_building_ms,
            "first_building_utc": iso(incident.first_building_ms),
            "first_early_confirmed_ms": incident.first_early_confirmed_ms,
            "first_early_confirmed_utc": iso(incident.first_early_confirmed_ms),
            "first_candidate_ms": incident.first_candidate_ms,
            "first_candidate_utc": iso(incident.first_candidate_ms),
            "candidate_lead_vs_legacy_fast_probe_minutes": incident.candidate_lead_minutes,
            "candidate_failure_evaluated": incident.first_candidate_ms is not None,
            "incident_failure_notes": list(incident.failure_notes),
            "at_2054": compact_checkpoint(exact_2054),
        },
        "incident_timeline": [compact_checkpoint(item) for item in incident.checkpoints],
        "untriggered_control": {
            "summary": {
                "first_building_ms": untriggered.first_building_ms,
                "first_early_confirmed_ms": untriggered.first_early_confirmed_ms,
                "first_candidate_ms": untriggered.first_candidate_ms,
                "failure_notes": list(untriggered.failure_notes),
            },
            "timeline": [compact_checkpoint(item) for item in untriggered.checkpoints],
        },
        "false_break_case": {
            "selection": false_case,
            "summary": None if false_timeline is None else {
                "first_building_ms": false_timeline.first_building_ms,
                "first_early_confirmed_ms": false_timeline.first_early_confirmed_ms,
                "first_candidate_ms": false_timeline.first_candidate_ms,
                "failure_notes": list(false_timeline.failure_notes),
            },
            "timeline": [] if false_timeline is None else [
                compact_checkpoint(item) for item in false_timeline.checkpoints
            ],
        },
        "claims": {
            "entry_output_is_permission": False,
            "execution_evaluated": False,
            "legacy_orders_consumed_shadow_arm": False,
            "three_early_capability": "DIAGNOSTIC_RESULT_ONLY",
            "chase_block_2054": "DIAGNOSTIC_RESULT_ONLY",
        },
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["answers"], ensure_ascii=False, indent=2))
    print(json.dumps(result["false_break_case"]["selection"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
