"""J1 MARKET JUDGMENT ROUTER: 15s read-only snapshot, no live routing."""
from __future__ import annotations

from engine.orthogonal.constants import ENGINE_MR, ENGINE_NONE, ENGINE_TREND
from engine.orthogonal.directional_guard import GUARD_DOWN, GUARD_LOCK, GUARD_OFF
from engine.orthogonal.judgment_router import (
    AUDIT_MS,
    E2_DIRECTIONAL_EXIT,
    E4_TRANSITION_LOCK,
    L1,
    L2,
    L3,
    L5,
    PHASE_EXTENDED,
    PHASE_FRESH,
    RouterFacts,
    JudgmentRouter,
    _route,
    audit_bucket_ms,
    tick,
)


def _facts(**kw) -> RouterFacts:
    base = dict(
        as_of_ms=1_500_000,
        fresh=True,
        n_valid=24,
        direction="DOWN",
        direction_ratio=0.83,
        median_return=-0.012,
        guard_state=GUARD_DOWN,
        btc_role="NEUTRAL_NO_VETO",
    )
    base.update(kw)
    return RouterFacts(**base)


def test_same_as_of_does_not_flip_or_count_as_persist():
    JudgmentRouter.reset()
    f = _facts(as_of_ms=1_500_000)
    first = tick(f)
    since = first.state_since_ms
    persist = first.persist_market_ms
    hashed = first.result_hash
    last = first
    for _ in range(40):
        last = tick(f)
    assert last.as_of_ms == first.as_of_ms == audit_bucket_ms(1_500_000)
    assert last.committed_state == first.committed_state
    assert last.state_since_ms == since
    assert last.persist_market_ms == persist
    assert last.result_hash == hashed
    assert last.suggested_entry_engine == ENGINE_MR
    assert last.grants_entry_permission is False
    assert last.order_intent_id == ""
    assert last.live_route is False
    assert last.authority == "NO_AUTHORITY"


def test_persist_uses_market_time_not_calls():
    JudgmentRouter.reset()
    t0 = 1_500_000
    s1 = tick(_facts(as_of_ms=t0))
    s2 = tick(_facts(as_of_ms=t0 + AUDIT_MS))
    s3 = tick(_facts(as_of_ms=t0 + 4 * AUDIT_MS))
    assert s1.committed_state == s3.committed_state
    assert s3.persist_market_ms == s3.as_of_ms - s1.state_since_ms
    assert s3.persist_market_ms == 4 * AUDIT_MS
    assert s2.as_of_ms == t0 + AUDIT_MS


def test_l3_down_is_suggested_mr_short_only():
    JudgmentRouter.reset()
    snap = tick(_facts(guard_state=GUARD_DOWN, direction="DOWN"))
    assert snap.committed_level == L3
    assert snap.committed_side == "DOWN"
    assert snap.observed_side == "DOWN"
    assert snap.observed_level == L3
    assert snap.display_name == "一般"
    assert snap.committed_state == "L3_DIRECTIONAL_DOWN"
    assert snap.suggested_entry_engine == ENGINE_MR
    assert snap.suggested_allowed_side == "SHORT"
    assert snap.suggested_blocked_side == "LONG"
    assert snap.grants_entry_permission is False
    assert snap.live_exit_overlay is False
    assert snap.grants_trend_from_strong is False


def test_l1_chop_suggests_mr_both():
    JudgmentRouter.reset()
    f = _facts(
        guard_state=GUARD_OFF,
        direction="NONE",
        direction_ratio=0.50,
        median_return=0.0002,
        htf_pressure_side="NONE",
    )
    snap = tick(f)
    assert snap.committed_level == L1
    assert snap.suggested_entry_engine == ENGINE_MR
    assert snap.suggested_allowed_side == "BOTH"
    assert snap.suggested_blocked_side == "NONE"


def test_l2_observed_before_committed():
    JudgmentRouter.reset()
    t0 = 3_000_000
    weak = _facts(
        as_of_ms=t0,
        guard_state=GUARD_OFF,
        direction="DOWN",
        direction_ratio=0.60,
        median_return=-0.006,
        htf_pressure_side="DOWN",
        htf_pressure_windows=2,
    )
    s0 = tick(weak)
    assert s0.observed_level == L2
    assert s0.committed_level == L1
    assert s0.transition_reason == "EVIDENCE_DURATION_PENDING"
    s1 = tick(_facts(**{**weak.__dict__, "as_of_ms": t0 + AUDIT_MS}))
    assert s1.observed_level == L2
    assert s1.committed_level == L1
    s2 = tick(_facts(**{**weak.__dict__, "as_of_ms": t0 + 2 * AUDIT_MS}))
    assert s2.committed_level == L2
    assert s2.committed_state == "L2_BIASED_DOWN"
    assert s2.suggested_entry_engine == ENGINE_MR
    assert s2.suggested_allowed_side == "BOTH"


def test_transition_and_stale_suggest_none():
    JudgmentRouter.reset()
    snap = tick(_facts(guard_state=GUARD_LOCK, direction="DOWN"))
    assert snap.committed_state == "TRANSITION"
    assert snap.suggested_entry_engine == ENGINE_NONE
    assert snap.suggested_allowed_side == "NONE"
    assert snap.suggested_blocked_side == "BOTH"
    assert snap.suggested_exit_overlay == E4_TRANSITION_LOCK
    JudgmentRouter.reset()
    stale = tick(_facts(fresh=False, n_valid=8, guard_state="STALE"))
    assert stale.data_freshness == "STALE"
    assert stale.suggested_entry_engine == ENGINE_NONE
    assert stale.suggested_allowed_side == "NONE"
    assert stale.grants_entry_permission is False


def test_coin_strong_does_not_mint_l4_or_trend():
    JudgmentRouter.reset()
    snap = tick(_facts(guard_state=GUARD_DOWN, coin_strong=True, breadth_accelerating=True))
    assert snap.committed_level == L3
    assert snap.suggested_entry_engine != ENGINE_TREND
    assert snap.grants_trend_from_strong is False
    assert "STRONG_NOT_L4" in snap.transition_reason or snap.committed_level == L3


def test_l5_extended_mapping_is_none_chase_block():
    engine, allowed, blocked, overlay, risk, n = _route("DOWN", L5, PHASE_EXTENDED, "NONE", "FRESH")
    assert engine == ENGINE_NONE
    assert allowed == "NONE"
    assert blocked == "BOTH"
    assert risk == "ZERO"
    engine_ok, *_ = _route("DOWN", L5, PHASE_FRESH, "NONE", "FRESH")
    assert engine_ok == ENGINE_TREND


def test_e2_exists_but_j1_does_not_enable_exit():
    engine, _a, _b, overlay, _r, _n = _route("DOWN", "L4", PHASE_FRESH, "NONE", "FRESH")
    assert overlay == E2_DIRECTIONAL_EXIT
    JudgmentRouter.reset()
    snap = tick(_facts(guard_state=GUARD_DOWN))
    assert snap.live_exit_overlay is False
    assert snap.live_route is False
    assert snap.grants_entry_permission is False


def test_as_of_floor_is_15s():
    assert audit_bucket_ms(1_500_000) == 1_500_000
    assert audit_bucket_ms(1_500_001) == audit_bucket_ms(1_514_999) == 1_500_000
    assert audit_bucket_ms(1_515_000) == 1_515_000
    assert AUDIT_MS == 15_000


def test_live_snapshot_has_jq1_domains_but_no_forward_labels():
    JudgmentRouter.reset()
    snap = tick(_facts(guard_state=GUARD_DOWN, direction="DOWN"))
    jq = snap.extra.get("judgment_quality") or {}
    assert "pressure" in jq
    assert "flow" in jq
    assert "structure" in jq
    assert "phase" in jq
    assert "score" not in jq
    assert jq.get("grants_entry_permission") is False
    assert jq.get("forward_labels") == "NOT_IN_LIVE_SNAPSHOT"
    assert snap.extra.get("forward_labels") == "NOT_IN_LIVE_SNAPSHOT"
    blob = str(snap.to_dict())
    assert "FORWARD_DOWN" not in blob
    assert "FORWARD_UP" not in blob
