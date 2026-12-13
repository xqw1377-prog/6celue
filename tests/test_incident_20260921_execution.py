"""2026-09-21 live FAST_PROBE execution incident: isolated P0 reproductions.

Does not enable continuity ENFORCE. Does not loosen entry.
"""
from __future__ import annotations

from types import SimpleNamespace
import time

import pytest

from engine.live import incident_sm
from engine.live import protection_slots as slots
from engine.live.exec_safety import final_open_gate_blocks, last_mile_trend_open_blocked
from engine.live.fill_ledger import (
    is_duplicate_execution_event,
    missing_exchange_fills,
)
from engine.live.protection_truth import (
    UNKNOWN,
    flatten_from_roles,
    snapshot_from_payloads,
)
from engine.orthogonal.directional_guard import (
    GUARD_OFF,
    GUARD_UP,
    DirectionalGuardManager,
    GuardSnapshot,
    check_open,
)


def setup_function() -> None:
    DirectionalGuardManager.reset()
    incident_sm.reset_for_tests()
    slots.reset_for_tests()
    slots.mark_exchange_algo_count(0)


def teardown_function() -> None:
    DirectionalGuardManager.reset()
    incident_sm.reset_for_tests()
    slots.reset_for_tests()


def _live_deny_snapshot() -> GuardSnapshot:
    """Live 20:06-class snapshot: trend production DENY, MR long still ALLOW."""
    return GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        block_reason="DIRECTIONAL_UP",
        grants_trend_entry=False,
        grants_high_leverage=False,
        mr_premise="VALID",
        mr_lean="UP",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
    )


def test_live_trend_deny_blocks_fast_probe_same_gate():
    mgr = DirectionalGuardManager.get()
    mgr._last = _live_deny_snapshot()
    ok, why = check_open(side="LONG", engine_source="TREND", entry_mode="FAST_PROBE")
    assert ok is False
    assert "TREND_PERMISSION_DENIED" in why
    ok_src, why_src = check_open(side="LONG", engine_source="FAST_PROBE", entry_mode="FAST_PROBE")
    assert ok_src is False
    assert "TREND_PERMISSION_DENIED" in why_src
    assert check_open(side="LONG", engine_source="MR")[0] is True


def test_denied_fast_probe_final_gate_blocks_before_exchange(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    mgr = DirectionalGuardManager.get()
    mgr._last = _live_deny_snapshot()
    calls: list[str] = []

    class Exchange:
        def set_leverage(self, *a, **k):
            calls.append("set_leverage")

        def place_market_order(self, *a, **k):
            calls.append("place_market_order")

    intent = SimpleNamespace(
        origin_engine="TREND",
        entry_mode="FAST_PROBE",
        side="LONG",
        symbol="AVAXUSDT",
        evt_snapshot={"engine_source": "TREND", "entry_mode": "FAST_PROBE"},
    )
    blocked, why = last_mile_trend_open_blocked(
        side="LONG",
        engine_source="TREND",
        entry_mode="FAST_PROBE",
        symbol="AVAXUSDT",
    )
    assert blocked is True
    assert "TREND_PERMISSION_DENIED" in why
    blocked2, why2 = final_open_gate_blocks(intent, state_writer=None)
    assert blocked2 is True
    assert "TREND_PERMISSION_DENIED" in why2
    if blocked2:
        pass
    else:
        Exchange().set_leverage("AVAXUSDT", 28)
        Exchange().place_market_order("AVAXUSDT", "BUY", 1)
    assert calls == []


def test_unresolved_protection_occupies_budget_same_symbol_side(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        grants_trend_entry=True,
        rev_grade="STRONG",
        strong_side="UP",
        trend_long_permission="ALLOW",
    )
    slots.mark_protection_liability(
        "ENAUSDT",
        status=slots.STATUS_QUERY_UNKNOWN,
        reason="ALGO_BOOK_UNKNOWN",
        side="LONG",
    )
    blocked, why = slots.blocks_new_cluster_risk()
    assert blocked is True
    assert "ENAUSDT" in why
    same, same_why = slots.blocks_same_symbol_side("ENAUSDT", "LONG")
    assert same is True
    assert "ProtectionLiability" in same_why
    blocked_open, why_open = last_mile_trend_open_blocked(
        side="LONG",
        engine_source="TREND",
        entry_mode="FAST_PROBE",
        symbol="ENAUSDT",
    )
    assert blocked_open is True
    assert "ProtectionLiability" in why_open


def test_unknown_vs_missing_vs_reject_are_distinct():
    assert slots.classify_protection_error("-1021 timestamp ahead") == slots.STATUS_ORDER_REJECT
    assert slots.classify_protection_error("Order would immediately trigger. -2021") == slots.STATUS_ORDER_REJECT
    assert slots.classify_protection_error("timeout") == slots.STATUS_QUERY_UNKNOWN
    assert slots.classify_protection_error("empty book") == slots.STATUS_CONFIRMED_MISSING
    assert flatten_from_roles(query_state=UNKNOWN, sl_present=False) == (False, "QUERY_UNKNOWN")
    assert flatten_from_roles(query_state="KNOWN_PROTECTED", sl_present=True, tp_present=False) == (
        False,
        "SL_PRESENT",
    )
    assert flatten_from_roles(query_state="KNOWN_UNPROTECTED", sl_present=False, tp_present=False) == (
        True,
        "SL_CONFIRMED_MISSING",
    )
    snap = snapshot_from_payloads(None, [], symbol="AVAXUSDT")
    assert snap.state == UNKNOWN
    snap2 = snapshot_from_payloads([], [], symbol="AVAXUSDT")
    assert snap2.state != UNKNOWN


def test_incident_unknown_occupies_after_ttl(monkeypatch):
    monkeypatch.setenv("V5_INCIDENT_TTL_S", "1")
    now = 1_000.0
    incident_sm.note_order_unknown("HYPEUSDT", "timeout", now=now)
    assert incident_sm.may_declare_local_flat("HYPEUSDT", now=now + 2)[0] is True
    blocked, why = incident_sm.blocks_new_open("HYPEUSDT", now=now + 2)
    assert blocked is True
    assert "PROTECTION_UNKNOWN" in why


def test_fill_ledger_dedupes_same_order_and_reports_missing_bch():
    local = [
        {
            "event": "ORDER_FILLED",
            "symbol": "NEARUSDT",
            "order_id": 101,
            "fill_price": 4.278,
            "fill_qty": 40.0,
        },
        {
            "event": "ORDER_FILLED",
            "symbol": "NEARUSDT",
            "order_id": 101,
            "fill_price": 4.278,
            "fill_qty": 40.0,
        },
    ]
    rec = local[1]
    assert is_duplicate_execution_event(local[:1], rec) is True
    exchange = [
        {
            "symbol": "BCHUSDT",
            "orderId": 909,
            "id": "bch-close",
            "price": 580.0,
            "qty": 1.2,
        },
        {
            "symbol": "NEARUSDT",
            "orderId": 101,
            "id": "",
            "price": 4.278,
            "qty": 40.0,
        },
    ]
    missing = missing_exchange_fills(local[:1], exchange)
    assert [m["symbol"] for m in missing] == ["BCHUSDT"]


def test_stale_open_snapshot_cannot_override_newer_close():
    from engine.live.position_freshness import discard_stale_open_row

    close_ts = 1_780_000_000.0
    stale = {"positionAmt": "12.5", "updateTime": (close_ts - 3.0) * 1000.0}
    kept, why = discard_stale_open_row(stale, close_ts=close_ts, open_ts=close_ts - 60)
    assert kept is None
    assert why == "STALE_OPEN_BEFORE_CLOSE"
    newer = {"positionAmt": "12.5", "updateTime": (close_ts + 2.0) * 1000.0}
    kept2, why2 = discard_stale_open_row(newer, close_ts=close_ts, open_ts=close_ts - 60)
    assert kept2 is newer
    assert why2 == "exchange_newer_than_close"


def test_leverage_readback_over_cap_blocks():
    from engine.live.leverage_chain import assert_leverage_within_cap

    ok, why = assert_leverage_within_cap(planned=28, requested=28, actual=30, cap=28)
    assert ok is False
    assert "LEVERAGE_OVER_CAP" in why
    ok2, _ = assert_leverage_within_cap(planned=28, requested=28, actual=28, cap=28)
    assert ok2 is True


@pytest.mark.asyncio
async def test_apply_open_leverage_aborts_when_readback_exceeds_cap():
    from engine.live.exec_submit import apply_open_leverage

    async def set_lev(symbol, leverage):
        return {"leverage": 30, "symbol": symbol}

    ok, why = await apply_open_leverage(
        set_lev, symbol="AVAXUSDT", target=28, cap=28, retries=1,
    )
    assert ok is False
    assert "LEVERAGE_OVER_CAP" in why


def test_wallet_income_closes_without_double_fee():
    from engine.live.fill_ledger import close_wallet_income

    out = close_wallet_income(
        {"wallet0": 319.21554015, "wallet1": 269.64125819, "wallet_delta": -49.57428196},
        {
            "realized_pnl": -11.14760192,
            "commission": -38.26762559,
            "funding": -0.15905445,
            "transfer": 0.0,
        },
        page_realized_net=-49.26,
    )
    assert out["closed"] is True
    assert out["subtract_fees_again"] is False
    assert abs(out["income_sum"] - out["wallet_delta"]) < 0.01


def test_trend_permission_decision_table_deny_is_authority():
    from engine.orthogonal.directional_guard import evaluate_trend_permission, is_trend_open_source

    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        grants_trend_entry=True,
        trend_long_permission="DENY",
        trend_short_permission="ALLOW",
    )
    ok, why, dec = evaluate_trend_permission(mgr._last, side="LONG", engine_source="TREND")
    assert ok is False
    assert "DIRECTIONAL_DENY" in why
    assert dec["contract_version"] == "trend_permission/1.0"
    assert dec["expiry"] == "0"
    assert dec["grants_trend_entry"] == "1"

    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        grants_trend_entry=False,
        trend_long_permission="ALLOW",
        trend_short_permission="DENY",
    )
    ok2, why2, _ = evaluate_trend_permission(mgr._last, side="LONG", engine_source="FAST_PROBE")
    assert ok2 is True
    assert "P0_TREND_AUTHORIZED" in why2

    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        grants_trend_entry=True,
        trend_long_permission="",
        trend_short_permission="DENY",
    )
    ok3, why3, _ = evaluate_trend_permission(mgr._last, side="LONG", engine_source="TREND")
    assert ok3 is False
    assert "PERMISSION_MISSING" in why3

    assert is_trend_open_source("FASTPROBE", "") is True
    assert is_trend_open_source("MAJOR_TREND", "") is True
    assert is_trend_open_source("", "FAST_PROBE") is True
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        trend_long_permission="DENY",
    )
    ok4, why4 = check_open(side="LONG", engine_source="MAJOR_TREND", entry_mode="")
    assert ok4 is False
    assert "TREND_PERMISSION_DENIED" in why4


def test_counter_trend_is_mr_only_not_fast_probe(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="NONE",
        guard_state=GUARD_OFF,
        blocked_side="SHORT",
        mr_lean="UP",
        grants_trend_entry=False,
        trend_long_permission="DENY",
        trend_short_permission="DENY",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
    )
    ok_mr, why_mr = check_open(side="SHORT", engine_source="MR")
    assert ok_mr is True
    assert "P0_COUNTER_TREND" in why_mr
    ok_fp, why_fp = check_open(side="SHORT", engine_source="TREND", entry_mode="FAST_PROBE")
    assert ok_fp is False
    assert "TREND_PERMISSION_DENIED" in why_fp
    blocked, why_lm = last_mile_trend_open_blocked(
        side="SHORT", engine_source="TREND", entry_mode="FAST_PROBE", symbol="AVAXUSDT"
    )
    assert blocked is True
    assert "TREND_PERMISSION_DENIED" in why_lm


def test_enqueue_allow_then_submit_deny_zero_exchange(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "0")
    from engine.live.exec_submit import bound_open_client_order_id
    from engine.live.order_intent import OrderIntent, OrderIntentStore
    from engine.live.order_worker import OrderWorker

    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        grants_trend_entry=False,
        trend_long_permission="ALLOW",
        trend_short_permission="DENY",
    )
    store = OrderIntentStore(state_dir=tmp_path)
    sid = "AVAXUSDT|TREND|LONG|FAST_PROBE|probe"
    coid = bound_open_client_order_id(sid, "TREND")
    now = time.time()
    it = OrderIntent(
        intent_id="probe-flip-1",
        signal_id=sid,
        client_order_id=coid,
        symbol="AVAXUSDT",
        side="LONG",
        quantity=1.0,
        origin_engine="TREND",
        entry_mode="FAST_PROBE",
        permission_snapshot_version="v0",
        created_at=now,
        expires_at=now + 3600,
        evt_snapshot={
            "engine_source": "TREND",
            "entry_mode": "FAST_PROBE",
            "live_executable": True,
            "intent_kind": "OPEN",
        },
    )
    calls: list[str] = []

    class Exchange:
        def set_leverage(self, *a, **k):
            calls.append("set_leverage")

        def place_market_order(self, *a, **k):
            calls.append("place_market_order")

    worker = OrderWorker(store, agents={}, client=Exchange())
    ok, why = worker._should_enqueue(it)
    assert ok is True, why

    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        grants_trend_entry=True,
        trend_long_permission="DENY",
        trend_short_permission="DENY",
    )
    ok2, why2 = worker._should_enqueue(it)
    assert ok2 is False
    assert "TREND_PERMISSION_DENIED" in why2
    if ok2:
        Exchange().set_leverage("AVAXUSDT", 28)
        Exchange().place_market_order("AVAXUSDT", "BUY", 1)
    assert calls == []

