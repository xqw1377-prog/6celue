"""RANGE+MR must not be blanket-blocked by trend-stability CurrentEntryGate."""
from __future__ import annotations

from engine.orthogonal.btc_shock import BTCShockState
from engine.orthogonal.coin_trend import CoinTrendState
from engine.orthogonal.constants import (
    BREADTH_MIXED,
    COIN_NONE,
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    ENTRY_BLOCKED,
    ENTRY_MR_EDGE,
    GATE_BLOCK,
    GATE_UNKNOWN,
    PR_RANGE,
    REASON_BAR_GAP_IN_REQUIRED_WINDOW,
    REASON_BTC_DATA_UNKNOWN,
    REASON_STARTUP_WARMUP_INCOMPLETE,
    SIDE_NONE,
)
from engine.orthogonal.live_gate import evaluate_new_open
from engine.engine_handover import EngineHandoverManager, HandoverSnapshot
from engine.orthogonal.market_breadth import MarketBreadthState
from engine.orthogonal.permission import OrthogonalPermission
from engine.orthogonal.portfolio_regime import (
    PortfolioDecision,
    eligibility_to_permission,
    filter_symbol_eligibility,
)
from engine.orthogonal.runtime import _apply_open_veto
import pytest


@pytest.fixture(autouse=True)
def _fresh_handover():
    EngineHandoverManager.reset()
    EngineHandoverManager.get()._snap = HandoverSnapshot(facts_fresh=True, regime="RANGE")
    yield
    EngineHandoverManager.reset()


def _range_mr_perm(*, extra_reasons=(), gate="PASS"):
    return OrthogonalPermission(
        allowed_engine=ENGINE_MR,
        allowed_direction=SIDE_NONE,
        entry_mode=ENTRY_MR_EDGE,
        max_position_multiplier=1.0,
        allow_add=True,
        position_directive="HOLD",
        reason_codes=("mr_candidate", "mixed_range_confirmed", "portfolio_engine=MR") + tuple(extra_reasons),
        state_snapshot_version="test-range-mr",
        current_entry_gate=gate,
    )


def _coin_none():
    return CoinTrendState(state=COIN_NONE)


def _breadth_mixed():
    return MarketBreadthState(state=BREADTH_MIXED, n_votes=23)


def _shock():
    return BTCShockState()


def test_range_mr_not_killed_by_current_not_stable_for_normal_trend():
    incoming = _range_mr_perm()
    out = _apply_open_veto(
        incoming,
        symbol="XRPUSDT",
        coin=_coin_none(),
        breadth=_breadth_mixed(),
        shock=_shock(),
        last_btc_ts=9_000_000,
        btc_quality="READY",
        now_ms=9_000_000,
        near_4h="FLAT",
        near_8h="UP",
        day_1d="DOWN",
        deteriorating=False,
        down_trend_consensus=False,
        bar_ts_ms=9_000_000,
    )
    assert out.allowed_engine == ENGINE_MR
    assert out.entry_mode == ENTRY_MR_EDGE
    assert "current_not_stable_for_normal_trend" in out.reason_codes or out.current_entry_gate in {GATE_BLOCK, "PASS", "PROBE_ONLY"}
    ok, why = evaluate_new_open(out, engine=ENGINE_MR, side="LONG")
    assert ok is True, why


def test_mixed_trend_downgrades_to_probe_instead_of_none():
    incoming = OrthogonalPermission(
        allowed_engine=ENGINE_TREND,
        allowed_direction="LONG",
        entry_mode="NORMAL_TREND",
        max_position_multiplier=0.5,
        allow_add=False,
        position_directive="HOLD",
        reason_codes=("portfolio_engine=TREND", "portfolio_regime=TREND_UP"),
        state_snapshot_version="test-mixed-trend",
        current_entry_gate="PASS",
    )
    out = _apply_open_veto(
        incoming,
        symbol="SOLUSDT",
        coin=CoinTrendState(state="UP"),
        breadth=_breadth_mixed(),
        shock=_shock(),
        last_btc_ts=9_000_000,
        btc_quality="READY",
        now_ms=9_000_000,
        near_4h="FLAT",
        near_8h="UP",
        day_1d="DOWN",
        deteriorating=False,
        down_trend_consensus=False,
        bar_ts_ms=9_000_000,
    )
    assert out.allowed_engine == ENGINE_TREND
    assert out.entry_mode == "FAST_PROBE"
    assert out.allowed_direction == "LONG"
    assert out.current_entry_gate == "PROBE_ONLY"
    ok, why = evaluate_new_open(out, engine=ENGINE_TREND, side="LONG")
    assert ok is True, why


def test_live_gate_block_vetoes_trend_not_mr():
    p = _range_mr_perm(extra_reasons=("current_not_stable_for_normal_trend",), gate=GATE_BLOCK)
    ok_mr, why_mr = evaluate_new_open(p, engine=ENGINE_MR, side="SHORT")
    ok_tr, why_tr = evaluate_new_open(p, engine=ENGINE_TREND, side="LONG")
    assert ok_mr is True, why_mr
    assert ok_tr is False
    assert "ENTRY_GATE" in why_tr


def test_live_gate_block_does_not_veto_granted_trend():
    from engine.orthogonal.constants import ENTRY_NORMAL

    p = OrthogonalPermission(
        allowed_engine=ENGINE_TREND,
        allowed_direction="LONG",
        entry_mode=ENTRY_NORMAL,
        max_position_multiplier=1.0,
        allow_add=False,
        position_directive="HOLD",
        reason_codes=(
            "current_not_stable_for_normal_trend",
            "portfolio_engine=TREND",
            "portfolio_regime=STRONG_UP",
        ),
        state_snapshot_version="test-trend-gate-block",
        current_entry_gate=GATE_BLOCK,
    )
    ok, why = evaluate_new_open(p, engine=ENGINE_TREND, side="LONG")
    assert ok is True, why


def test_unknown_btc_still_fail_closed_for_mr():
    incoming = _range_mr_perm()
    out = _apply_open_veto(
        incoming,
        symbol="XRPUSDT",
        coin=_coin_none(),
        breadth=_breadth_mixed(),
        shock=_shock(),
        last_btc_ts=0,
        btc_quality="UNKNOWN",
        now_ms=9_000_000,
        near_4h="FLAT",
        near_8h="FLAT",
        day_1d="FLAT",
        deteriorating=False,
        down_trend_consensus=False,
        bar_ts_ms=9_000_000,
    )
    assert out.allowed_engine == ENGINE_NONE
    assert out.entry_mode == ENTRY_BLOCKED
    assert out.current_entry_gate == GATE_UNKNOWN
    assert REASON_BTC_DATA_UNKNOWN in out.reason_codes
    ok, why = evaluate_new_open(out, engine=ENGINE_MR, side="LONG")
    assert ok is False
    assert "BTC" in why or "UNKNOWN" in why or "BLOCKED" in why or "NONE" in why


def test_bar_gap_and_startup_still_fail_closed_for_mr():
    for reason in (REASON_BAR_GAP_IN_REQUIRED_WINDOW, REASON_STARTUP_WARMUP_INCOMPLETE):
        p = _range_mr_perm(extra_reasons=(reason,), gate="PASS")
        out = _apply_open_veto(
            p,
            symbol="XRPUSDT",
            coin=_coin_none(),
            breadth=_breadth_mixed(),
            shock=_shock(),
            last_btc_ts=9_000_000,
            btc_quality="READY",
            now_ms=9_000_000,
            deteriorating=False,
            down_trend_consensus=False,
            bar_ts_ms=9_000_000,
        )
        assert out.allowed_engine == ENGINE_NONE, reason
        assert out.entry_mode == ENTRY_BLOCKED, reason


def test_portfolio_eligibility_mr_edge_survives_gate_block():
    port = PortfolioDecision(
        portfolio_regime=PR_RANGE,
        portfolio_engine=ENGINE_MR,
        portfolio_direction=SIDE_NONE,
        confirmation_source="SLOW",
        confirmation_phase="CONFIRMED",
        raw_regime=PR_RANGE,
        effective_at=1.0,
        reason_codes=("mixed_range_confirmed",),
        state_version="t",
    )
    elig = filter_symbol_eligibility(
        symbol="XRPUSDT",
        coin=_coin_none(),
        portfolio=port,
        corr_bucket="LOW",
    )
    assert elig.entry_mode == ENTRY_MR_EDGE
    perm = eligibility_to_permission(
        eligibility=elig,
        portfolio=port,
        coin=_coin_none(),
        breadth=_breadth_mixed(),
        shock=_shock(),
        bar_ts_ms=1,
        allow_add=True,
    )
    assert perm.allowed_engine == ENGINE_MR
    assert perm.entry_mode == ENTRY_MR_EDGE
    out = _apply_open_veto(
        perm,
        symbol="XRPUSDT",
        coin=_coin_none(),
        breadth=_breadth_mixed(),
        shock=_shock(),
        last_btc_ts=9_000_000,
        btc_quality="READY",
        now_ms=9_000_000,
        near_4h="FLAT",
        near_8h="UP",
        day_1d="DOWN",
        deteriorating=False,
        down_trend_consensus=False,
        bar_ts_ms=9_000_000,
    )
    assert out.allowed_engine == ENGINE_MR
    assert out.entry_mode == ENTRY_MR_EDGE
    ok, why = evaluate_new_open(out, engine=ENGINE_MR, side="LONG")
    assert ok is True, why
