"""FAST_TREND search shadow: L1 permit + FSM compute without entry authority."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine.live.exec_safety import fast_trend_entry_blocks_intent, fast_trend_entry_enabled
from engine.live.fast_trend_search_shadow import (
    reset_shadow_test_counters,
    run_fast_trend_search_shadow_tick,
    shadow_fsm_run_count,
)
from engine.orthogonal.directional_guard import GuardSnapshot
from engine.orthogonal.fast_trend_search import (
    compute_fast_trend_search_permit,
    fast_trend_search_shadow_enabled,
    market_evidence_side,
)
from engine.trend_continuation_engine import TrendContinuationEngine


def _guard(**kw) -> GuardSnapshot:
    base = dict(
        market_direction="NONE",
        valid_count=24,
        direction_ratio=0.958,
        median_return=0.04,
        guard_state="OFF",
        blocked_side="BOTH",
        block_reason="MR_PREMISE_BROKEN(PROPAGATION_24H_UP)",
        mr_premise="BROKEN",
        mr_lean="UP",
        mr_witnesses=("PROPAGATION_24H_UP",),
    )
    base.update(kw)
    return GuardSnapshot(**base)


def test_market_evidence_side_up_when_premise_broken_not_market_direction():
    snap = _guard()
    assert snap.market_direction == "NONE"
    assert market_evidence_side(snap) == "UP"


def test_grants_trend_search_on_broken_propagation(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_SEARCH_SHADOW", "1")
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    pd = SimpleNamespace(portfolio_engine="MR")
    p = compute_fast_trend_search_permit(pd, guard=_guard())
    assert p.grants_trend_search is True
    assert p.grants_trend_entry is False
    assert p.portfolio_engine == "MR"
    assert p.mr_premise == "BROKEN"


def test_entry_enable_off_blocks_trend_intent(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    assert fast_trend_entry_enabled() is False
    it = SimpleNamespace(
        origin_engine="TREND",
        status="PENDING",
        evt_snapshot={"intent_kind": "OPEN"},
        submit_attempted=lambda: False,
    )
    blocked, why = fast_trend_entry_blocks_intent(it)
    assert blocked is True
    assert "FAST_TREND_ENTRY" in why


def test_shadow_fsm_runs_under_search_permit(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_SEARCH_SHADOW", "1")
    reset_shadow_test_counters()
    engine = TrendContinuationEngine()
    permit = compute_fast_trend_search_permit(
        SimpleNamespace(portfolio_engine="MR"),
        guard=_guard(),
    )
    trader = SimpleNamespace(
        _cur_atr=1.0,
        _ema_50=10.0,
        _ema_200=9.0,
        _cur_vol_ratio=1.0,
        _bar_idx=200,
        _htf=SimpleNamespace(
            snapshot=lambda: SimpleNamespace(ema20_4h=10.0, ema50_4h=9.5, atr_4h=0.5),
        ),
    )
    agent = SimpleNamespace(
        symbol="WLDUSDT",
        trader=trader,
        _last_closed_kline_start_ms=1_700_000_000_000,
    )
    bar = SimpleNamespace(open=1.0, high=1.1, low=0.99, close=1.05)
    keys: dict[str, str] = {}
    for _ in range(5):
        run_fast_trend_search_shadow_tick(
            agent,
            permit=permit,
            decision=SimpleNamespace(regime="TRANSITION", trend_allowed=False),
            bar=bar,
            state_dir=tmp_path,
            trend_engine=engine,
            last_stage_key=keys,
        )
    assert shadow_fsm_run_count() >= 5
    assert (tmp_path / "fast_trend_search_shadow.jsonl").exists()


def test_search_shadow_env_default_off(monkeypatch):
    monkeypatch.delenv("V5_FAST_TREND_SEARCH_SHADOW", raising=False)
    assert fast_trend_search_shadow_enabled() is False
