"""THREE EARLY TREND ENGINE V1.1 — P1 SIX FIELD SHADOW STATE.

Unidirectional observer only:

    live facts → this package

Never:

    this package → trading decisions

P1 does not implement Build Score, Extension, or CHASE_BLOCK.
P1R only reconstructs the 20:54 FAST_PROBE incident chain.
"""

from engine.three_early_shadow.engine import (
    ShadowEvaluation,
    apply_snapshot,
    fingerprint_inputs,
)
from engine.three_early_shadow.incident import (
    INCIDENT_REPRODUCED,
    IncidentReproduction,
    reproduce_incident,
)
from engine.three_early_shadow.schema import (
    ARM_STATES,
    CONTRACT_VERSION,
    ENTRY_ACTIONS,
    PHASES,
    REGIMES,
    RISK_TIERS,
    SIDES,
    SIX_FIELDS,
    STATE_MACHINE_VERSION,
    STRENGTHS,
    THRESHOLD_VERSION,
    SixFieldShadowState,
)

__all__ = [
    "ARM_STATES",
    "CONTRACT_VERSION",
    "ENTRY_ACTIONS",
    "INCIDENT_REPRODUCED",
    "IncidentReproduction",
    "PHASES",
    "REGIMES",
    "RISK_TIERS",
    "SIDES",
    "SIX_FIELDS",
    "STATE_MACHINE_VERSION",
    "STRENGTHS",
    "THRESHOLD_VERSION",
    "ShadowEvaluation",
    "SixFieldShadowState",
    "apply_snapshot",
    "fingerprint_inputs",
    "reproduce_incident",
]
