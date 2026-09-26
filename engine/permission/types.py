"""OpenPermission contract. B2-A: types only; live still uses legacy gates."""
from __future__ import annotations

from dataclasses import dataclass, field

STATE_ALLOW = "ALLOW"
STATE_DENY = "DENY"
STATE_HOLD = "HOLD"
STATES = frozenset({STATE_ALLOW, STATE_DENY, STATE_HOLD})

FAMILY_MR_EDGE = "MR_EDGE"
FAMILY_ALIGNED_PULLBACK = "ALIGNED_PULLBACK"
FAMILY_TREND_CONTINUATION = "TREND_CONTINUATION"
FAMILY_FAST_PROBE = "FAST_PROBE"
FAMILIES = frozenset({
    FAMILY_MR_EDGE,
    FAMILY_ALIGNED_PULLBACK,
    FAMILY_TREND_CONTINUATION,
    FAMILY_FAST_PROBE,
})

SIDE_LONG = "LONG"
SIDE_SHORT = "SHORT"
SIDE_NONE = "NONE"

PRODUCER_REVISION = "open_permission/p0b2a-r1"
MINT_SOURCE_PRODUCER = "OpenPermissionProducer"

REASON_TREND_POLICY_FROZEN = "TREND_POLICY_FROZEN"
REASON_TEV_NOT_VALIDATED = "TEV_NOT_VALIDATED"
REASON_FAST_PROBE_ENTRY_DISABLED = "FAST_PROBE_ENTRY_DISABLED"
REASON_EVENT_FREEZE = "EVENT_FREEZE"
REASON_DISABLE_NEW_OPENS = "DISABLE_NEW_OPENS"
REASON_GUARD_STALE = "GUARD_STALE"
REASON_GUARD_LOCK = "GUARD_LOCK"
REASON_SIDE_NONE = "SIDE_NONE"
REASON_MR_SIDE_UNSUPPORTED = "MR_SIDE_UNSUPPORTED"
REASON_BLOCKED_SIDE = "BLOCKED_SIDE"
REASON_COUNTER_LEAN_MR = "COUNTER_LEAN_MR"
REASON_ALIGNED_IDENTITY = "ALIGNED_PULLBACK_IDENTITY"
REASON_ALIGNED_BROKEN_WITH_DIRECTION = "ALIGNED_BROKEN_WITH_DIRECTION"
REASON_QUALITY_CONSTRAINT = "QUALITY_CONSTRAINT"
REASON_CAPACITY_CONSTRAINT = "CAPACITY_CONSTRAINT"
REASON_PORTFOLIO_CONSTRAINT = "PORTFOLIO_CONSTRAINT"
REASON_MR_EVIDENCE_ALLOW = "MR_EVIDENCE_SIDE_SUPPORTED"


@dataclass(frozen=True)
class OpenConstraints:
    max_notional: float = 0.0
    max_leverage: float = 0.0
    size_multiplier: float = 1.0
    position_slots: int = 0

    def fingerprint(self) -> str:
        return (
            f"{self.max_notional:.8g}|{self.max_leverage:.8g}|"
            f"{self.size_multiplier:.8g}|{int(self.position_slots)}"
        )


@dataclass(frozen=True)
class OpenEvidence:
    snapshot_id: str
    candidate_id: str
    config_revision: str
    # Empty default on purpose: the public revision constant is not provenance.
    producer_revision: str = ""


@dataclass(frozen=True)
class OpenPermission:
    state: str
    family: str
    side: str
    constraints: OpenConstraints = field(default_factory=OpenConstraints)
    evidence: OpenEvidence = field(
        default_factory=lambda: OpenEvidence(
            snapshot_id="",
            candidate_id="",
            config_revision="",
            producer_revision="",
        )
    )
    reasons: tuple[str, ...] = ()
    permission_id: str = ""

    def has_integrity_checksum(self) -> bool:
        """Deterministic SHA of this object's fields. Not provenance.

        Anyone who knows the public algorithm can mint a matching id.
        Execution must re-call produce_open_permission from canonical facts.
        """
        from engine.permission.invariants import compute_permission_id

        if str(self.evidence.producer_revision or "") != PRODUCER_REVISION:
            return False
        if not str(self.evidence.snapshot_id or "").strip():
            return False
        if not str(self.evidence.candidate_id or "").strip():
            return False
        if not str(self.evidence.config_revision or "").strip():
            return False
        if str(self.permission_id or "") != compute_permission_id(self):
            return False
        return True

    def has_producer_proof(self) -> bool:
        """Legacy name for has_integrity_checksum. Not a provenance proof."""
        return self.has_integrity_checksum()

    def is_executable_allow(
        self,
        snapshot: MarketSnapshot | None = None,
        candidate: OpenCandidate | None = None,
        policy: PolicyContext | None = None,
    ) -> bool:
        """ALLOW is executable only if it matches a fresh producer call on these facts."""
        if snapshot is None or candidate is None or policy is None:
            return False
        if str(self.state or "") != STATE_ALLOW:
            return False
        if not self.has_integrity_checksum():
            return False
        from engine.permission.producer import produce_open_permission

        fresh = produce_open_permission(snapshot, candidate, policy)
        return (
            str(fresh.state or "") == STATE_ALLOW
            and str(fresh.permission_id or "") == str(self.permission_id or "")
            and str(fresh.evidence.snapshot_id or "") == str(snapshot.snapshot_id or "")
            and str(fresh.evidence.candidate_id or "") == str(candidate.candidate_id or "")
        )

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "family": self.family,
            "side": self.side,
            "constraints": {
                "max_notional": self.constraints.max_notional,
                "max_leverage": self.constraints.max_leverage,
                "size_multiplier": self.constraints.size_multiplier,
                "position_slots": self.constraints.position_slots,
            },
            "evidence": {
                "snapshot_id": self.evidence.snapshot_id,
                "candidate_id": self.evidence.candidate_id,
                "config_revision": self.evidence.config_revision,
                "producer_revision": self.evidence.producer_revision,
            },
            "reasons": list(self.reasons),
            "permission_id": self.permission_id,
            "has_integrity_checksum": self.has_integrity_checksum(),
            "has_producer_proof": self.has_integrity_checksum(),
        }


@dataclass(frozen=True)
class OpenCandidate:
    candidate_id: str
    symbol: str
    side: str
    engine_source: str = ""
    entry_mode: str = ""
    trend_candidate: bool = False
    trend_strength: str = ""


@dataclass(frozen=True)
class MarketSnapshot:
    snapshot_id: str
    guard_state: str = "STALE"
    mr_premise: str = "UNKNOWN"
    mr_lean: str = "NONE"
    blocked_side: str = "BOTH"
    mr_long_supported: bool = False
    mr_short_supported: bool = False
    grants_trend_candidate: bool = False
    event_mode: str = "NORMAL"
    disable_new_opens: bool = False
    quality_ok: bool = True
    quality_reason: str = ""
    capacity_ok: bool = True
    capacity_reason: str = ""
    portfolio_ok: bool = True
    portfolio_reason: str = ""
    max_notional: float = 0.0
    max_leverage: float = 0.0
    size_multiplier: float = 1.0
    position_slots: int = 0


@dataclass(frozen=True)
class PolicyContext:
    config_revision: str
    aligned_mr_enabled: bool = False
    # B2: TREND/FAST_PROBE have no ALLOW branch regardless of live flags.
    trend_policy_frozen: bool = True
    fast_probe_entry_disabled: bool = True
