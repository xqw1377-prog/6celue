"""P3.2 comparison: baseline vs arm-only vs strength-only vs combined."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p3_replay import checkpoint_range, load_cross_market, load_market_dataset, parse_utc_ms, run_timeline
from engine.three_early_shadow.p32_path_time import audit_path_times
from engine.three_early_shadow.p32_replay import (
    P32Flags,
    ReplayState,
    load_p32_preregistration,
    run_timeline_p32,
)
from engine.three_early_shadow.p3_replay import group_cross_market

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p32_20260911"
OLD_FAST_PROBE = 1_789_044_844_466


def _metrics(timeline, *, experiment_id: str) -> dict:
    candidates = [
        {
            "as_of_ms": c.as_of_ms,
            "action": c.candidate.candidate_action,
            "shadow_intent_id": c.candidate.shadow_intent_id,
        }
        for c in timeline.checkpoints
        if c.candidate.status == "ENTRY_CANDIDATE"
    ]
    at_2054 = next((c for c in timeline.checkpoints if c.as_of_ms == OLD_FAST_PROBE), None)
    return {
        "experiment_id": experiment_id,
        "first_candidate_ms": timeline.first_candidate_ms,
        "first_candidate_utc": _iso(timeline.first_candidate_ms),
        "candidate_count": len(candidates),
        "candidates": candidates,
        "duplicate_candidates_suppressed": sum(
            1 for c in timeline.checkpoints if "DUPLICATE_CANDIDATE_SUPPRESSED" in c.candidate.block_reasons
        ),
        "at_2054_arm": at_2054.arm_after if at_2054 else None,
        "at_2054_candidate": bool(at_2054 and at_2054.candidate.status == "ENTRY_CANDIDATE"),
        "at_2054_blockers": list(at_2054.candidate.block_reasons) if at_2054 else [],
        "false_positive_candidates": "NOT_EVALUATED",
        "missed_valid_trends": "NOT_EVALUATED",
        "opportunity_loss_after_arm_block": (
            "NOT_EVALUATED" if not candidates else "REQUIRES_OOS_SET"
        ),
    }


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _isolated_2054(cross, pressure, prereg, flags: P32Flags) -> dict:
    """Fresh arm at 2054 with no prior consumption history."""
    state = ReplayState(arm="DISARMED")
    tl = run_timeline_p32(
        name="ISOLATED_2054",
        checkpoints_ms=[OLD_FAST_PROBE],
        flags=flags,
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg,
        initial_state=state,
    )
    cp = tl.checkpoints[0]
    return {
        "purpose": "Extension/symbol/position blocking without prior arm consumption",
        "arm_start": "DISARMED",
        "arm_end": cp.arm_after,
        "candidate": cp.candidate.to_dict(),
        "strength": cp.strength,
        "phase": cp.phase,
        "extension_score": cp.extension.adjusted_score,
        "blockers": list(cp.candidate.block_reasons),
        "not_proof_of_chase_block": True,
    }


def main() -> None:
    prereg = load_p32_preregistration()
    windows = prereg["windows"]
    cross = load_cross_market()
    pressure = load_market_dataset()
    grouped = group_cross_market(cross)
    points = checkpoint_range(
        parse_utc_ms(windows["incident_arm_window_start_utc"]),
        parse_utc_ms(windows["incident_arm_window_end_utc"]),
        int(windows["checkpoint_minutes"]),
    )
    points.append(OLD_FAST_PROBE)

    experiments = []
    # P3 baseline via original replay
    p3_tl = run_timeline(
        name="P3_BASELINE",
        checkpoints_ms=points,
        old_fast_probe_ms=OLD_FAST_PROBE,
        cross_rows=cross,
        pressure_rows=pressure,
    )
    experiments.append(_metrics(p3_tl, experiment_id="P3_BASELINE"))

    for flags in (P32Flags.arm_only(), P32Flags.strength_only(), P32Flags.combined()):
        tl = run_timeline_p32(
            name=flags.experiment_id,
            checkpoints_ms=points,
            flags=flags,
            old_fast_probe_ms=OLD_FAST_PROBE,
            cross_rows=cross,
            pressure_rows=pressure,
            prereg=prereg,
        )
        experiments.append(_metrics(tl, experiment_id=flags.experiment_id))

    # Idempotent re-eval: duplicate 2045 should not add persistence or candidate
    t2030 = parse_utc_ms("2026-09-10T12:30:00Z")
    t2045 = parse_utc_ms("2026-09-10T12:45:00Z")
    tl_once = run_timeline_p32(
        name="IDEMPOTENT",
        checkpoints_ms=[t2030, t2045],
        flags=P32Flags.combined(),
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg,
        initial_state=ReplayState(),
    )
    tl_twice = run_timeline_p32(
        name="IDEMPOTENT",
        checkpoints_ms=[t2030, t2045, t2045],
        flags=P32Flags.combined(),
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg,
        initial_state=ReplayState(),
    )
    idempotent = {
        "single_pass_persistence": tl_once.checkpoints[-1].evidence_persistence,
        "double_pass_persistence": tl_twice.checkpoints[-1].evidence_persistence,
        "double_pass_candidate_count": sum(
            1 for c in tl_twice.checkpoints if c.candidate.status == "ENTRY_CANDIDATE"
        ),
        "pass": (
            tl_twice.checkpoints[-1].evidence_persistence == tl_once.checkpoints[-1].evidence_persistence
            and sum(1 for c in tl_twice.checkpoints if c.candidate.status == "ENTRY_CANDIDATE")
            == sum(1 for c in tl_once.checkpoints if c.candidate.status == "ENTRY_CANDIDATE")
        ),
    }

    path_time = {
        sym: audit_path_times(
            sym, grouped.get(sym, ()), as_of_ms=OLD_FAST_PROBE, side="DOWN",
            params=prereg["diagnostic_thresholds"],
        ).to_dict()
        for sym in ("BTCUSDT", "RENDERUSDT", "LTCUSDT", "OPUSDT")
    }

    isolated = {
        "combined": _isolated_2054(cross, pressure, prereg, P32Flags.combined()),
        "baseline_p3": _isolated_2054(cross, pressure, prereg, P32Flags.baseline()),
    }

    result = {
        "run_status": "P32_COMPARISON_COMPLETE",
        "p32_version": prereg["diagnostic_version"],
        "extension_replacement": "HOLD",
        "sample_role": prereg["sample_role"],
        "experiments": experiments,
        "idempotent_reevaluation": idempotent,
        "path_time_audit_2054": path_time,
        "isolated_2054_diagnosis": isolated,
        "extension_model_note": (
            "global_extension_66_vs_path_22_not_equivalent; path_model_not_new_standard_in_p32"
        ),
        "formal_oos": "HOLD",
        "paper": "HOLD",
        "live": "DENIED",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p32_comparison_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({"experiments": experiments, "idempotent": idempotent}, indent=2))


if __name__ == "__main__":
    main()
