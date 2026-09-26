"""多风险独立恢复与 snapshot 绑定."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest

from engine.position_continuity.active_interrupts import POSITION_BOOK_UNKNOWN
from engine.position_continuity.hard_event_shadow import (
    INTERRUPT_ACTIVE,
    INTERRUPT_NONE,
    RecoveryEvidence,
    _LEDGER_WRITTEN,
    try_interrupt_recovery,
)
from engine.position_continuity.portfolio_mode_clock import (
    LIQUIDATION_RISK,
    PortfolioModeClock,
    PROTECTION_ABNORMAL,
    reset_portfolio_mode_clock,
)
from engine.position_continuity.trend_lifecycle import PORTFOLIO_HOLD_LOCKED


@pytest.fixture(autouse=True)
def _iso(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_PORTFOLIO_MODE_SHADOW", "1")
    monkeypatch.setenv("V5_HARD_EVENT_SHADOW", "1")
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_INTERRUPT_RECOVERY_CONFIRM", "2")
    _LEDGER_WRITTEN.clear()
    reset_portfolio_mode_clock()
    yield
    reset_portfolio_mode_clock()
    _LEDGER_WRITTEN.clear()


def _active(clk, kind: str):
    clk._state.active_interrupts = {
        kind: {
            "kind": kind,
            "state": INTERRUPT_ACTIVE,
            "recovery_streak": 0,
            "last_recovery_snapshot_id": "",
            "last_recovery_sample_ms": 0,
        }
    }
    clk._state.operational_interrupt = kind
    clk._state.interrupt_state = INTERRUPT_ACTIVE


def test_account_ok_does_not_clear_position_unknown(monkeypatch):
    clk = PortfolioModeClock()
    _active(clk, POSITION_BOOK_UNKNOWN)
    clk._state.active_interrupts[LIQUIDATION_RISK] = {
        "kind": LIQUIDATION_RISK,
        "state": INTERRUPT_ACTIVE,
        "recovery_streak": 0,
        "last_recovery_snapshot_id": "",
        "last_recovery_sample_ms": 0,
    }
    clk._state.operational_interrupt = f"{POSITION_BOOK_UNKNOWN},{LIQUIDATION_RISK}"
    monkeypatch.setattr(
        "engine.position_continuity.hard_event_shadow.get_portfolio_mode_clock",
        lambda: clk,
    )
    ev = RecoveryEvidence(
        positions_book_authoritative=False,
        margin_ratio_safe=True,
        positions_snapshot_id="pos:1:U",
        margin_snapshot_id="margin:1:safe",
        positions_sample_ms=100,
        margin_sample_ms=100,
    )
    try_interrupt_recovery(ev)
    st = clk.authority_snapshot()
    assert POSITION_BOOK_UNKNOWN in st.active_interrupts
    assert LIQUIDATION_RISK in st.active_interrupts

    ev2 = RecoveryEvidence(
        positions_book_authoritative=True,
        margin_ratio_safe=False,
        positions_snapshot_id="pos:2:A",
        positions_sample_ms=200,
    )
    try_interrupt_recovery(ev2)
    try_interrupt_recovery(
        RecoveryEvidence(
            positions_book_authoritative=True,
            margin_ratio_safe=False,
            positions_snapshot_id="pos:3:A",
            positions_sample_ms=300,
        )
    )
    st = clk.authority_snapshot()
    assert POSITION_BOOK_UNKNOWN not in st.active_interrupts
    assert LIQUIDATION_RISK in st.active_interrupts


def test_same_snapshot_id_does_not_advance_recovery(monkeypatch):
    clk = PortfolioModeClock()
    _active(clk, LIQUIDATION_RISK)
    monkeypatch.setattr(
        "engine.position_continuity.hard_event_shadow.get_portfolio_mode_clock",
        lambda: clk,
    )
    sid = "margin:fixed:safe"
    ev = RecoveryEvidence(margin_ratio_safe=True, margin_snapshot_id=sid, margin_sample_ms=1)
    try_interrupt_recovery(ev)
    assert clk.authority_snapshot().interrupt_state == "CLEAR_PENDING"
    try_interrupt_recovery(ev)
    assert clk.authority_snapshot().interrupt_state == "CLEAR_PENDING"
    assert clk.authority_snapshot().active_interrupts[LIQUIDATION_RISK]["recovery_streak"] == 1
    try_interrupt_recovery(
        RecoveryEvidence(margin_ratio_safe=True, margin_snapshot_id="margin:other", margin_sample_ms=2)
    )
    assert clk.authority_snapshot().interrupt_state == INTERRUPT_NONE


def test_protection_per_symbol_gap(monkeypatch, tmp_path):
    from engine.position_continuity import hard_event_shadow as hs
    from engine.position_continuity.portfolio_mode_clock import get_portfolio_mode_clock
    from engine.position_continuity.protection_risk import record_protection_gap

    clk = get_portfolio_mode_clock()
    clk._state.snap.portfolio_mode = PORTFOLIO_HOLD_LOCKED
    monkeypatch.setattr(
        "engine.live.position_caps.positions_book_unknown",
        lambda _sw: False,
    )

    hs._emit_risk_interrupt(
        subtype=PROTECTION_ABNORMAL,
        source="protection_book",
        source_event_type="MISSING_STOP",
        source_event_id="BTCUSDT:SHORT",
        market_time_ms=1000,
        arrival_ms=1001,
        state_dir=tmp_path,
    )
    hs._emit_risk_interrupt(
        subtype=PROTECTION_ABNORMAL,
        source="protection_book",
        source_event_type="MISSING_STOP",
        source_event_id="ETHUSDT:LONG",
        market_time_ms=1002,
        arrival_ms=1003,
        state_dir=tmp_path,
    )
    st = clk.authority_snapshot()
    assert PROTECTION_ABNORMAL in st.active_interrupts
    ledger = (tmp_path / "portfolio_hard_event_shadow.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(ledger) == 2


def test_persisted_outbox_replays_after_crash_before_ledger(monkeypatch, tmp_path):
    from engine.position_continuity import hard_event_shadow as hs

    clk = PortfolioModeClock()
    clk._state.snap.portfolio_mode = PORTFOLIO_HOLD_LOCKED
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)
    real_append = hs._append_ledger

    def _crash_before_ledger(_row, _dir=None):
        raise RuntimeError("simulated_crash_after_state_save")

    monkeypatch.setattr(hs, "_append_ledger", _crash_before_ledger)

    hs._emit_risk_interrupt(
        subtype=LIQUIDATION_RISK,
        source="account",
        source_event_type="margin",
        source_event_id="x",
        market_time_ms=10,
        arrival_ms=11,
        state_dir=tmp_path,
    )
    persisted = json.loads(
        (tmp_path / "portfolio_mode_shadow.json").read_text(encoding="utf-8")
    )
    assert len(persisted["pending_ledger_rows"]) == 1
    assert not (tmp_path / "portfolio_hard_event_shadow.jsonl").exists()

    clk2 = PortfolioModeClock()
    clk2.load(tmp_path)
    monkeypatch.setattr(hs, "_append_ledger", real_append)
    assert hs.flush_pending_ledger(state_dir=tmp_path, clock=clk2) == 1
    assert clk2.authority_snapshot().pending_ledger_rows == []
    assert hs.flush_pending_ledger(state_dir=tmp_path, clock=clk2) == 0
    lines = (
        tmp_path / "portfolio_hard_event_shadow.jsonl"
    ).read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1


def test_concurrent_hard_events_recovery_and_heartbeat_do_not_lose_state(
    monkeypatch, tmp_path
):
    from engine.position_continuity import hard_event_shadow as hs
    from engine.position_continuity.active_interrupts import activate_interrupt
    from engine.position_continuity.portfolio_mode_clock import DATA_UNKNOWN_SHRINK

    clk = PortfolioModeClock()
    with clk._lock:
        activate_interrupt(clk._state, POSITION_BOOK_UNKNOWN)
        activate_interrupt(clk._state, PROTECTION_ABNORMAL)
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)
    barrier = threading.Barrier(12)
    evidence = RecoveryEvidence(
        positions_book_authoritative=True,
        protection_ok=True,
        margin_ratio_safe=False,
        data_fresh=False,
        positions_snapshot_id="pos:same",
        protection_snapshot_id="protection:same",
        margin_snapshot_id="margin:same",
        data_snapshot_id="data:same",
        positions_sample_ms=100,
        protection_sample_ms=100,
        margin_sample_ms=100,
        data_sample_ms=100,
    )

    def recover():
        barrier.wait(timeout=2)
        try_interrupt_recovery(evidence, state_dir=tmp_path)

    def heartbeat():
        barrier.wait(timeout=2)
        clk.heartbeat_write(state_dir=tmp_path)

    def emit(kind: str, suffix: str):
        barrier.wait(timeout=2)
        hs._emit_risk_interrupt(
            subtype=kind,
            source="concurrency_test",
            source_event_type=kind,
            source_event_id=suffix,
            market_time_ms=200,
            arrival_ms=201,
            state_dir=tmp_path,
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(recover) for _ in range(8)]
        futures += [pool.submit(heartbeat) for _ in range(2)]
        futures += [
            pool.submit(emit, LIQUIDATION_RISK, "margin"),
            pool.submit(emit, DATA_UNKNOWN_SHRINK, "data"),
        ]
        for future in futures:
            future.result(timeout=5)

    st = clk.authority_snapshot()
    assert {
        POSITION_BOOK_UNKNOWN,
        PROTECTION_ABNORMAL,
        LIQUIDATION_RISK,
        DATA_UNKNOWN_SHRINK,
    }.issubset(st.active_interrupts)
    assert st.active_interrupts[POSITION_BOOK_UNKNOWN]["recovery_streak"] == 1
    assert st.active_interrupts[PROTECTION_ABNORMAL]["recovery_streak"] == 1


def test_missing_account_info_does_not_count_as_margin_recovery(monkeypatch, tmp_path):
    from engine.position_continuity import hard_event_shadow as hs
    from engine.position_continuity.active_interrupts import activate_interrupt
    from types import SimpleNamespace

    clk = PortfolioModeClock()
    with clk._lock:
        activate_interrupt(clk._state, LIQUIDATION_RISK)
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)
    monkeypatch.setattr("engine.live.position_caps.positions_book_unknown", lambda _sw: False)
    sw = SimpleNamespace(_dir=str(tmp_path), _state=SimpleNamespace(positions_as_of_ms=1))

    hs.tick_hard_event_shadow(state_writer=sw, now_ts=1.0, account_info=None)
    st = clk.authority_snapshot()
    assert LIQUIDATION_RISK in st.active_interrupts
    assert st.active_interrupts[LIQUIDATION_RISK]["recovery_streak"] == 0

    hs.tick_hard_event_shadow(
        state_writer=sw,
        now_ts=1.0,
        account_info={"totalMaintMargin": 1.0, "totalMarginBalance": 100.0, "totalWalletBalance": 100.0},
    )
    st = clk.authority_snapshot()
    assert LIQUIDATION_RISK in st.active_interrupts
    assert st.interrupt_state != INTERRUPT_NONE


def test_same_heartbeat_cannot_clear_liquidation_with_empty_then_real_account(
    monkeypatch, tmp_path
):
    from engine.position_continuity import hard_event_shadow as hs
    from engine.position_continuity.active_interrupts import activate_interrupt
    from types import SimpleNamespace

    clk = PortfolioModeClock()
    with clk._lock:
        activate_interrupt(clk._state, LIQUIDATION_RISK)
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)
    monkeypatch.setattr("engine.live.position_caps.positions_book_unknown", lambda _sw: False)
    sw = SimpleNamespace(_dir=str(tmp_path), _state=SimpleNamespace(positions_as_of_ms=9))
    now_ts = 42.0
    hs.tick_hard_event_shadow(state_writer=sw, now_ts=now_ts, account_info=None)
    hs.tick_hard_event_shadow(
        state_writer=sw,
        now_ts=now_ts,
        account_info={"totalMaintMargin": 1.0, "totalMarginBalance": 100.0, "totalWalletBalance": 100.0},
    )
    st = clk.authority_snapshot()
    assert LIQUIDATION_RISK in st.active_interrupts
    assert st.interrupt_state != INTERRUPT_NONE


def test_same_heartbeat_tick_then_flush_cannot_clear_protection_gap(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from engine.position_continuity import hard_event_shadow as hs
    from engine.position_continuity.protection_risk import (
        record_protection_gap,
        reset_protection_gaps_for_tick,
    )

    clk = PortfolioModeClock()
    monkeypatch.setattr(hs, "get_portfolio_mode_clock", lambda: clk)
    monkeypatch.setattr("engine.live.position_caps.positions_book_unknown", lambda _sw: False)
    reset_protection_gaps_for_tick()
    record_protection_gap("ETHUSDT", "LONG", reason="MISSING_STOP")
    sw = SimpleNamespace(_dir=str(tmp_path), _state=SimpleNamespace(positions_as_of_ms=9))
    now_ts = 77.0
    acct = {
        "totalMaintMargin": 1.0,
        "totalMarginBalance": 100.0,
        "totalWalletBalance": 100.0,
    }
    hs.tick_hard_event_shadow(state_writer=sw, now_ts=now_ts, account_info=acct)
    hs.flush_protection_risk_shadow(state_writer=sw, now_ts=now_ts, account_info=acct)
    st = clk.authority_snapshot()
    assert PROTECTION_ABNORMAL in st.active_interrupts
    assert st.interrupt_state != INTERRUPT_NONE
    rec = st.active_interrupts[PROTECTION_ABNORMAL]
    assert int(rec.get("recovery_streak") or 0) < 2
