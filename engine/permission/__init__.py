"""P0-B2 OpenPermission. B2-A = shadow oracle. B2-B = sole authority (not yet)."""
from __future__ import annotations

from engine.permission.family import classify_open_family
from engine.permission.invariants import (
    apply_downstream_transition,
    source_can_mint_allow,
    transition_is_legal,
)
from engine.permission.producer import produce_open_permission
from engine.permission.types import (
    FAMILY_ALIGNED_PULLBACK,
    FAMILY_FAST_PROBE,
    FAMILY_MR_EDGE,
    FAMILY_TREND_CONTINUATION,
    MINT_SOURCE_PRODUCER,
    PRODUCER_REVISION,
    STATE_ALLOW,
    STATE_DENY,
    STATE_HOLD,
    MarketSnapshot,
    OpenCandidate,
    OpenPermission,
    PolicyContext,
)

AUTHORITY_CUTOVER = False
GRANTS_ENTRY_PERMISSION = False

__all__ = [
    "AUTHORITY_CUTOVER",
    "GRANTS_ENTRY_PERMISSION",
    "FAMILY_ALIGNED_PULLBACK",
    "FAMILY_FAST_PROBE",
    "FAMILY_MR_EDGE",
    "FAMILY_TREND_CONTINUATION",
    "MINT_SOURCE_PRODUCER",
    "PRODUCER_REVISION",
    "STATE_ALLOW",
    "STATE_DENY",
    "STATE_HOLD",
    "MarketSnapshot",
    "OpenCandidate",
    "OpenPermission",
    "PolicyContext",
    "apply_downstream_transition",
    "classify_open_family",
    "produce_open_permission",
    "source_can_mint_allow",
    "transition_is_legal",
]
