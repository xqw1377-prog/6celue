"""双时钟硬化：独立硬事件、风险中断、缺口、软提示不粘住。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.position_continuity.portfolio_mode_clock import (
    ACCOUNT_RISK,
    BAR_INTERVAL_MS,
    CHECKPOINT_ADVANCED,
    CLOCK_GAP_UNKNOWN,
    HardEvent,
    IDEMPOTENT_NOOP,
    INVALIDATION_BTC_REVERSAL,
    LIQUIDATION_RISK,
    PortfolioModeClock,
    PortfolioModePersisted,
    RISK_INTERRUPT_EVENT,
    TREND_INVALIDATION_EVENT,
    reset_portfolio_mode_clock,
)
from engine.position_continuity.portfolio_mode_fsm import TrendTickInput
from engine.position_continuity.trend_lifecycle import (
    PHASE_FRESH,
    PORTFOLIO_BUILD,
    PORTFOLIO_HOLD_LOCKED,
    PORTFOLIO_RELEASE,
)


@pytest.fixture(autouse=True)
def _isolated_clock(monkeypatch):
    monkeypatch.setenv("V5_PORTFOLIO_MODE_SHADOW", "0")
    monkeypatch.setenv("V5_PORTFOLIO_MODE_ENFORCE", "0")
    reset_portfolio_mode_clock()
    yield
    reset_portfolio_mode_clock()


def _tick(valid: bool = True, direction: str = "LONG") -> TrendTickInput:
    reg = "TREND_UP" if direction == "LONG" else "TREND_DOWN"
    return TrendTickInput(
        trend_permitted=True,
        trend_direction=direction,
        phase=PHASE_FRESH,
        regime=reg,
        data_quality="FRESH",
        trend_valid=valid,
    )


def test_duplicate_bar_close_is_idempotent():
    clk = PortfolioModeClock()
    syms = ["AUSDT", "BUSDT"]
    r1 = clk.on_completed_3m_bar(bar_close_ms=1_000_000, tick=_tick(), same_dir_symbols=syms)
    assert r1.checkpoint_advanced is True
    for _ in range(12):
        r = clk.on_completed_3m_bar(bar_close_ms=1_000_000, tick=_tick(), same_dir_symbols=syms)
        assert r.checkpoint_advanced is False
        assert r.reason == IDEMPOTENT_NOOP
    assert clk.authority_snapshot().snap.trend_valid_streak == 1


def test_two_distinct_3m_bars_lock_after_two():
    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_BUILD
    syms = ["AUSDT", "BUSDT"]
    clk.on_completed_3m_bar(bar_close_ms=1_000_000, tick=_tick(), same_dir_symbols=syms)
    clk.on_completed_3m_bar(
        bar_close_ms=1_000_000 + BAR_INTERVAL_MS,
        tick=_tick(),
        same_dir_symbols=syms,
    )
    assert clk.authority_snapshot().snap.trend_valid_streak == 2
    assert clk.authority_snapshot().snap.portfolio_mode == PORTFOLIO_HOLD_LOCKED


def test_heartbeat_observe_does_not_advance_streak():
    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_BUILD
    clk.observe_regime(direction="LONG", phase=PHASE_FRESH, trend_valid_now=True)
    clk.heartbeat_write()
    assert clk.authority_snapshot().snap.trend_valid_streak == 0


def test_hard_event_does_not_touch_checkpoint():
    clk = PortfolioModeClock()
    clk._state.last_checkpoint_bar_close_ms = 5_000_000
    clk._state.snap.portfolio_mode = PORTFOLIO_HOLD_LOCKED
    ev = HardEvent(
        event_id="ev-1",
        event_class=TREND_INVALIDATION_EVENT,
        event_subtype=INVALIDATION_BTC_REVERSAL,
        event_market_time_ms=5_000_500,
        arrival_time_ms=5_000_600,
    )
    r = clk.on_hard_event(ev)
    assert r.checkpoint_advanced is False
    st = clk.authority_snapshot()
    assert st.last_checkpoint_bar_close_ms == 5_000_000
    assert st.snap.portfolio_mode == PORTFOLIO_RELEASE


def test_hard_event_idempotent():
    clk = PortfolioModeClock()
    ev = HardEvent(
        event_id="same-id",
        event_class=TREND_INVALIDATION_EVENT,
        event_subtype=INVALIDATION_BTC_REVERSAL,
        event_market_time_ms=1,
        arrival_time_ms=2,
    )
    clk.on_hard_event(ev)
    r2 = clk.on_hard_event(ev)
    assert r2.reason == "hard_event_idempotent"


def test_risk_interrupt_does_not_release_trend():
    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_HOLD_LOCKED
    ev = HardEvent(
        event_id="risk-1",
        event_class=RISK_INTERRUPT_EVENT,
        event_subtype=LIQUIDATION_RISK,
        event_market_time_ms=9_000,
        arrival_time_ms=9_001,
    )
    clk.on_hard_event(ev)
    st = clk.authority_snapshot()
    assert st.snap.portfolio_mode == PORTFOLIO_HOLD_LOCKED
    assert st.operational_interrupt == LIQUIDATION_RISK


def test_soft_hint_does_not_force_invalid_streak_on_close_true():
    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_BUILD
    clk.observe_regime(trend_valid_now=False)
    assert clk.authority_snapshot().soft_release_hint is True
    clk.on_completed_3m_bar(
        bar_close_ms=1_000_000,
        tick=_tick(valid=True),
        same_dir_symbols=["A"],
    )
    st = clk.authority_snapshot()
    assert st.snap.trend_valid_streak == 1
    assert st.snap.trend_invalid_streak == 0
    assert st.soft_release_hint is False


def test_clock_gap_blocks_lock():
    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_BUILD
    syms = ["A", "B"]
    clk.on_completed_3m_bar(bar_close_ms=1_000_000, tick=_tick(), same_dir_symbols=syms)
    clk.on_completed_3m_bar(
        bar_close_ms=1_000_000 + BAR_INTERVAL_MS * 3,
        tick=_tick(),
        same_dir_symbols=syms,
    )
    st = clk.authority_snapshot()
    assert st.clock_gap_flag == CLOCK_GAP_UNKNOWN
    assert st.streak_frozen is True
    assert st.snap.portfolio_mode != PORTFOLIO_HOLD_LOCKED


def test_short_direction_mirror():
    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_BUILD
    syms = ["XUSDT", "YUSDT"]
    clk.on_completed_3m_bar(bar_close_ms=2_000_000, tick=_tick(direction="SHORT"), same_dir_symbols=syms)
    clk.on_completed_3m_bar(
        bar_close_ms=2_000_000 + BAR_INTERVAL_MS,
        tick=_tick(direction="SHORT"),
        same_dir_symbols=syms,
    )
    assert clk.authority_snapshot().snap.portfolio_mode == PORTFOLIO_HOLD_LOCKED


def test_shadow_save_atomic(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_PORTFOLIO_MODE_SHADOW", "1")
    clk = PortfolioModeClock()
    clk.save(tmp_path)
    p = tmp_path / "portfolio_mode_shadow.json"
    assert p.is_file()
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data.get("schema_version")
    assert data.get("shadow_only") is True
    assert data.get("enforce_denied") is True


def test_load_recovery_unknown_on_corrupt(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_PORTFOLIO_MODE_SHADOW", "1")
    p = tmp_path / "portfolio_mode_shadow.json"
    p.write_text("{not json", encoding="utf-8")
    clk = PortfolioModeClock()
    clk.load(tmp_path)
    st = clk.authority_snapshot()
    assert st.recovery_flag == "STATE_RECOVERY_UNKNOWN"
    assert st.snap.trend_valid_streak == 0


def test_load_once_does_not_overwrite_unsaved_interrupts(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_PORTFOLIO_MODE_SHADOW", "1")
    clk = PortfolioModeClock()
    clk.save(tmp_path)
    clk.load_once(tmp_path)
    clk._state.active_interrupts = {
        "LIQUIDATION_RISK": {
            "kind": "LIQUIDATION_RISK",
            "state": "ACTIVE",
            "recovery_streak": 0,
            "last_recovery_snapshot_id": "",
            "last_recovery_sample_ms": 0,
        }
    }
    clk.load_once(tmp_path)
    assert "LIQUIDATION_RISK" in clk.authority_snapshot().active_interrupts
    clk.load(tmp_path)
    assert "LIQUIDATION_RISK" not in clk.authority_snapshot().active_interrupts
