"""硬事件影子接线验收."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from engine.position_continuity.hard_event_shadow import (
    INTERRUPT_ACTIVE,
    INTERRUPT_NONE,
    REL_NOT_APPLICABLE,
    REL_OPPOSING,
    REL_SUPPORTING,
    RecoveryEvidence,
    _LEDGER_WRITTEN,
    btc_relationship,
    make_event_id,
    try_interrupt_recovery,
)
from engine.position_continuity.portfolio_mode_clock import (
    PortfolioModeClock,
    PortfolioModePersisted,
    TREND_INVALIDATION_EVENT,
    reset_portfolio_mode_clock,
)
from engine.position_continuity.trend_lifecycle import PORTFOLIO_HOLD_LOCKED, PORTFOLIO_RELEASE


@pytest.fixture(autouse=True)
def _iso(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_PORTFOLIO_MODE_SHADOW", "0")
    monkeypatch.setenv("V5_HARD_EVENT_SHADOW", "1")
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    _LEDGER_WRITTEN.clear()
    reset_portfolio_mode_clock()
    yield
    reset_portfolio_mode_clock()
    _LEDGER_WRITTEN.clear()


def test_event_id_deterministic():
    a = make_event_id(
        source="btc",
        source_event_type="REV",
        source_event_id="x",
        market_time_ms=1000,
        affected_direction="LONG",
    )
    b = make_event_id(
        source="btc",
        source_event_type="REV",
        source_event_id="x",
        market_time_ms=1000,
        affected_direction="LONG",
    )
    assert a == b


def test_btc_relationship_mirror():
    assert btc_relationship("LONG", "DOWN") == REL_OPPOSING
    assert btc_relationship("SHORT", "DOWN") == REL_SUPPORTING
    assert btc_relationship("LONG", "UP") == REL_SUPPORTING
    assert btc_relationship("SHORT", "UP") == REL_OPPOSING
    assert btc_relationship("", "DOWN") == REL_NOT_APPLICABLE


def test_long_btc_down_releases_shadow(monkeypatch, tmp_path):
    from engine.position_continuity import hard_event_shadow as hs

    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_HOLD_LOCKED
    clk._state.observed_direction = "LONG"
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)

    snap = SimpleNamespace(
        state="CONFIRMED_DOWN",
        direction="DOWN",
        event="REVERSAL_DOWN",
        ts=1_700_000.0,
    )
    mgr = MagicMock()
    mgr.get.return_value.snapshot.return_value = snap
    monkeypatch.setattr("engine.btc_reversal.BtcReversalManager", mgr)

    cp = int(clk.authority_snapshot().last_checkpoint_bar_close_ms or 0)
    vs = clk.authority_snapshot().snap.trend_valid_streak
    hs._handle_btc_reversal_shadow(state_dir=tmp_path, arrival_ms=1_700_001_000)
    st = clk.authority_snapshot()
    assert st.snap.portfolio_mode == PORTFOLIO_RELEASE
    assert st.last_checkpoint_bar_close_ms == cp
    assert st.snap.trend_valid_streak == vs
    ledger = tmp_path / "portfolio_hard_event_shadow.jsonl"
    assert ledger.is_file()
    row = json.loads(ledger.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert row["relationship"] == REL_OPPOSING
    assert row["requests_exit"] is False
    assert row["execution_order_id"] == ""


def test_short_btc_down_support_no_release(monkeypatch, tmp_path):
    from engine.position_continuity import hard_event_shadow as hs

    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_HOLD_LOCKED
    clk._state.observed_direction = "SHORT"
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)

    snap = SimpleNamespace(
        state="CONFIRMED_DOWN",
        direction="DOWN",
        event="REVERSAL_DOWN",
        ts=1_700_000.0,
    )
    mgr = MagicMock()
    mgr.get.return_value.snapshot.return_value = snap
    monkeypatch.setattr("engine.btc_reversal.BtcReversalManager", mgr)

    hs._handle_btc_reversal_shadow(state_dir=tmp_path, arrival_ms=1_700_001_000)
    assert clk.authority_snapshot().snap.portfolio_mode == PORTFOLIO_HOLD_LOCKED


def test_range_btc_event_not_applicable_no_release(monkeypatch, tmp_path):
    from engine.position_continuity import hard_event_shadow as hs

    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = "RANGE"
    clk._state.observed_direction = ""
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)

    snap = SimpleNamespace(
        state="CONFIRMED_DOWN",
        direction="DOWN",
        event="REVERSAL_DOWN",
        ts=1_700_000.0,
    )
    mgr = MagicMock()
    mgr.get.return_value.snapshot.return_value = snap
    monkeypatch.setattr("engine.btc_reversal.BtcReversalManager", mgr)

    hs._handle_btc_reversal_shadow(state_dir=tmp_path, arrival_ms=1_700_001_000)
    assert clk.authority_snapshot().snap.portfolio_mode == "RANGE"


def test_risk_interrupt_keeps_trend_mode(monkeypatch, tmp_path):
    from engine.position_continuity import hard_event_shadow as hs
    from engine.position_continuity.portfolio_mode_clock import LIQUIDATION_RISK

    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_HOLD_LOCKED
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)

    hs._emit_risk_interrupt(
        subtype=LIQUIDATION_RISK,
        source="account",
        source_event_type="margin",
        source_event_id="high",
        market_time_ms=100,
        arrival_ms=101,
        state_dir=tmp_path,
    )
    st = clk.authority_snapshot()
    assert st.snap.portfolio_mode == PORTFOLIO_HOLD_LOCKED
    assert st.operational_interrupt == LIQUIDATION_RISK
    assert st.interrupt_state == INTERRUPT_ACTIVE
    assert LIQUIDATION_RISK in st.active_interrupts


def test_duplicate_event_id_single_ledger_line(monkeypatch, tmp_path):
    from engine.position_continuity import hard_event_shadow as hs

    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_HOLD_LOCKED
    clk._state.observed_direction = "LONG"
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)

    snap = SimpleNamespace(
        state="CONFIRMED_DOWN",
        direction="DOWN",
        event="REVERSAL_DOWN",
        ts=1_700_000.0,
    )
    mgr = MagicMock()
    mgr.get.return_value.snapshot.return_value = snap
    monkeypatch.setattr("engine.btc_reversal.BtcReversalManager", mgr)

    hs._handle_btc_reversal_shadow(state_dir=tmp_path, arrival_ms=1_700_001_000)
    hs._handle_btc_reversal_shadow(state_dir=tmp_path, arrival_ms=1_700_002_000)
    lines = (tmp_path / "portfolio_hard_event_shadow.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1


def test_interrupt_recovery_requires_confirm_window(monkeypatch):
    clk = PortfolioModeClock()
    clk._state.operational_interrupt = "LIQUIDATION_RISK"
    clk._state.interrupt_state = INTERRUPT_ACTIVE
    clk._state.active_interrupts = {
        "LIQUIDATION_RISK": {
            "kind": "LIQUIDATION_RISK",
            "state": INTERRUPT_ACTIVE,
            "recovery_streak": 0,
            "last_recovery_snapshot_id": "",
            "last_recovery_sample_ms": 0,
        }
    }
    monkeypatch.setenv("V5_INTERRUPT_RECOVERY_CONFIRM", "2")
    monkeypatch.setattr(
        "engine.position_continuity.hard_event_shadow.get_portfolio_mode_clock",
        lambda: clk,
    )
    ev = RecoveryEvidence(
        margin_ratio_safe=True,
        positions_book_authoritative=True,
        margin_snapshot_id="m:1",
        margin_sample_ms=1,
    )
    try_interrupt_recovery(ev)
    assert clk.authority_snapshot().interrupt_state == "CLEAR_PENDING"
    try_interrupt_recovery(
        RecoveryEvidence(
            margin_ratio_safe=True,
            positions_book_authoritative=True,
            margin_snapshot_id="m:2",
            margin_sample_ms=2,
        )
    )
    assert clk.authority_snapshot().interrupt_state == INTERRUPT_NONE
    assert clk.authority_snapshot().operational_interrupt == ""
