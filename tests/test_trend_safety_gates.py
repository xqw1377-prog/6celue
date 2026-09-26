"""Restart/fault gates for the independent Trend Engine. No live restart."""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from engine.orthogonal.decision_engine import (
    DE_CLOSING,
    DE_TREND_HIGH,
    DecisionEngine,
    PositionView,
    refresh_barrier,
    CloseBarrier,
)
from engine.orthogonal.major_trend import MT_MAJOR_UP, MajorTrendSnapshot
from engine.trend.capital import STAGE_FAST, TrendLeg
from engine.trend.engine import TrendEngine, reset_trend_engine_for_tests
from engine.trend.intent_keys import action_event_key, claim_action, has_action, has_key, trend_intent_key
from engine.trend.live_runner import (
    persist_trend_open_intent,
    run_trend_engine_tick,
    trend_shadow_enabled,
)
from engine.trend.mandate import TrendMandate, mandate_ready
from engine.trend.protection import is_naked_sequence, next_protection_action, plan_protection_replace
from engine.trend.whitelist import BTC, btc_is_executable, trend_trade_symbols
from engine.live.order_intent import get_store, reset_store


def _mandate(**kw) -> TrendMandate:
    d = dict(
        trend_event_id="trend_t1",
        direction="LONG",
        trend_level="HIGH",
        risk_budget_multiplier=1.0,
        leverage_cap_multiplier=1.0,
        max_symbols=4,
        close_barrier="PASSED",
        decision_state=DE_TREND_HIGH,
        decision_id="pd_rev1",
        evidence_snapshot={"btc_return_180s": 0.024, "resonance_ok": True, "volume_ok": True},
    )
    d.update(kw)
    return TrendMandate(**d)


def _ev(**kw) -> MajorTrendSnapshot:
    base = dict(
        data_ok=True, impulse_ok=True, resonance_ok=True, volume_ok=True,
        state=MT_MAJOR_UP, direction="UP", event_id="trend_up_1",
        btc_return_180s=0.021, aligned_count=18, align_ratio=0.78,
        just_confirmed=True, new_event=True,
    )
    base.update(kw)
    return MajorTrendSnapshot(**base)


def test_live_runner_has_no_exchange_rest_calls():
    tick_src = inspect.getsource(run_trend_engine_tick)
    assert "await " not in tick_src or "await run_" not in tick_src
    for fn in ("run_trend_engine_tick",):
        src = inspect.getsource(getattr(inspect.getmodule(run_trend_engine_tick), fn))
        assert ".close_position(" not in src
        assert ".place_market_order(" not in src
        assert ".set_leverage(" not in src
        assert ".get_usdt_balance(" not in src
        assert "try_trend_engine_entry" not in src


def test_intent_key_survives_process_restart(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("V5_ALLOW_BTC_TRADING", "1")
    reset_store()
    reset_trend_engine_for_tests()
    get_store(tmp_path)
    m = _mandate()
    leg = TrendLeg("BTCUSDT", "ANCHOR", "LONG", STAGE_FAST, 0.35, 0.175, 0.012, 1.0)
    k1 = persist_trend_open_intent(mandate=m, leg=leg, state_dir=tmp_path, price=100.0, enqueue=False)
    assert has_key(tmp_path, k1)
    store1 = get_store(tmp_path)
    n1 = len([i for i in store1.all() if i.signal_id == k1])
    reset_store()
    reset_trend_engine_for_tests()
    store2 = get_store(tmp_path)
    k2 = persist_trend_open_intent(mandate=m, leg=leg, state_dir=tmp_path, price=101.0, enqueue=False)
    assert k1 == k2
    n2 = len([i for i in store2.all() if i.signal_id == k1])
    assert n1 == 1
    assert n2 == 1
    assert all(not i.is_valid() for i in store2.all() if i.signal_id == k1)


def test_persist_skips_btc_when_observer_only(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("V5_ALLOW_BTC_TRADING", raising=False)
    reset_store()
    reset_trend_engine_for_tests()
    get_store(tmp_path)
    m = _mandate()
    leg = TrendLeg("BTCUSDT", "ANCHOR", "LONG", STAGE_FAST, 0.35, 0.175, 0.012, 1.0)
    key = persist_trend_open_intent(mandate=m, leg=leg, state_dir=tmp_path, price=100.0, enqueue=False)
    assert key == ""
    store = get_store(tmp_path)
    assert store.all() == []


def test_same_revision_does_not_duplicate_key(tmp_path: Path):
    key = trend_intent_key(
        trend_event_id="e1", symbol="ETHUSDT", direction="LONG",
        capital_stage="FAST_ENTRY", decision_revision="pd_1",
    )
    assert claim_action  # sanity
    from engine.trend.intent_keys import claim_key
    assert claim_key(tmp_path, key) is True
    assert claim_key(tmp_path, key) is False


def test_query_fail_is_unknown_not_passed():
    de = DecisionEngine()
    dec = de.step(_ev(), positions=[], as_of_ms=1, positions_query_ok=False)
    assert dec.close_barrier == "UNKNOWN"
    assert mandate_ready(_mandate(close_barrier="UNKNOWN"))[0] is False


def test_partial_opposite_qty_is_required_not_passed():
    de = DecisionEngine()
    dec = de.step(_ev(), positions=[PositionView("XMRUSDT", "SHORT", 0.4)], as_of_ms=1)
    assert dec.state == DE_CLOSING
    assert dec.close_barrier == "REQUIRED"
    assert de.barrier.allows_trend_opens() is False


def test_unknown_symbols_without_query_keep_unknown():
    b = refresh_barrier(
        CloseBarrier(),
        event_id="e1",
        want_side="LONG",
        positions=[],
        unknown_symbols=["TAOUSDT"],
        query_ok=True,
    )
    assert b.barrier_flag(trend_live=True) == "UNKNOWN"
    assert b.allows_trend_opens() is False


def test_reject_and_timeout_are_unknown():
    timeout = refresh_barrier(CloseBarrier(), event_id="e", want_side="LONG", positions=[], query_ok=False)
    assert timeout.barrier_flag(trend_live=True) == "UNKNOWN"
    ghost = refresh_barrier(
        CloseBarrier(), event_id="e", want_side="LONG",
        positions=[PositionView("ETHUSDT", "SHORT", 1.0)],
        unknown_symbols=["ETHUSDT"],
        query_ok=False,
    )
    assert ghost.barrier_flag(trend_live=True) == "UNKNOWN"


def test_protection_replace_is_not_naked():
    plan = plan_protection_replace(old_qty=1.0, new_qty=1.6, has_old_stop=True)
    assert plan.cancel_old_after_ack is True
    assert plan.fail_closed_if_no_slot is True
    assert next_protection_action("PLACE_NEW", new_acked=False, reserved=True) == "ABORT_KEEP_OLD"
    assert next_protection_action("PLACE_NEW", new_acked=True, reserved=True) == "CANCEL_OLD"
    assert is_naked_sequence(["CANCEL_OLD", "PLACE_NEW"]) is True
    assert is_naked_sequence(["PLACE_NEW_ACK", "CANCEL_OLD"]) is False


def test_deleverage_event_fires_once(tmp_path: Path):
    key = action_event_key("DELEVERAGE_HIGH_TO_MEDIUM", trend_event_id="trend_t1", from_level="HIGH", to_level="MEDIUM")
    assert claim_action(tmp_path, key, payload={"target_risk": 0.55}) is True
    assert has_action(tmp_path, key) is True
    assert claim_action(tmp_path, key, payload={"target_risk": 0.55}) is False


def test_btc_is_observer_only_by_default(monkeypatch):
    monkeypatch.delenv("V5_ALLOW_BTC_TRADING", raising=False)
    assert BTC not in trend_trade_symbols([])
    assert BTC not in trend_trade_symbols(["ETHUSDT", "BTCUSDT"])
    assert btc_is_executable(["ETHUSDT"]) is False
    assert btc_is_executable(["BTCUSDT", "ETHUSDT"]) is True


def test_btc_is_on_trend_only_whitelist_when_allowed(monkeypatch):
    monkeypatch.setenv("V5_ALLOW_BTC_TRADING", "1")
    assert BTC in trend_trade_symbols([])
    assert BTC in trend_trade_symbols(["ETHUSDT"])
    assert btc_is_executable(["ETHUSDT"]) is False
    assert btc_is_executable(["BTCUSDT", "ETHUSDT"]) is True


def test_unknown_barrier_blocks_mandate():
    ok, why = mandate_ready(_mandate(close_barrier="UNKNOWN"))
    assert ok is False
    assert "UNKNOWN" in why


@pytest.mark.asyncio
async def test_tick_persists_without_calling_client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("V5_TREND_SHADOW", "1")
    reset_store()
    reset_trend_engine_for_tests()
    get_store(tmp_path)

    class BoomClient:
        async def close_position(self, *a, **k):
            raise AssertionError("tick must not call close_position")

        async def place_market_order(self, *a, **k):
            raise AssertionError("tick must not place")

    from types import SimpleNamespace
    from engine.orthogonal.decision_engine import DecisionV2

    dec = DecisionV2(
        state=DE_TREND_HIGH, engine="TREND", direction="LONG",
        trend_event_id="trend_t1", trend_level="HIGH",
        risk_budget_multiplier=1.0, leverage_cap_multiplier=1.0, max_symbols=4,
        close_barrier="PASSED", decision_id="pd_rev1",
        evidence_snapshot={"btc_return_180s": 0.024, "resonance_ok": True, "volume_ok": True},
    )
    out = await run_trend_engine_tick(
        {},
        dec,
        client=BoomClient(),
        state_dir=tmp_path,
        as_of_ms=1,
    )
    assert "kill_switch" in (out.get("skipped") or "") or "close_barrier" in (out.get("skipped") or "") or out.get("skipped") in {
        "empty_basket", "market_data_not_ready", "no_anchor", "protection_not_ready",
        "account_not_ready", "kill_switch_active", "",
    }
    assert trend_shadow_enabled() is True
