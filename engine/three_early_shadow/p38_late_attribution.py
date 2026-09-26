"""P3.8 DOWN macro late-confirmation attribution."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p3_diagnostic import P3Diagnostic
from engine.three_early_shadow.p37_versions import VersionSpec, derive_strength, persistence_satisfied

MS_PER_MIN = 60 * 1000
CONFIRMED = frozenset({"EARLY_CONFIRMED", "CLEAR", "STRONG"})
CHECKPOINT_MIN = 15


def _fam_first(checkpoints: tuple[P3Diagnostic, ...], side: str, family: str) -> int | None:
    for cp in checkpoints:
        for ev in cp.evidence:
            if ev.side == side and ev.family == family and ev.passed:
                return cp.as_of_ms
    return None


def _pressure_start(checkpoints: tuple[P3Diagnostic, ...], side: str, floor: float = 0.05) -> int | None:
    for cp in checkpoints:
        comp = cp.build_down.components if side == "DOWN" else cp.build_up.components
        if float(comp.get("daily_pressure", 0)) >= floor or float(comp.get("four_hour_pressure", 0)) >= floor:
            return cp.as_of_ms
    return None


def _mfe_time(checkpoints: tuple[P3Diagnostic, ...], side: str, breakout_ms: int | None) -> int | None:
    if not breakout_ms:
        return None
    best_t = None
    best_s = -1.0
    for cp in checkpoints:
        if cp.as_of_ms < breakout_ms:
            continue
        s = cp.build_down.score if side == "DOWN" else cp.build_up.score
        if s > best_s:
            best_s = s
            best_t = cp.as_of_ms
    return best_t


def _first_blocking_gate(cp: P3Diagnostic) -> str | None:
    if cp.candidate.block_reasons:
        return str(cp.candidate.block_reasons[0])
    if not cp.evidence_complete:
        return "MINIMUM_EVIDENCE_INCOMPLETE"
    if cp.arm_after not in {"ARMED", "CONSUMED", "PREARMED"}:
        return "ARM_NOT_READY"
    return None


def attribute_down_macro(
    macro_id: str,
    checkpoints: tuple[P3Diagnostic, ...],
    spec: VersionSpec,
    params: dict[str, Any],
    *,
    breakout_ms: int | None = None,
) -> dict[str, Any]:
    side = "DOWN"
    cps = [c for c in checkpoints if c.side in {"UP", "DOWN", "NONE"}]
    if not cps:
        return {"macro_regime_id": macro_id, "side": side, "status": "NO_CHECKPOINTS"}

    if breakout_ms is None:
        for cp in cps:
            if cp.operational_breakout == side:
                breakout_ms = cp.as_of_ms
                break

    strengths = [derive_strength(cp, tuple(cps), spec, params) for cp in cps]
    building_ms = next((cp.as_of_ms for cp, s in zip(cps, strengths) if s == "BUILDING"), None)
    early_ms = next((cp.as_of_ms for cp, s in zip(cps, strengths) if s in CONFIRMED), None)
    struct_ms = _fam_first(cps, side, "structure")
    prop_ms = _fam_first(cps, side, "propagation_hold")
    beh_ms = _fam_first(cps, side, "behavior")
    three_ms = max(t for t in (struct_ms, prop_ms, beh_ms) if t) if any((struct_ms, prop_ms, beh_ms)) else None
    persist_ms = next(
        (cp.as_of_ms for cp in cps if persistence_satisfied(cp, tuple(cps), spec)),
        None,
    )
    pressure_ms = _pressure_start(cps, side)
    mfe_ms = _mfe_time(cps, side, breakout_ms)
    gate = None
    for cp in cps:
        g = _first_blocking_gate(cp)
        if g:
            gate = g
            break

    confirmed_after_move = bool(early_ms and mfe_ms and early_ms > mfe_ms)
    late_tags: list[str] = []
    if early_ms and breakout_ms and early_ms > breakout_ms + 2 * CHECKPOINT_MIN * MS_PER_MIN:
        if pressure_ms and pressure_ms > breakout_ms + CHECKPOINT_MIN * MS_PER_MIN:
            late_tags.append("PRESSURE_LATE")
        if struct_ms and struct_ms > breakout_ms + CHECKPOINT_MIN * MS_PER_MIN:
            late_tags.append("STRUCTURE_LATE")
        if prop_ms and prop_ms > breakout_ms + CHECKPOINT_MIN * MS_PER_MIN:
            late_tags.append("PROPAGATION_LATE")
        if beh_ms and beh_ms > breakout_ms + CHECKPOINT_MIN * MS_PER_MIN:
            late_tags.append("BEHAVIOR_LATE")
        if three_ms and persist_ms and persist_ms > three_ms + CHECKPOINT_MIN * MS_PER_MIN:
            late_tags.append("PERSISTENCE_LATE")
        if three_ms and early_ms and early_ms >= three_ms + 2 * CHECKPOINT_MIN * MS_PER_MIN:
            late_tags.append("UPDATE_CADENCE_LATE")
        if three_ms and persist_ms and early_ms and early_ms > persist_ms + CHECKPOINT_MIN * MS_PER_MIN:
            late_tags.append("THRESHOLD_LATE")
    if not late_tags and confirmed_after_move:
        late_tags.append("THRESHOLD_LATE")

    return {
        "macro_regime_id": macro_id,
        "side": side,
        "version": spec.version_id,
        "macro_pressure_start_ms": pressure_ms,
        "building_first_ms": building_ms,
        "three_evidence_first_complete_ms": three_ms,
        "structure_first_ms": struct_ms,
        "propagation_first_ms": prop_ms,
        "behavior_first_ms": beh_ms,
        "persistence_satisfied_ms": persist_ms,
        "early_confirmed_ms": early_ms,
        "operational_breakout_ms": breakout_ms,
        "move_completion_at_confirmation_ms": mfe_ms,
        "first_blocking_gate": gate,
        "confirmed_after_move": confirmed_after_move,
        "late_attribution_tags": sorted(set(late_tags)),
        "checkpoint_cadence_minutes": CHECKPOINT_MIN,
        "persistence_checkpoint_count_legacy": 2,
    }
