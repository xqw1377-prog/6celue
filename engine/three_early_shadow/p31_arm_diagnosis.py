"""P3.1 Arm transition root-cause diagnosis.

Explains which gates block each transition, whether multi-step advancement
within one decision transaction would change the outcome, and whether PREARMED
could register direction/structure/invalidation before early confirmation.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.three_early_shadow.p3_replay import _strength


@dataclass(frozen=True)
class ArmGate:
    name: str
    required: str
    actual: str
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ArmTransitionDiagnosis:
    as_of_ms: int
    arm_before: str
    arm_after_actual: str
    arm_after_possible_same_transaction: str
    strength: str
    side: str
    score: float
    evidence_complete: bool
    evidence_persistence: int
    gates_for_prearmed_to_armed: tuple[ArmGate, ...]
    gates_for_disarmed_to_prearmed: tuple[ArmGate, ...]
    blocking_reasons: tuple[str, ...]
    artificial_one_step_delay: bool
    call_frequency_dependent: bool
    multi_pass_arm_sequence: tuple[str, ...]
    prearm_registration: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "gates_for_prearmed_to_armed": [g.to_dict() for g in self.gates_for_prearmed_to_armed],
            "gates_for_disarmed_to_prearmed": [g.to_dict() for g in self.gates_for_disarmed_to_prearmed],
            "blocking_reasons": list(self.blocking_reasons),
            "multi_pass_arm_sequence": list(self.multi_pass_arm_sequence),
        }


def _gate(name: str, required: str, actual: str, passed: bool) -> ArmGate:
    return ArmGate(name=name, required=required, actual=actual, passed=passed)


def _arm_gates(
    *,
    arm: str,
    side: str,
    strength: str,
    complete: bool,
    persistence: int,
    params: dict[str, Any],
) -> tuple[tuple[ArmGate, ...], tuple[ArmGate, ...], list[str]]:
    """Return (disarmed->prearmed gates, prearmed->armed gates, blockers)."""
    blockers: list[str] = []
    d2p = (
        _gate("side_valid", "UP or DOWN", side, side in {"UP", "DOWN"}),
        _gate("strength_not_weak", "not WEAK", strength, strength != "WEAK"),
    )
    p2a = (
        _gate("arm_is_prearmed", "PREARMED", arm, arm == "PREARMED"),
        _gate(
            "strength_tier",
            "EARLY_CONFIRMED|CLEAR|STRONG",
            strength,
            strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"},
        ),
        _gate("minimum_evidence", "3/3 families", f"{3 if complete else '<3'}/3", complete),
        _gate(
            "evidence_persistence",
            f">={params['evidence_persistence_checkpoints']}",
            str(persistence),
            persistence >= int(params["evidence_persistence_checkpoints"]),
        ),
    )
    if not d2p[0].passed or not d2p[1].passed:
        blockers.append("DISARMED_TO_PREARMED_BLOCKED")
    if arm == "PREARMED":
        for gate in p2a:
            if not gate.passed:
                blockers.append(f"PREARMED_TO_ARMED:{gate.name}")
    return d2p, p2a, blockers


def advance_arm_one_step(
    arm: str,
    *,
    side: str,
    strength: str,
    complete: bool,
    persistence: int,
    params: dict[str, Any],
) -> tuple[str, str | None]:
    """Apply one P3 arm transition step. Returns (new_arm, transition_label)."""
    if arm in {"DISARMED", "PREARMED", "ARMED"}:
        if side not in {"UP", "DOWN"} or strength == "WEAK":
            if arm != "DISARMED":
                return "DISARMED", f"{arm}->DISARMED:EVIDENCE_OR_SCORE_INVALID"
            return arm, None
        if arm == "DISARMED":
            return "PREARMED", "DISARMED->PREARMED:BUILDING_OBSERVED"
        if arm == "PREARMED" and strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"} and complete:
            if persistence >= int(params["evidence_persistence_checkpoints"]):
                return "ARMED", "PREARMED->ARMED:MINIMUM_EVIDENCE_PERSISTED"
        if arm == "ARMED" and not complete:
            return "DISARMED", "ARMED->DISARMED:EVIDENCE_INVALID"
    return arm, None


def advance_arm_same_transaction(
    arm: str,
    *,
    side: str,
    strength: str,
    complete: bool,
    persistence: int,
    params: dict[str, Any],
    max_steps: int = 4,
) -> tuple[str, tuple[str, ...]]:
    """Advance arm through all legal transitions in one transaction."""
    sequence: list[str] = []
    current = arm
    for _ in range(max_steps):
        nxt, label = advance_arm_one_step(
            current,
            side=side,
            strength=strength,
            complete=complete,
            persistence=persistence,
            params=params,
        )
        if label:
            sequence.append(label)
        if nxt == current:
            break
        current = nxt
    return current, tuple(sequence)


def diagnose_arm_at_checkpoint(
    *,
    as_of_ms: int,
    arm_before: str,
    side: str,
    score: float,
    evidence_complete: bool,
    evidence_persistence: int,
    params: dict[str, Any],
    registered_support: float | None,
    registered_resistance: float | None,
    actual_arm_after: str,
) -> ArmTransitionDiagnosis:
    strength = _strength(score, evidence_complete, evidence_persistence, params)
    d2p, p2a, blockers = _arm_gates(
        arm=arm_before,
        side=side,
        strength=strength,
        complete=evidence_complete,
        persistence=evidence_persistence,
        params=params,
    )
    # P3 actual: only one step per checkpoint via elif chain starting at DISARMED.
    _, actual_seq = advance_arm_same_transaction(
        arm_before,
        side=side,
        strength=strength,
        complete=evidence_complete,
        persistence=evidence_persistence,
        params=params,
        max_steps=1,
    )
    multi_arm, multi_seq = advance_arm_same_transaction(
        arm_before,
        side=side,
        strength=strength,
        complete=evidence_complete,
        persistence=evidence_persistence,
        params=params,
        max_steps=4,
    )
    artificial = (
        arm_before == "DISARMED"
        and multi_arm == "ARMED"
        and actual_arm_after == "PREARMED"
    )
    call_freq = multi_arm != actual_arm_after
    invalidation = registered_support if side == "UP" else registered_resistance
    prearm_reg = {
        "allowed_before_early_confirm": "PROPOSED_NOT_IN_P3",
        "side": side if arm_before in {"DISARMED", "PREARMED"} or multi_arm in {"PREARMED", "ARMED"} else "",
        "registered_invalidation": invalidation,
        "is_entry_permission": False,
        "note": "PREARMED should register direction/structure/invalidation without granting entry",
    }
    return ArmTransitionDiagnosis(
        as_of_ms=as_of_ms,
        arm_before=arm_before,
        arm_after_actual=actual_arm_after,
        arm_after_possible_same_transaction=multi_arm,
        strength=strength,
        side=side,
        score=round(score, 6),
        evidence_complete=evidence_complete,
        evidence_persistence=evidence_persistence,
        gates_for_disarmed_to_prearmed=d2p,
        gates_for_prearmed_to_armed=p2a,
        blocking_reasons=tuple(blockers),
        artificial_one_step_delay=artificial,
        call_frequency_dependent=call_freq,
        multi_pass_arm_sequence=multi_seq,
        prearm_registration=prearm_reg,
    )
