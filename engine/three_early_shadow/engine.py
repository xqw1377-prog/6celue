"""Pure snapshot applicator. No live imports. Never emits orders."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from engine.three_early_shadow.arm import arm_transition_allowed, normalize_arm, probe_is_not_arm
from engine.three_early_shadow.schema import (
    ACTION_NONE,
    ACTION_NORMAL_ENTRY,
    ACTION_PROBE,
    ARM_ARMED,
    ARM_DISARMED,
    CONTRACT_VERSION,
    ENTRY_ACTIONS,
    GATE_ARM_REQUIRED_FOR_ACTION,
    GATE_EARLY_REQUIRED_FOR_NORMAL,
    GATE_EXTENDED_REQUIRES_SCORE,
    GATE_PASS,
    GATE_PROBE_NOT_ARM,
    GATE_STALE_NOT_ARMED,
    GATE_ZERO_NO_INTENT,
    PHASE_EXTENDED,
    PHASE_UNKNOWN,
    PHASES,
    REGIME_UNKNOWN,
    REGIMES,
    RISK_ZERO,
    RISK_TIERS,
    SIDE_UNKNOWN,
    SIDES,
    SIX_FIELDS,
    STATE_MACHINE_VERSION,
    STRENGTH_EARLY_CONFIRMED,
    STRENGTH_UNKNOWN,
    STRENGTHS,
    THRESHOLD_VERSION,
    SixFieldShadowState,
    empty_state,
)

_STRENGTH_RANK = {
    STRENGTH_UNKNOWN: -1,
    "WEAK": 0,
    "BUILDING": 1,
    STRENGTH_EARLY_CONFIRMED: 2,
    "CLEAR": 3,
    "STRONG": 4,
}


def fingerprint_inputs(payload: dict[str, Any]) -> str:
    """Deterministic hash of the inputs that actually enter canonicalize."""
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _canon_enum(value: Any, allowed: frozenset[str], default: str) -> str:
    v = str(value or "").upper().strip()
    return v if v in allowed else default


@dataclass(frozen=True)
class ShadowEvaluation:
    state: SixFieldShadowState
    accepted: bool
    block_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "block_reason": self.block_reason,
            "state": self.state.to_dict(),
        }


def apply_snapshot(
    proposed: dict[str, Any] | None = None,
    *,
    previous: SixFieldShadowState | None = None,
) -> ShadowEvaluation:
    """Apply a proposed six-field snapshot through P1 hard gates.

    Does not score markets. Does not set CHASE_BLOCK. Does not create
    order intents. Same payload always yields the same evaluation.
    """
    prev = previous or empty_state()
    raw = dict(proposed or {})
    # Strip any accidental live-decision keys so they cannot leak.
    raw.pop("order_intent", None)
    raw.pop("place_order", None)
    raw.pop("place_market_order", None)

    as_of_ms = int(raw.get("as_of_ms") or 0)
    data_fresh = bool(raw.get("data_fresh", False))
    reason = str(raw.get("transition_reason") or "")

    fp_src = {
        "as_of_ms": as_of_ms,
        "data_fresh": data_fresh,
        "regime": str(raw.get("regime") or ""),
        "side": str(raw.get("side") or ""),
        "strength": str(raw.get("strength") or ""),
        "phase": str(raw.get("phase") or ""),
        "arm": str(raw.get("arm") or ""),
        "risk_tier": str(raw.get("risk_tier") or ""),
        "entry_action": str(raw.get("entry_action") or ""),
        "extension_score": raw.get("extension_score", None),
        "build_score_up": raw.get("build_score_up", None),
        "build_score_down": raw.get("build_score_down", None),
        "contract_version": CONTRACT_VERSION,
        "state_machine_version": STATE_MACHINE_VERSION,
        "threshold_version": THRESHOLD_VERSION,
    }
    input_hash = fingerprint_inputs(fp_src)

    guards: list[str] = []
    accepted = True
    block = ""

    probe_arm = probe_is_not_arm(str(raw.get("arm") or ""))
    if probe_arm != GATE_PASS:
        guards.append(probe_arm)
        accepted = False
        block = probe_arm

    regime = _canon_enum(raw.get("regime"), REGIMES, REGIME_UNKNOWN)
    side = _canon_enum(raw.get("side"), SIDES, SIDE_UNKNOWN)
    strength = _canon_enum(raw.get("strength"), STRENGTHS, STRENGTH_UNKNOWN)
    phase = _canon_enum(raw.get("phase"), PHASES, PHASE_UNKNOWN)
    risk = _canon_enum(raw.get("risk_tier"), RISK_TIERS, RISK_ZERO)
    action = _canon_enum(raw.get("entry_action"), ENTRY_ACTIONS, ACTION_NONE)

    want_arm = normalize_arm(str(raw.get("arm") or ARM_DISARMED))
    if not want_arm:
        want_arm = ARM_DISARMED
        if str(raw.get("arm") or "").upper().strip() == ACTION_PROBE:
            accepted = False
            block = block or GATE_PROBE_NOT_ARM

    ok_edge, edge_gate = arm_transition_allowed(prev.arm, want_arm)
    guards.append(edge_gate)
    if not ok_edge:
        accepted = False
        block = block or edge_gate
        want_arm = prev.arm

    stale_or_unknown = (not data_fresh) or regime == REGIME_UNKNOWN or side == SIDE_UNKNOWN
    if want_arm == ARM_ARMED and stale_or_unknown:
        guards.append(GATE_STALE_NOT_ARMED)
        accepted = False
        block = block or GATE_STALE_NOT_ARMED
        want_arm = prev.arm if prev.arm != ARM_ARMED else ARM_DISARMED

    ext = raw.get("extension_score", None)
    if phase == PHASE_EXTENDED and ext is None:
        guards.append(GATE_EXTENDED_REQUIRES_SCORE)
        accepted = False
        block = block or GATE_EXTENDED_REQUIRES_SCORE
        phase = PHASE_UNKNOWN

    if action != ACTION_NONE and want_arm != ARM_ARMED:
        guards.append(GATE_ARM_REQUIRED_FOR_ACTION)
        accepted = False
        block = block or GATE_ARM_REQUIRED_FOR_ACTION
        action = ACTION_NONE

    if risk == RISK_ZERO and action != ACTION_NONE:
        guards.append(GATE_ZERO_NO_INTENT)
        accepted = False
        block = block or GATE_ZERO_NO_INTENT
        action = ACTION_NONE

    if action == ACTION_NORMAL_ENTRY and _STRENGTH_RANK.get(strength, -1) < _STRENGTH_RANK[STRENGTH_EARLY_CONFIRMED]:
        guards.append(GATE_EARLY_REQUIRED_FOR_NORMAL)
        accepted = False
        block = block or GATE_EARLY_REQUIRED_FOR_NORMAL
        action = ACTION_NONE

    if accepted:
        guards.append(GATE_PASS)

    intent_id = ""
    if not accepted:
        intent_id = ""

    state = SixFieldShadowState(
        regime=regime,
        side=side,
        strength=strength,
        phase=phase,
        arm=want_arm,
        risk_tier=risk,
        entry_action=action if accepted else ACTION_NONE,
        as_of_ms=as_of_ms,
        data_fresh=data_fresh,
        input_hash=input_hash,
        contract_version=CONTRACT_VERSION,
        state_machine_version=STATE_MACHINE_VERSION,
        threshold_version=THRESHOLD_VERSION,
        transition_reason=reason,
        guard_results=tuple(guards),
        extension_score=None if ext is None else float(ext),
        build_score_up=None if raw.get("build_score_up", None) is None else float(raw.get("build_score_up")),
        build_score_down=None if raw.get("build_score_down", None) is None else float(raw.get("build_score_down")),
        order_intent_id=intent_id,
        extras={"six_fields": list(SIX_FIELDS)},
    )
    return ShadowEvaluation(state=state, accepted=accepted, block_reason=block)
