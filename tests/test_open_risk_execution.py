"""Real agent sizing, queue, worker, and reservation. Fees and lot size stay on."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from engine.live.agent import V5TradingAgent
from engine.live.exec_submit import bound_open_client_order_id
from engine.live.confirm_queue import restore_into_trader, upsert_from_trader
from engine.live.order_intent import OrderIntentStore, snapshot_trade_event
from engine.live.order_worker import OrderWorker
from engine.live.position_caps import mark_positions_authoritative
from engine.live.protection_slots import mark_exchange_algo_count
from engine.live.portfolio_risk_budget import reset_for_tests
from engine.orthogonal.directional_guard import (
    GUARD_OFF,
    DirectionalGuardManager,
    GuardSnapshot,
)
from engine.trader import EventType, Side, TradeEvent, V4LiveTrader


def _trader() -> V4LiveTrader:
    t = V4LiveTrader(
        coin="ETH",
        omega_low=0.0,
        omega_high=9999.0,
        edge_thr=0.0,
        use_kappa_filter=False,
        vol_max=9999.0,
        atr_sl=2.0,
        atr_period=14,
        trail_step=0.2,
        max_rr=3.0,
        cooldown=1,
        confirm_bars=1,
        max_hold_bars=100,
        risk_pct=0.05,
        cost_per_side=0.0006,
    )
    t._bar_idx = 8
    t._cur_ts_ms = 1_700_000_000_000
    t._cur_price = 100.0
    t._cur_atr = 1.0
    t.live_leverage = 20
    return t


class _Client:
    hedge_mode = True

    async def get_usdt_balance(self):
        return 200.0

    async def get_exchange_info(self, symbol):
        return {
            "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                {"filterType": "MIN_NOTIONAL", "notional": "5"},
            ]
        }

    async def get_open_orders(self, symbol):
        return []

    async def get_open_algo_orders(self, symbol):
        return []

    def resolve_position_side(self, logical):
        return str(logical or "").upper()

    def try_resolve_position_side(self, logical):
        return str(logical or "").upper()

    async def set_leverage(self, symbol, leverage):
        return {"leverage": int(leverage)}


def _writer(tmp_path):
    (tmp_path / "equity_hwm.json").write_text(
        json.dumps({"peak_equity": 200.0, "updated_ts": 1.0}),
        encoding="utf-8",
    )
    now = time.time()
    bal = SimpleNamespace(
        total_balance=200.0,
        available_balance=200.0,
        unrealized_pnl=0.0,
        margin_used=0.0,
        sync_ok=True,
        timestamp=now,
    )
    st = SimpleNamespace(
        positions_book_status="AUTHORITATIVE",
        positions_book_ts=now,
        balance=bal,
        exchange_positions={},
        trades=[],
        agents={},
    )
    return SimpleNamespace(_state=st, _dir=str(tmp_path), record_trade=lambda t: None, flush=lambda: None)


def _event(*, source: str, rs_fill: bool) -> TradeEvent:
    return TradeEvent(
        event=EventType.OPEN_LONG,
        coin="ETH",
        timestamp="t",
        bar_index=1,
        side=Side.LONG,
        entry_price=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        position_risk_pct=0.05,
        engine_source="MR",
        entry_mode="MR_EDGE",
        entry_source=source,
        sizing_source=source,
        rs_fill=rs_fill,
    )


def _agent(tmp_path, trader):
    agent = V5TradingAgent("ETHUSDT", trader, _Client(), dry_run=False, leverage=20, state_writer=_writer(tmp_path))
    agent._open_intent_coid = "V5O_ETH_CHAIN"
    return agent


@pytest.fixture
def _env(monkeypatch):
    reset_for_tests()
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.02")
    monkeypatch.setenv("V5_P0_ALIGNED_MR_SIZE_MULT", "0.5")
    monkeypatch.setenv("V5_RS_FILL_RISK_MULT", "0.5")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_CAPITAL_LAYER_ENFORCE", "0")
    monkeypatch.delenv("V5_RISK_HEADROOM_SIZE_GATE", raising=False)
    mark_positions_authoritative()
    DirectionalGuardManager.reset()
    DirectionalGuardManager.get()._last = GuardSnapshot(
        guard_state=GUARD_OFF,
        blocked_side="",
        block_reason="",
        mr_premise="VALID",
        mr_long_permission="ALLOW",
        mr_short_permission="ALLOW",
    )
    yield
    reset_for_tests()
    DirectionalGuardManager.reset()


@pytest.mark.parametrize(
    ("source", "rs_fill", "cap"),
    [
        ("", False, 4.0),
        ("P0_ALIGNED_MR", False, 2.0),
        ("", True, 2.0),
        ("P0_ALIGNED_MR", True, 1.0),
    ],
)
def test_agent_sizes_and_worker_reserves_under_the_cap(_env, tmp_path, source, rs_fill, cap):
    trader = _trader()
    trader._pending_signal_bar = 1
    trader._pending_signal_id = f"ETHUSDT|MR|1|LONG|{source or 'edge'}"
    trader._pending_signal_side = Side.LONG
    trader._pending_stage = "CONFIRMED"
    trader._pending_entry_mode = "MR_EDGE"
    trader._pending_entry_source = source
    trader._pending_sizing_source = source
    trader._pending_rs_fill = rs_fill
    trader._pending_created_at = time.time()
    trader._pending_expires_at = time.time() + 10_000
    trader._pending_required_confirm_bars = 1
    trader._pending_confirm_count = 1
    upsert_from_trader(trader, tmp_path)
    restored = _trader()
    restored._pending_signal_bar = -1
    assert restore_into_trader(restored, symbol="ETHUSDT", state_dir=tmp_path) is not None
    evt = _event(source=str(restored._pending_entry_source or ""), rs_fill=bool(restored._pending_rs_fill))
    evt.sizing_source = str(getattr(restored, "_pending_sizing_source", "") or "")
    agent = _agent(tmp_path, restored)
    coid = bound_open_client_order_id(str(restored._pending_signal_id), "MR")
    agent._open_intent_coid = coid
    sized = asyncio.run(agent._phase_open_sizing_and_preflight(evt, evt_side="LONG"))
    assert sized is not None, "sizing rejected"
    assert float(sized["risk_budget_usd"]) <= cap + 1e-6
    assert float(sized["quantity"]) > 0

    evt.target_quantity = float(sized["quantity"])
    snap = snapshot_trade_event(evt, evt_side="LONG")
    snap["quantity"] = float(sized["quantity"])
    store = OrderIntentStore(tmp_path)
    intent = store.create(
        signal_id=str(restored._pending_signal_id),
        client_order_id=coid,
        symbol="ETHUSDT",
        side="LONG",
        quantity=float(sized["quantity"]),
        origin_engine="MR",
        entry_mode="MR_EDGE",
        evt_snapshot=snap,
    )
    again = store.create(
        signal_id=str(restored._pending_signal_id),
        client_order_id=coid,
        symbol="ETHUSDT",
        side="LONG",
        quantity=float(sized["quantity"]) * 2,
        origin_engine="MR",
        entry_mode="MR_EDGE",
        evt_snapshot=snap,
    )
    assert again.intent_id == intent.intent_id
    assert again.quantity == pytest.approx(float(sized["quantity"]))
    (tmp_path / "event_state.json").write_text(
        '{"mode":"NORMAL","reason":"","requested_by":"operator"}',
        encoding="utf-8",
    )
    mark_positions_authoritative(agent.state_writer)
    mark_exchange_algo_count(0)
    worker = OrderWorker(store, agents={"ETHUSDT": agent})
    ok, why = worker._should_enqueue(intent)
    assert ok, why
    ledger = json.loads((tmp_path / "risk_reservations.json").read_text(encoding="utf-8"))
    reserved = [float(r.get("risk_usd") or 0.0) for r in ledger["reservations"].values()]
    assert reserved
    assert max(reserved) <= cap + 1e-6


def test_second_candidate_on_the_same_agent_is_not_still_a_fill(_env, tmp_path, monkeypatch):
    monkeypatch.setattr("engine.orthogonal.runtime.last_portfolio_decision", lambda: None)
    monkeypatch.setattr("engine.live.confirm_queue.upsert_from_trader", lambda *a, **k: None)
    trader = _trader()
    agent = _agent(tmp_path, trader)
    first = _event(source="", rs_fill=True)
    sized_fill = asyncio.run(agent._phase_open_sizing_and_preflight(first, evt_side="LONG"))
    assert sized_fill is not None
    assert float(sized_fill["risk_budget_usd"]) <= 2.0 + 1e-6

    trader._pending_rs_fill = True
    trader._pending_sizing_source = "P0_ALIGNED_MR"
    trader._clear_pending()
    trader._arm_pending(Side.LONG)
    second = _event(source=str(trader._pending_entry_source or ""), rs_fill=bool(trader._pending_rs_fill))
    second.sizing_source = str(trader._pending_sizing_source or "")
    agent._open_intent_coid = "V5O_ETH_NEXT"
    sized_next = asyncio.run(agent._phase_open_sizing_and_preflight(second, evt_side="LONG"))
    assert sized_next is not None, "second sizing rejected"
    assert float(sized_next["risk_budget_usd"]) <= 4.0 + 1e-6
    assert float(sized_next["risk_budget_usd"]) > 2.0


def test_reloaded_aligned_fill_keeps_the_one_u_cap(_env, tmp_path):
    src = _trader()
    src._pending_signal_bar = 1
    src._pending_signal_id = "ETHUSDT|MR|1|LONG|aligned-fill"
    src._pending_signal_side = Side.LONG
    src._pending_stage = "CONFIRMED"
    src._pending_entry_mode = "MR_EDGE"
    src._pending_entry_source = "P0_ALIGNED_MR"
    src._pending_sizing_source = "P0_ALIGNED_MR"
    src._pending_rs_fill = True
    src._pending_created_at = time.time()
    src._pending_expires_at = time.time() + 10_000
    src._pending_required_confirm_bars = 1
    src._pending_confirm_count = 1
    loaded = _trader()
    loaded.copy_pending_from(src)
    agent = _agent(tmp_path, loaded)
    evt = _event(source=str(loaded._pending_entry_source or ""), rs_fill=bool(loaded._pending_rs_fill))
    evt.sizing_source = str(loaded._pending_sizing_source or "")
    sized = asyncio.run(agent._phase_open_sizing_and_preflight(evt, evt_side="LONG"))
    assert sized is not None, "reload sizing rejected"
    risk = float(sized["risk_budget_usd"])
    assert 0.5 < risk <= 1.0 + 1e-6
