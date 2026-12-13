"""P0-A: TREND/FAST_PROBE new opens HOLD. Candidates/shadow allowed; zero exchange."""
from __future__ import annotations

import time
from types import SimpleNamespace

from engine.live.exec_safety import (
    fast_trend_entry_blocks_intent,
    last_mile_trend_open_blocked,
    trend_live_entry_is_hold,
)
from engine.live.order_intent import OrderIntent, OrderIntentStore, snapshot_trade_event
from engine.live.order_worker import OrderWorker
from engine.orthogonal.directional_guard import GUARD_UP, DirectionalGuardManager, GuardSnapshot
from engine.orthogonal.fast_trend_search import compute_fast_trend_search_permit


def test_hold_flags_are_on_by_default_when_unset(monkeypatch):
    monkeypatch.delenv("V5_FAST_TREND_ENTRY_ENABLE", raising=False)
    monkeypatch.delenv("V5_REGIME_ROUTER_TREND_OPENS", raising=False)
    assert trend_live_entry_is_hold() is True


def test_start_live_hold_contract(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    monkeypatch.setenv("V5_FAST_TREND_SEARCH_SHADOW", "1")
    assert trend_live_entry_is_hold() is True


def test_paired_live_flags_remove_flag_level_hold(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    assert trend_live_entry_is_hold() is False
    blocked, why = fast_trend_entry_blocks_intent(
        SimpleNamespace(origin_engine="TREND", entry_mode="FAST_PROBE")
    )
    assert blocked is False
    assert why == ""


def test_search_shadow_still_computes_under_hold(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_SEARCH_SHADOW", "1")
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    p = compute_fast_trend_search_permit(
        SimpleNamespace(portfolio_engine="MR"),
        guard=GuardSnapshot(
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
        ),
    )
    assert p.grants_trend_search is True
    assert p.grants_trend_entry is False


def test_hold_blocks_last_mile_even_with_hand_built_allow(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        trend_long_permission="ALLOW",
        trend_short_permission="ALLOW",
        grants_trend_entry=True,
    )
    blocked, why = last_mile_trend_open_blocked(
        side="LONG",
        engine_source="TREND",
        entry_mode="FAST_PROBE",
        symbol="AVAXUSDT",
    )
    assert blocked is True
    assert why == "TREND_ENTRY_HOLD"


def test_hold_zero_exchange_submit(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "0")
    from engine.live.exec_submit import bound_open_client_order_id

    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        trend_long_permission="ALLOW",
        grants_trend_entry=True,
    )
    store = OrderIntentStore(state_dir=tmp_path)
    sid = "AVAXUSDT|TREND|LONG|FAST_PROBE|hold"
    now = time.time()
    it = OrderIntent(
        intent_id="p0a-hold-1",
        signal_id=sid,
        client_order_id=bound_open_client_order_id(sid, "TREND"),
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
    assert ok is False
    assert why in {"FAST_TREND_ENTRY_DISABLED", "TREND_OPENS_HOLD", "TREND_ENTRY_HOLD"}
    assert calls == []


def test_mr_intent_not_blocked_by_trend_hold(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    it = SimpleNamespace(
        origin_engine="MR",
        entry_mode="MR_EDGE",
        status="PENDING",
        evt_snapshot={"intent_kind": "OPEN"},
        submit_attempted=lambda: False,
    )
    blocked, why = fast_trend_entry_blocks_intent(it)
    assert blocked is False
    assert why == ""
    blocked_lm, why_lm = last_mile_trend_open_blocked(
        side="LONG", engine_source="MR", entry_mode="MR_EDGE", symbol="ETHUSDT"
    )
    assert blocked_lm is False
    assert why_lm == ""


def test_trend_snapshot_not_live_executable_under_hold(monkeypatch):
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    evt = SimpleNamespace(engine_source="TREND", side="LONG", event="OPEN_LONG")
    snap = snapshot_trade_event(evt, evt_side="LONG")
    assert snap["live_executable"] is False
    assert snap.get("shadow") is True
