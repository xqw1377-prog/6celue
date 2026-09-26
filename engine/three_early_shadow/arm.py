"""Entry Arm lifecycle. PROBE is not a state on this machine."""
from __future__ import annotations

from engine.three_early_shadow.schema import (
    ARM_ARMED,
    ARM_CONSUMED,
    ARM_COOLDOWN,
    ARM_DISARMED,
    ARM_SUCCESS_PATH_P1,
    ARM_LOCKOUT,
    ARM_PREARMED,
    ARM_STATES,
    GATE_ARM_SKIP_ILLEGAL,
    GATE_PASS,
    GATE_PROBE_NOT_ARM,
)

# Legal one-step edges for P1. No skip DISARMED → ARMED.
_EDGES = frozenset({
    (ARM_DISARMED, ARM_PREARMED),
    (ARM_PREARMED, ARM_ARMED),
    (ARM_PREARMED, ARM_DISARMED),
    (ARM_ARMED, ARM_CONSUMED),
    (ARM_ARMED, ARM_DISARMED),
    (ARM_CONSUMED, ARM_COOLDOWN),
    (ARM_COOLDOWN, ARM_PREARMED),
    (ARM_COOLDOWN, ARM_DISARMED),
    (ARM_LOCKOUT, ARM_DISARMED),
    (ARM_PREARMED, ARM_LOCKOUT),
    (ARM_ARMED, ARM_LOCKOUT),
    (ARM_COOLDOWN, ARM_LOCKOUT),
})


def probe_is_not_arm(value: str) -> str:
    v = str(value or "").upper().strip()
    if v == "PROBE":
        return GATE_PROBE_NOT_ARM
    return GATE_PASS


def normalize_arm(value: str) -> str:
    v = str(value or "").upper().strip()
    if v == "PROBE":
        return ""
    if v in ARM_STATES:
        return v
    if v in {"OFF", "NONE", ""}:
        return ARM_DISARMED
    return ""


def arm_transition_allowed(current: str, target: str) -> tuple[bool, str]:
    cur = normalize_arm(current) or ARM_DISARMED
    nxt = normalize_arm(target)
    if not nxt:
        return False, GATE_PROBE_NOT_ARM if str(target).upper().strip() == "PROBE" else GATE_ARM_SKIP_ILLEGAL
    if cur == nxt:
        return True, GATE_PASS
    if (cur, nxt) in _EDGES:
        return True, GATE_PASS
    return False, GATE_ARM_SKIP_ILLEGAL


def p1_success_path() -> tuple[str, ...]:
    """Successful intent path only; fallback transitions are in ``_EDGES``."""
    return ARM_SUCCESS_PATH_P1
