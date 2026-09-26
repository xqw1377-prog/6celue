"""G-PERM-6: producer failure is HOLD. Legacy authority is never a runtime fallback."""
from __future__ import annotations

from engine.permission.family import classify_open_family
from engine.permission.producer import produce_open_permission
from engine.permission.types import (
    PRODUCER_REVISION,
    STATE_ALLOW,
    STATE_HOLD,
    MarketSnapshot,
    OpenCandidate,
    OpenEvidence,
    OpenPermission,
    PolicyContext,
)

REASON_PRODUCER_UNAVAILABLE = "PRODUCER_UNAVAILABLE"
REASON_INVALID_PRODUCER_PROOF = "INVALID_PRODUCER_PROOF"
REASON_PRODUCER_REVISION_MISMATCH = "PRODUCER_REVISION_MISMATCH"
REASON_SNAPSHOT_MISMATCH = "SNAPSHOT_MISMATCH"
REASON_CANDIDATE_MISMATCH = "CANDIDATE_MISMATCH"
LEGACY_FALLBACK_FORBIDDEN = True


def _unsigned_hold(
    *,
    family: str,
    side: str,
    reason: str,
    snapshot: MarketSnapshot,
    candidate: OpenCandidate,
    policy: PolicyContext,
) -> OpenPermission:
    return OpenPermission(
        state=STATE_HOLD,
        family=str(family),
        side=str(side or "NONE"),
        evidence=OpenEvidence(
            snapshot_id=str(snapshot.snapshot_id or ""),
            candidate_id=str(candidate.candidate_id or ""),
            config_revision=str(policy.config_revision or ""),
            producer_revision="",
        ),
        reasons=(str(reason),),
        permission_id="",
    )


def permission_or_hold(
    snapshot: MarketSnapshot,
    candidate: OpenCandidate,
    policy: PolicyContext,
) -> OpenPermission:
    """B2-B consumer. B2-A tests only: never catch and call legacy open gates."""
    family = classify_open_family(
        engine_source=candidate.engine_source,
        entry_mode=candidate.entry_mode,
    )
    try:
        perm = produce_open_permission(snapshot, candidate, policy)
    except Exception:
        return _unsigned_hold(
            family=family,
            side=candidate.side,
            reason=REASON_PRODUCER_UNAVAILABLE,
            snapshot=snapshot,
            candidate=candidate,
            policy=policy,
        )
    if str(perm.evidence.producer_revision or "") != PRODUCER_REVISION:
        return _unsigned_hold(
            family=perm.family,
            side=perm.side,
            reason=REASON_PRODUCER_REVISION_MISMATCH,
            snapshot=snapshot,
            candidate=candidate,
            policy=policy,
        )
    if str(perm.evidence.snapshot_id or "") != str(snapshot.snapshot_id or ""):
        return _unsigned_hold(
            family=perm.family,
            side=perm.side,
            reason=REASON_SNAPSHOT_MISMATCH,
            snapshot=snapshot,
            candidate=candidate,
            policy=policy,
        )
    if str(perm.evidence.candidate_id or "") != str(candidate.candidate_id or ""):
        return _unsigned_hold(
            family=perm.family,
            side=perm.side,
            reason=REASON_CANDIDATE_MISMATCH,
            snapshot=snapshot,
            candidate=candidate,
            policy=policy,
        )
    if perm.state == STATE_ALLOW and not perm.has_integrity_checksum():
        return _unsigned_hold(
            family=perm.family,
            side=perm.side,
            reason=REASON_INVALID_PRODUCER_PROOF,
            snapshot=snapshot,
            candidate=candidate,
            policy=policy,
        )
    return perm
