"""SIX FIELD SHADOW STATE — frozen enumerations and snapshot.

The six fields are independent. side and strength must not be folded into
one Direction object. PROBE is an entry_action, never an arm state.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

CONTRACT_VERSION = "THREE_EARLY_TREND_ENGINE_V1.1_REPLAY_CONTRACT"
STATE_MACHINE_VERSION = "six-field-shadow-p1-20260911"
# Diagnostic only. Formal thresholds are NOT registered in P1.
THRESHOLD_VERSION = "UNREGISTERED"

SIX_FIELDS = ("regime", "side", "strength", "phase", "arm", "risk_tier")

REGIME_RANGE = "RANGE"
REGIME_TRANSITION = "TRANSITION"
REGIME_TREND = "TREND"
REGIME_UNKNOWN = "UNKNOWN"
REGIMES = frozenset({REGIME_RANGE, REGIME_TRANSITION, REGIME_TREND, REGIME_UNKNOWN})

SIDE_NONE = "NONE"
SIDE_UP = "UP"
SIDE_DOWN = "DOWN"
SIDE_UNKNOWN = "UNKNOWN"
SIDES = frozenset({SIDE_NONE, SIDE_UP, SIDE_DOWN, SIDE_UNKNOWN})

STRENGTH_WEAK = "WEAK"
STRENGTH_BUILDING = "BUILDING"
STRENGTH_EARLY_CONFIRMED = "EARLY_CONFIRMED"
STRENGTH_CLEAR = "CLEAR"
STRENGTH_STRONG = "STRONG"
STRENGTH_UNKNOWN = "UNKNOWN"
STRENGTHS = frozenset({
    STRENGTH_WEAK, STRENGTH_BUILDING, STRENGTH_EARLY_CONFIRMED,
    STRENGTH_CLEAR, STRENGTH_STRONG, STRENGTH_UNKNOWN,
})

PHASE_LATENT = "LATENT"
PHASE_ACCUMULATING = "ACCUMULATING"
PHASE_TRIGGER_READY = "TRIGGER_READY"
PHASE_RELEASE = "RELEASE"
PHASE_EXPANSION = "EXPANSION"
PHASE_EXTENDED = "EXTENDED"
PHASE_PULLBACK = "PULLBACK"
PHASE_RELOAD = "RELOAD"
PHASE_EXHAUSTION = "EXHAUSTION"
PHASE_UNKNOWN = "UNKNOWN"
PHASES = frozenset({
    PHASE_LATENT, PHASE_ACCUMULATING, PHASE_TRIGGER_READY, PHASE_RELEASE,
    PHASE_EXPANSION, PHASE_EXTENDED, PHASE_PULLBACK, PHASE_RELOAD,
    PHASE_EXHAUSTION, PHASE_UNKNOWN,
})

ARM_DISARMED = "DISARMED"
ARM_PREARMED = "PREARMED"
ARM_ARMED = "ARMED"
ARM_CONSUMED = "CONSUMED"
ARM_COOLDOWN = "COOLDOWN"
ARM_LOCKOUT = "LOCKOUT"
ARM_STATES = frozenset({
    ARM_DISARMED, ARM_PREARMED, ARM_ARMED, ARM_CONSUMED, ARM_COOLDOWN, ARM_LOCKOUT,
})
# P1 successful submission path. This is not the complete lifecycle:
# PREARMED/ARMED may immediately fall back to DISARMED on stale data,
# invalidated evidence, or a risk interrupt. CONSUMED cannot jump to ARMED.
ARM_SUCCESS_PATH_P1 = (ARM_DISARMED, ARM_PREARMED, ARM_ARMED, ARM_CONSUMED)

ACTION_NONE = "NONE"
ACTION_PROBE = "PROBE"
ACTION_EARLY_ENTRY = "EARLY_ENTRY"
ACTION_NORMAL_ENTRY = "NORMAL_ENTRY"
ACTION_RELOAD_ENTRY = "RELOAD_ENTRY"
ENTRY_ACTIONS = frozenset({
    ACTION_NONE, ACTION_PROBE, ACTION_EARLY_ENTRY, ACTION_NORMAL_ENTRY, ACTION_RELOAD_ENTRY,
})

RISK_ZERO = "ZERO"
RISK_MICRO = "MICRO"
RISK_REDUCED = "REDUCED"
RISK_NORMAL = "NORMAL"
RISK_TIERS = frozenset({RISK_ZERO, RISK_MICRO, RISK_REDUCED, RISK_NORMAL})

# Schema hard gates. None of these is CHASE_BLOCK (P3).
GATE_PROBE_NOT_ARM = "PROBE_IS_ENTRY_ACTION_NOT_ARM"
GATE_STALE_NOT_ARMED = "UNKNOWN_OR_STALE_NOT_ARMED"
GATE_ARM_REQUIRED_FOR_ACTION = "ARM_NOT_ARMED_NO_ACTION"
GATE_ZERO_NO_INTENT = "RISK_ZERO_NO_INTENT"
GATE_EARLY_REQUIRED_FOR_NORMAL = "STRENGTH_BELOW_EARLY_NO_NORMAL_ENTRY"
GATE_EXTENDED_REQUIRES_SCORE = "EXTENDED_REQUIRES_EXTENSION_SCORE"
GATE_ARM_SKIP_ILLEGAL = "ARM_LIFECYCLE_SKIP_ILLEGAL"
GATE_PASS = "PASS"


def _one_of(value: str, allowed: frozenset[str], default: str) -> str:
    v = str(value or "").upper().strip()
    return v if v in allowed else default


@dataclass(frozen=True)
class SixFieldShadowState:
    """Canonical P1 snapshot. Scored scores are absent until P2/P3."""

    regime: str = REGIME_UNKNOWN
    side: str = SIDE_UNKNOWN
    strength: str = STRENGTH_UNKNOWN
    phase: str = PHASE_UNKNOWN
    arm: str = ARM_DISARMED
    risk_tier: str = RISK_ZERO
    entry_action: str = ACTION_NONE
    as_of_ms: int = 0
    data_fresh: bool = False
    input_hash: str = ""
    contract_version: str = CONTRACT_VERSION
    state_machine_version: str = STATE_MACHINE_VERSION
    threshold_version: str = THRESHOLD_VERSION
    transition_reason: str = ""
    guard_results: tuple[str, ...] = ()
    # Explicit absences so P1 cannot pretend P3 exists.
    extension_score: float | None = None
    build_score_up: float | None = None
    build_score_down: float | None = None
    order_intent_id: str = ""
    extras: dict[str, Any] = field(default_factory=dict)

    def six_tuple(self) -> tuple[str, str, str, str, str, str]:
        return (self.regime, self.side, self.strength, self.phase, self.arm, self.risk_tier)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["guard_results"] = list(self.guard_results)
        return d


def empty_state(*, as_of_ms: int = 0) -> SixFieldShadowState:
    return SixFieldShadowState(as_of_ms=int(as_of_ms or 0))
