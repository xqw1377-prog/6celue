"""Persistence clocks on the frozen COMBINED contract. Rules are not changed."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p3_diagnostic import P3Diagnostic
from engine.three_early_shadow.p3_replay import checkpoint_range
from engine.three_early_shadow.p32_replay import P32Flags, run_timeline_p32
from engine.three_early_shadow.p36_schema import CanonicalEvent


def _families(cp: P3Diagnostic) -> dict[str, bool]:
    return {e.family: e.passed for e in cp.evidence if e.side == cp.side}


def _intersection(cp: P3Diagnostic) -> bool:
    fam = _families(cp)
    return bool(fam.get("structure") and fam.get("propagation_hold") and fam.get("behavior"))


def persistence_clocks(checkpoints: tuple[P3Diagnostic, ...], event: CanonicalEvent) -> dict[str, Any]:
    first_three = next((c.as_of_ms for c in checkpoints if _intersection(c)), None)
    consecutive = 0
    max_run = 0
    run = 0
    first_persist2 = None
    for cp in checkpoints:
        if _intersection(cp):
            run += 1
            max_run = max(max_run, run)
            consecutive = run * 15
        else:
            run = 0
        if first_persist2 is None and cp.evidence_persistence >= 2 and _intersection(cp):
            first_persist2 = cp.as_of_ms
    htf_last = None
    for cp in checkpoints:
        daily = cp.build_down.components if cp.side == "DOWN" else cp.build_up.components
        htf_last = {
            "as_of_ms": cp.as_of_ms,
            "daily_pressure": float(daily.get("daily_pressure", 0.0)),
            "four_hour_pressure": float(daily.get("four_hour_pressure", 0.0)),
            "strength": cp.strength,
        }
    return {
        "event_id": event.event_id,
        "htf_pressure_at_last_checkpoint": htf_last,
        "three_evidence_first_ms": first_three,
        "three_evidence_max_consecutive_minutes": max_run * 15,
        "persistence2_first_ms": first_persist2,
        "runtime_breakout_ms": event.breakout_time_ms,
        "early_confirmed_first_ms": next(
            (c.as_of_ms for c in checkpoints if c.strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"}),
            None,
        ),
        "candidate_actions": [
            {"as_of_ms": c.as_of_ms, "side": c.side, "action": c.candidate.candidate_action, "strength": c.strength}
            for c in checkpoints if c.candidate.status == "ENTRY_CANDIDATE"
        ],
    }


def replay_event_contract(
    event: CanonicalEvent,
    *,
    cross,
    pressure,
    prereg_p32,
) -> tuple[tuple, dict[str, Any]]:
    points = checkpoint_range(event.observation_start_ms, event.evaluation_end_ms, 15)
    if event.breakout_time_ms:
        points.append(int(event.breakout_time_ms))
    tl = run_timeline_p32(
        name=event.event_id,
        checkpoints_ms=sorted(set(points)),
        flags=P32Flags.combined(),
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg_p32,
    )
    return tl.checkpoints, persistence_clocks(tl.checkpoints, event)
