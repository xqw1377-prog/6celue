"""P3.2 Arm state machine: multi-step same transaction and early prearm."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class PrearmRegistration:
    side: str
    invalidation_level: float | None
    structure_level: float | None
    registered_at_ms: int
    active: bool = True


def advance_arm_p32(
    arm: str,
    *,
    side: str,
    strength: str,
    evidence_complete: bool,
    persistence: int,
    persistence_score: float,
    structure_pass: bool,
    invalidation: float | None,
    as_of_ms: int,
    params: dict[str, Any],
    multistep: bool,
    early_prearm: bool,
    prearm: PrearmRegistration | None,
) -> tuple[str, tuple[str, ...], PrearmRegistration | None]:
    transitions: list[str] = []
    reg = prearm

    def step_once(current: str) -> str:
        nonlocal reg
        if current in {"CONSUMED", "COOLDOWN", "LOCKOUT"}:
            return current
        if side not in {"UP", "DOWN"} or strength == "WEAK":
            if current != "DISARMED":
                transitions.append(f"{current}->DISARMED:EVIDENCE_OR_PERSISTENCE_INVALID")
            if reg and reg.active:
                reg.active = False
            return "DISARMED"
        if current == "DISARMED":
            can_prearm = strength != "WEAK"
            if early_prearm:
                can_prearm = (
                    persistence_score >= float(params.get("prearm_min_persistence_score", 55.0))
                    and (structure_pass or not params.get("prearm_requires_structure", True))
                )
            if can_prearm:
                transitions.append("DISARMED->PREARMED:PREARM_REGISTERED")
                reg = PrearmRegistration(
                    side=side,
                    invalidation_level=invalidation,
                    structure_level=invalidation,
                    registered_at_ms=as_of_ms,
                    active=True,
                )
                return "PREARMED"
            return "DISARMED"
        if current == "PREARMED":
            tier_ok = strength in {"BUILDING", "EARLY_CONFIRMED", "CLEAR", "STRONG"}
            if (
                tier_ok
                and evidence_complete
                and persistence >= int(params["evidence_persistence_checkpoints"])
            ):
                transitions.append("PREARMED->ARMED:MINIMUM_EVIDENCE_PERSISTED")
                return "ARMED"
            return "PREARMED"
        if current == "ARMED" and not evidence_complete:
            transitions.append("ARMED->DISARMED:EVIDENCE_INVALID")
            if reg:
                reg.active = False
            return "DISARMED"
        return current

    current = arm
    if multistep:
        for _ in range(4):
            nxt = step_once(current)
            if nxt == current:
                break
            current = nxt
    else:
        current = step_once(current)
    return current, tuple(transitions), reg
