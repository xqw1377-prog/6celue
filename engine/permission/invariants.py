"""Architecture-level machine constraints. B2-A: tests + helpers, no live cutover."""
from __future__ import annotations

import hashlib

from engine.permission.types import (
    MINT_SOURCE_PRODUCER,
    PRODUCER_REVISION,
    STATE_ALLOW,
    STATE_DENY,
    STATE_HOLD,
    STATES,
    OpenPermission,
)

LEGAL_DOWNSTREAM = frozenset({
    (STATE_ALLOW, STATE_ALLOW),
    (STATE_ALLOW, STATE_HOLD),
    (STATE_ALLOW, STATE_DENY),
    (STATE_HOLD, STATE_HOLD),
    (STATE_HOLD, STATE_DENY),
    (STATE_DENY, STATE_DENY),
})

# Anything that is not the producer cannot mint ALLOW.
NON_MINT_SOURCES = frozenset({
    "CANDIDATE",
    "SIGNAL",
    "CONSTRAINT",
    "EXECUTION",
    "MR_EVIDENCE",
    "DIRECTION_EVIDENCE",
    "PORTFOLIO_CONSTRAINT",
    "QUALITY_CONSTRAINT",
    "CAPACITY_CONSTRAINT",
    "RUNTIME_CONSTRAINT",
    "TREND_POLICY_CONSTRAINT",
    "grants_trend_entry",
    "check_open",
    "mr_permissions",
    "evaluate_new_open",
    "portfolio_regime",
    "evaluate_open_quality",
    "acquire_open_permit",
    "last_mile",
    "_build_fast_probe_event",
})


def source_can_mint_allow(source: str) -> bool:
    return str(source or "") == MINT_SOURCE_PRODUCER


def transition_is_legal(from_state: str, to_state: str) -> bool:
    a = str(from_state or "").upper()
    b = str(to_state or "").upper()
    if a not in STATES or b not in STATES:
        return False
    return (a, b) in LEGAL_DOWNSTREAM


def apply_downstream_transition(from_state: str, to_state: str) -> str:
    """Execution may only hold or deny. Upgrade raises."""
    a = str(from_state or "").upper()
    b = str(to_state or "").upper()
    if not transition_is_legal(a, b):
        raise ValueError(f"ILLEGAL_PERMISSION_UPGRADE:{a}->{b}")
    return b


def fold_constraint(base_state: str, *, constraint_ok: bool, deny_reason: str) -> tuple[str, str]:
    """Risk/quality/capacity can shrink ALLOW, never create ALLOW."""
    st = str(base_state or "").upper()
    if constraint_ok:
        return st, ""
    if st == STATE_ALLOW:
        return STATE_DENY, str(deny_reason or "CONSTRAINT")
    return st, str(deny_reason or "CONSTRAINT")


def compute_permission_id(perm: OpenPermission) -> str:
    ev = perm.evidence
    blob = "|".join(
        [
            PRODUCER_REVISION,
            str(ev.snapshot_id or ""),
            str(ev.candidate_id or ""),
            str(ev.config_revision or ""),
            str(perm.state or ""),
            str(perm.family or ""),
            str(perm.side or ""),
            perm.constraints.fingerprint(),
            ",".join(str(r) for r in perm.reasons),
        ]
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]
