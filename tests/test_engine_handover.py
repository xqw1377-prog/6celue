"""ENGINE_HANDOVER_V1 — seize authority, do not invent a new detector."""

from __future__ import annotations

from engine.engine_handover import (
    REL_ADVERSE,
    ST_CHOP_CONFIRMED,
    ST_MR_COUNTERSIDE_BLOCKED,
    ST_MR_ELIGIBLE,
    ST_TREND_ACTIVE,
    ST_TREND_DECAY,
    ST_TREND_HANDOVER,
    EngineHandoverManager,
    HandoverSnapshot,
    collect_facts,
    empty_snapshot,
    evaluate_open_overlay,
    mark_adverse_reversal,
    mr_entry_allowed,
    step_handover,
    trend_entry_eligible,
)
from engine.orthogonal.constants import ENGINE_MR, ENGINE_NONE, ENGINE_TREND, ENTRY_MR_EDGE, SIDE_NONE
from engine.orthogonal.live_gate import evaluate_new_open
from engine.orthogonal.permission import OrthogonalPermission


def _mr_perm():
    return OrthogonalPermission(
        allowed_engine=ENGINE_MR,
        allowed_direction=SIDE_NONE,
        entry_mode=ENTRY_MR_EDGE,
        max_position_multiplier=1.0,
        allow_add=True,
        position_directive="HOLD",
        reason_codes=("mr_candidate",),
        state_snapshot_version="t",
        current_entry_gate="PASS",
    )


def test_p0_unknown_blocks_all_engines():
    snap = HandoverSnapshot(facts_fresh=False, fresh_reasons=("REGIME_UNKNOWN",), regime="UNKNOWN")
    ok_m, why_m = evaluate_open_overlay(engine="MR", side="LONG", snap=snap)
    ok_t, why_t = evaluate_open_overlay(engine="TREND", side="SHORT", snap=snap)
    assert ok_m is False and "FactsStale" in why_m
    assert ok_t is False and "FactsStale" in why_t


def test_p1_confirmed_down_revokes_mr_not_auto_short():
    EngineHandoverManager.reset()
    mgr = EngineHandoverManager.get()
    mgr._snap = HandoverSnapshot(
        facts_fresh=True,
        state=ST_TREND_HANDOVER,
        rev_state="CONFIRMED_DOWN",
        rev_dir="DOWN",
        spine_state="CHOP",
        regime="TREND_DOWN",
    )
    assert mr_entry_allowed("LONG", mgr.snapshot()) is False
    assert mr_entry_allowed("SHORT", mgr.snapshot()) is False
    ok, why = evaluate_new_open(_mr_perm(), engine=ENGINE_MR, side="LONG")
    assert ok is False
    assert "MrRevoked" in why
    EngineHandoverManager.reset()


def test_p2_confirmed_grants_trend_candidate_same_side_only():
    snap = HandoverSnapshot(
        facts_fresh=True,
        state=ST_TREND_ACTIVE,
        rev_state="CONFIRMED_DOWN",
        rev_dir="DOWN",
        regime="TREND_DOWN",
    )
    assert trend_entry_eligible("SHORT", snap) is True
    assert trend_entry_eligible("LONG", snap) is False
    ok, _ = evaluate_open_overlay(engine="TREND", side="SHORT", snap=snap)
    assert ok is True
    ok_l, why = evaluate_open_overlay(engine="TREND", side="LONG", snap=snap)
    assert ok_l is False
    assert "TrendBlocked" in why


def test_p2_confirming_does_not_grant_trend():
    snap = HandoverSnapshot(
        facts_fresh=True,
        state=ST_MR_ELIGIBLE,
        rev_state="CONFIRMING_DOWN",
        rev_dir="DOWN",
        spine_state="CHOP",
        regime="RANGE",
    )
    assert trend_entry_eligible("SHORT", snap) is False
    assert mr_entry_allowed("LONG", snap) is True


def test_p2_none_does_not_veto_major_trend():
    snap = HandoverSnapshot(facts_fresh=True, state=ST_MR_ELIGIBLE, rev_state="NONE", regime="RANGE")
    assert trend_entry_eligible("LONG", snap) is True
    assert mr_entry_allowed("LONG", snap) is True


def test_mr_range_spine_only_blocks_counter_side():
    snap = HandoverSnapshot(
        facts_fresh=True, state=ST_MR_ELIGIBLE, rev_state="NONE",
        spine_state="CLEAR_DOWN", regime="RANGE",
    )
    assert mr_entry_allowed("LONG", snap) is False
    assert mr_entry_allowed("SHORT", snap) is True
    snap.spine_state = "STRONG_UP"
    assert mr_entry_allowed("LONG", snap) is True
    assert mr_entry_allowed("SHORT", snap) is False
    snap.spine_state = "CHOP"
    snap.regime = "TREND_DOWN"
    assert mr_entry_allowed("LONG", snap) is False
    assert mr_entry_allowed("SHORT", snap) is False


def test_hysteresis_enter_fast_return_slow():
    st = step_handover(ST_MR_ELIGIBLE, rev_phase="CONFIRMED", rev_dir="DOWN", spine_state="CHOP", regime="TREND_DOWN", age_s=0)
    assert st == ST_TREND_HANDOVER
    st = step_handover(ST_TREND_HANDOVER, rev_phase="CONFIRMED", rev_dir="DOWN", spine_state="CHOP", regime="TREND_DOWN", age_s=10)
    assert st == ST_TREND_ACTIVE
    st = step_handover(ST_TREND_ACTIVE, rev_phase="NONE", rev_dir="CHOP", spine_state="CHOP", regime="RANGE", age_s=10)
    assert st == ST_TREND_DECAY
    st = step_handover(ST_TREND_DECAY, rev_phase="NONE", rev_dir="CHOP", spine_state="CHOP", regime="RANGE", age_s=100)
    assert st == ST_TREND_DECAY
    st = step_handover(ST_TREND_DECAY, rev_phase="NONE", rev_dir="CHOP", spine_state="CHOP", regime="RANGE", age_s=800)
    assert st == ST_CHOP_CONFIRMED
    st = step_handover(ST_CHOP_CONFIRMED, rev_phase="NONE", rev_dir="CHOP", spine_state="CHOP", regime="RANGE", age_s=400)
    assert st == ST_MR_ELIGIBLE


def test_confirmed_reversal_in_range_does_not_seize_trend():
    st = step_handover(ST_MR_ELIGIBLE, rev_phase="CONFIRMED", rev_dir="DOWN", spine_state="CHOP", regime="RANGE", age_s=0)
    assert st == ST_MR_ELIGIBLE
    snap = HandoverSnapshot(
        facts_fresh=True, state=ST_MR_ELIGIBLE, rev_state="CONFIRMED_DOWN",
        rev_dir="DOWN", spine_state="CHOP", regime="RANGE",
    )
    assert mr_entry_allowed("LONG", snap) is True
    assert trend_entry_eligible("SHORT", snap) is False


def test_p3_does_not_rewrite_origin():
    class _P:
        origin_engine = "MR"
        engine_source = "MR"
        market_relation = ""
        exit_governor = ""

    p = _P()
    assert mark_adverse_reversal(p) is True
    assert p.origin_engine == "MR"
    assert p.market_relation == REL_ADVERSE
    assert p.exit_governor == "BTC_REVERSAL"

    class _T:
        origin_engine = "TREND"
        market_relation = ""
        exit_governor = ""

    t = _T()
    assert mark_adverse_reversal(t) is False
    assert t.origin_engine == "TREND"
    assert t.market_relation == ""


def test_handover_seizes_trend_when_perm_is_none():
    EngineHandoverManager.reset()
    mgr = EngineHandoverManager.get()
    mgr._snap = HandoverSnapshot(
        facts_fresh=True,
        state=ST_TREND_ACTIVE,
        rev_state="CONFIRMED_DOWN",
        rev_dir="DOWN",
        regime="TREND_DOWN",
    )
    perm = OrthogonalPermission(
        allowed_engine=ENGINE_NONE,
        allowed_direction=SIDE_NONE,
        entry_mode="BLOCKED",
        max_position_multiplier=0.0,
        allow_add=False,
        position_directive="HOLD",
        reason_codes=("no_permission",),
        state_snapshot_version="t",
        current_entry_gate="PASS",
    )
    ok, why = evaluate_new_open(perm, engine=ENGINE_TREND, side="SHORT")
    assert ok is True, why
    ok_l, _ = evaluate_new_open(perm, engine=ENGINE_TREND, side="LONG")
    assert ok_l is False
    EngineHandoverManager.reset()


def test_collect_facts_default_stays_test_safe(monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    monkeypatch.delenv("V5_LIVE_CONFIG_PIN", raising=False)
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: None)
    monkeypatch.setattr(rt, "last_decision_v2", lambda: None)
    facts = collect_facts()
    assert facts["facts_fresh"] is True
    assert facts["regime"] == "RANGE"
    snap = empty_snapshot()
    assert snap.facts_fresh is True
    assert snap.regime == "RANGE"


def test_live_startup_fail_closed_before_facts(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING", "1")
    EngineHandoverManager.reset()
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: None)
    monkeypatch.setattr(rt, "last_decision_v2", lambda: None)
    facts = collect_facts()
    assert facts["facts_fresh"] is False
    assert "STARTUP_NO_PORTFOLIO" in facts["fresh_reasons"]
    assert "STARTUP_NO_DECISION" in facts["fresh_reasons"]
    snap = empty_snapshot()
    assert snap.facts_fresh is False
    ok, why = evaluate_open_overlay(engine="MR", side="LONG", snap=snap)
    assert ok is False
    assert "FactsStale" in why
    ok_t, _ = evaluate_open_overlay(engine="TREND", side="SHORT", snap=snap)
    assert ok_t is False
    live = EngineHandoverManager.get().evaluate()
    assert live.facts_fresh is False
    ok_m, _ = evaluate_open_overlay(engine="MR", side="LONG")
    assert ok_m is False
    EngineHandoverManager.reset()


def test_live_stale_decision_v2_uses_fresh_portfolio_clock(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING", "1")
    now = 1_780_000_000.0

    class _Pf:
        portfolio_regime = "TREND_DOWN"
        reason_codes = ()
        effective_at = now - 3_600.0

    class _Dv:
        as_of_ms = int((now - 52_000) * 1000)

    class _St:
        quality = "READY"
        last_btc_ts = int(now * 1000)

    class _Obs:
        state = _St()

    import engine.orthogonal.btc_quality as bq
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(bq, "get_btc_quality", lambda: _Obs())
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Pf())
    monkeypatch.setattr(rt, "last_decision_v2", lambda: _Dv())
    facts = collect_facts(now=now)
    assert facts["facts_fresh"] is True
    assert facts["regime"] == "TREND_DOWN"
    assert "DECISION_ENGINE_STALE" not in facts["fresh_reasons"]
    assert "STARTUP_NO_DECISION" not in facts["fresh_reasons"]


def test_live_stale_decision_v2_without_portfolio_stays_closed(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING", "1")
    now = 1_780_000_000.0

    class _Dv:
        as_of_ms = int((now - 52_000) * 1000)

    class _St:
        quality = "READY"
        last_btc_ts = int(now * 1000)

    class _Obs:
        state = _St()

    import engine.orthogonal.btc_quality as bq
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(bq, "get_btc_quality", lambda: _Obs())
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: None)
    monkeypatch.setattr(rt, "last_decision_v2", lambda: _Dv())
    facts = collect_facts(now=now)
    assert facts["facts_fresh"] is False
    assert "STARTUP_NO_PORTFOLIO" in facts["fresh_reasons"]
    assert "DECISION_ENGINE_STALE" in facts["fresh_reasons"]


def test_btc_quality_reads_observer_state(monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    monkeypatch.delenv("V5_LIVE_CONFIG_PIN", raising=False)

    class _St:
        quality = "UNKNOWN"
        last_btc_ts = 1_700_000_000_000

    class _Obs:
        state = _St()

    import engine.orthogonal.btc_quality as bq
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(bq, "get_btc_quality", lambda: _Obs())
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: None)
    monkeypatch.setattr(rt, "last_decision_v2", lambda: None)
    facts = collect_facts()
    assert facts["facts_fresh"] is False
    assert "BTC_FACT_STALE" in facts["fresh_reasons"]
    assert facts["btc_quality"] == "UNKNOWN"
