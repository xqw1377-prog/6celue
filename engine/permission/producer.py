"""Sole ALLOW mint. Pure function. B2-A shadow oracle — does not run live opens."""
from __future__ import annotations

from engine.permission.family import classify_open_family
from engine.permission.invariants import compute_permission_id, fold_constraint
from engine.permission.types import (
    FAMILY_ALIGNED_PULLBACK,
    FAMILY_FAST_PROBE,
    FAMILY_TREND_CONTINUATION,
    PRODUCER_REVISION,
    REASON_ALIGNED_BROKEN_WITH_DIRECTION,
    REASON_ALIGNED_IDENTITY,
    REASON_BLOCKED_SIDE,
    REASON_CAPACITY_CONSTRAINT,
    REASON_COUNTER_LEAN_MR,
    REASON_DISABLE_NEW_OPENS,
    REASON_EVENT_FREEZE,
    REASON_FAST_PROBE_ENTRY_DISABLED,
    REASON_GUARD_LOCK,
    REASON_GUARD_STALE,
    REASON_MR_EVIDENCE_ALLOW,
    REASON_MR_SIDE_UNSUPPORTED,
    REASON_PORTFOLIO_CONSTRAINT,
    REASON_QUALITY_CONSTRAINT,
    REASON_SIDE_NONE,
    REASON_TEV_NOT_VALIDATED,
    REASON_TREND_POLICY_FROZEN,
    SIDE_LONG,
    SIDE_NONE,
    SIDE_SHORT,
    STATE_ALLOW,
    STATE_DENY,
    STATE_HOLD,
    MarketSnapshot,
    OpenCandidate,
    OpenConstraints,
    OpenEvidence,
    OpenPermission,
    PolicyContext,
)

GUARD_STALE = "STALE"
GUARD_LOCK = "TRANSITION_LOCK"
GUARD_UP = "DIRECTIONAL_UP"
GUARD_DOWN = "DIRECTIONAL_DOWN"
_FREEZE_HOLD = frozenset({"REDUCE_ONLY"})
_FREEZE_DENY = frozenset({"PANIC_EXIT", "PANIC"})


def _norm_side(raw: str) -> str:
    v = str(raw or "").upper().strip()
    if v in {"BUY", "LONG"}:
        return SIDE_LONG
    if v in {"SELL", "SHORT"}:
        return SIDE_SHORT
    return SIDE_NONE


def _counter_to_lean(snapshot: MarketSnapshot) -> str:
    lean = str(snapshot.mr_lean or "").upper()
    st = str(snapshot.guard_state or "")
    if lean == "DOWN":
        return SIDE_LONG
    if lean == "UP":
        return SIDE_SHORT
    if st == GUARD_DOWN:
        return SIDE_LONG
    if st == GUARD_UP:
        return SIDE_SHORT
    return ""


def _aligned_broken_with_direction(snapshot: MarketSnapshot, *, side: str, enabled: bool) -> bool:
    if not enabled:
        return False
    if str(snapshot.mr_premise or "").upper() != "BROKEN":
        return False
    lean = str(snapshot.mr_lean or "").upper()
    st = str(snapshot.guard_state or "")
    if side == SIDE_LONG and lean == "UP" and st in {GUARD_UP, "OFF"}:
        return True
    if side == SIDE_SHORT and lean == "DOWN" and st in {GUARD_DOWN, "OFF"}:
        return True
    return False


def _finish(
    *,
    state: str,
    family: str,
    side: str,
    snapshot: MarketSnapshot,
    candidate: OpenCandidate,
    policy: PolicyContext,
    reasons: list[str],
) -> OpenPermission:
    constraints = OpenConstraints(
        max_notional=float(snapshot.max_notional or 0.0),
        max_leverage=float(snapshot.max_leverage or 0.0),
        size_multiplier=float(snapshot.size_multiplier or 1.0),
        position_slots=int(snapshot.position_slots or 0),
    )
    evidence = OpenEvidence(
        snapshot_id=str(snapshot.snapshot_id or ""),
        candidate_id=str(candidate.candidate_id or ""),
        config_revision=str(policy.config_revision or ""),
        producer_revision=PRODUCER_REVISION,
    )
    perm = OpenPermission(
        state=str(state),
        family=str(family),
        side=str(side),
        constraints=constraints,
        evidence=evidence,
        reasons=tuple(reasons),
        permission_id="",
    )
    return OpenPermission(
        state=perm.state,
        family=perm.family,
        side=perm.side,
        constraints=perm.constraints,
        evidence=perm.evidence,
        reasons=perm.reasons,
        permission_id=compute_permission_id(perm),
    )


def _apply_optional_constraints(state: str, snapshot: MarketSnapshot, reasons: list[str]) -> str:
    st, why = fold_constraint(
        state, constraint_ok=bool(snapshot.quality_ok), deny_reason=REASON_QUALITY_CONSTRAINT
    )
    if why and why not in reasons:
        reasons.append(why)
    st, why = fold_constraint(
        st, constraint_ok=bool(snapshot.capacity_ok), deny_reason=REASON_CAPACITY_CONSTRAINT
    )
    if why and why not in reasons:
        reasons.append(why)
    st, why = fold_constraint(
        st, constraint_ok=bool(snapshot.portfolio_ok), deny_reason=REASON_PORTFOLIO_CONSTRAINT
    )
    if why and why not in reasons:
        reasons.append(why)
    return st


def produce_open_permission(
    snapshot: MarketSnapshot,
    candidate: OpenCandidate,
    policy: PolicyContext,
) -> OpenPermission:
    """Deterministic OPEN authority. No I/O, no globals, no exchange.

    Candidate / signal / constraint / execution cannot mint ALLOW.
    TREND_CONTINUATION and FAST_PROBE have no ALLOW branch.
    """
    family = classify_open_family(
        engine_source=candidate.engine_source,
        entry_mode=candidate.entry_mode,
    )
    side = _norm_side(candidate.side)
    reasons: list[str] = []

    if bool(snapshot.disable_new_opens):
        reasons.extend((REASON_EVENT_FREEZE, REASON_DISABLE_NEW_OPENS))
        return _finish(
            state=STATE_DENY, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )
    em = str(snapshot.event_mode or "NORMAL").upper().strip()
    if em in _FREEZE_HOLD:
        reasons.extend((REASON_EVENT_FREEZE, em))
        return _finish(
            state=STATE_HOLD, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )
    if em in _FREEZE_DENY:
        reasons.extend((REASON_EVENT_FREEZE, em))
        return _finish(
            state=STATE_DENY, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )

    if family == FAMILY_TREND_CONTINUATION:
        if candidate.trend_candidate or snapshot.grants_trend_candidate:
            reasons.append("TREND_CANDIDATE")
        if str(candidate.trend_strength or "").upper() == "STRONG":
            reasons.append("TREND_SIGNAL_STRONG")
        reasons.extend((REASON_TREND_POLICY_FROZEN, REASON_TEV_NOT_VALIDATED))
        return _finish(
            state=STATE_HOLD, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )

    if family == FAMILY_FAST_PROBE:
        reasons.extend((REASON_FAST_PROBE_ENTRY_DISABLED, REASON_TREND_POLICY_FROZEN))
        return _finish(
            state=STATE_HOLD, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )

    st = str(snapshot.guard_state or "")
    if st == GUARD_STALE:
        reasons.append(REASON_GUARD_STALE)
        return _finish(
            state=STATE_DENY, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )
    if st == GUARD_LOCK:
        reasons.append(REASON_GUARD_LOCK)
        return _finish(
            state=STATE_DENY, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )
    if side == SIDE_NONE:
        reasons.append(REASON_SIDE_NONE)
        return _finish(
            state=STATE_DENY, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )

    if family == FAMILY_ALIGNED_PULLBACK:
        reasons.append(REASON_ALIGNED_IDENTITY)

    # Direction evidence: counter-lean is an MR-side fact, not a TREND grant.
    counter = _counter_to_lean(snapshot)
    if counter and side == counter:
        reasons.append(REASON_COUNTER_LEAN_MR)
        state = _apply_optional_constraints(STATE_ALLOW, snapshot, reasons)
        return _finish(
            state=state, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )

    if family == FAMILY_ALIGNED_PULLBACK and _aligned_broken_with_direction(
        snapshot, side=side, enabled=bool(policy.aligned_mr_enabled)
    ):
        reasons.append(REASON_ALIGNED_BROKEN_WITH_DIRECTION)
        state = _apply_optional_constraints(STATE_ALLOW, snapshot, reasons)
        return _finish(
            state=state, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )

    blocked = str(snapshot.blocked_side or "").upper()
    if blocked in {side, "BOTH"}:
        reasons.append(REASON_BLOCKED_SIDE)
        return _finish(
            state=STATE_DENY, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )

    supported = bool(snapshot.mr_long_supported) if side == SIDE_LONG else bool(snapshot.mr_short_supported)
    if not supported:
        reasons.append(REASON_MR_SIDE_UNSUPPORTED)
        return _finish(
            state=STATE_DENY, family=family, side=side,
            snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
        )

    reasons.append(REASON_MR_EVIDENCE_ALLOW)
    state = _apply_optional_constraints(STATE_ALLOW, snapshot, reasons)
    return _finish(
        state=state, family=family, side=side,
        snapshot=snapshot, candidate=candidate, policy=policy, reasons=reasons,
    )
