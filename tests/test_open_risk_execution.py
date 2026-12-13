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
from engine.live.order_intent import OrderIntentStore, get_store, reset_store, snapshot_trade_event
from exchange.binance_client import OrderResult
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


class _SubmitClient:
    def __init__(self, tmp_path, mode: str = "ack"):
        self.tmp_path = tmp_path
        self.mode = mode
        self.hedge_mode = True
        self.market = []
        self.stops = []
        self.positions = {}
        self.lookup = None

    def resolve_position_side(self, logical):
        return str(logical or "").upper()

    def try_resolve_position_side(self, logical):
        return str(logical or "").upper()

    async def get_usdt_balance(self):
        return 200.0

    async def set_leverage(self, symbol, leverage):
        return {"leverage": int(leverage)}

    async def get_exchange_info(self, symbol):
        return {
            "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                {"filterType": "MIN_NOTIONAL", "notional": "5"},
            ]
        }

    async def get_position(self, symbol):
        return self.positions.get(symbol) or {"symbol": symbol, "positionAmt": 0}

    async def get_open_orders(self, symbol):
        return []

    async def get_open_algo_orders(self, symbol):
        return []

    async def cancel_order(self, symbol, order_id=None, client_order_id=None):
        return {}

    async def cancel_algo_order(self, symbol, algo_id=None, client_algo_id=None):
        return {}

    async def cancel_all_orders(self, symbol):
        return {}

    async def get_all_orders(self, symbol, limit=80):
        if self.lookup is None:
            return []
        return [self.lookup]

    async def lookup_filled_order_by_client_id(self, symbol, client_order_id, limit=80):
        return None

    async def place_market_order(self, symbol, side, quantity, position_side="BOTH", client_order_id=""):
        self.market.append((float(quantity), str(client_order_id)))
        if self.mode == "timeout":
            raise TimeoutError("submit timeout")
        if self.mode == "partial":
            qty = float(quantity) / 2.0
            self.positions[symbol] = {"symbol": symbol, "positionAmt": qty}
            return OrderResult(
                order_id=21,
                symbol=symbol,
                side=side,
                status="PARTIALLY_FILLED",
                avg_price=100.0,
                quantity=float(quantity),
                executed_qty=qty,
                client_order_id=client_order_id,
            )
        if self.mode == "delayed":
            return OrderResult(
                order_id=22,
                symbol=symbol,
                side=side,
                status="NEW",
                avg_price=0.0,
                quantity=float(quantity),
                executed_qty=0.0,
                client_order_id=client_order_id,
            )
        self.positions[symbol] = {"symbol": symbol, "positionAmt": float(quantity)}
        return OrderResult(
            order_id=11,
            symbol=symbol,
            side=side,
            status="FILLED",
            avg_price=100.0,
            quantity=float(quantity),
            executed_qty=float(quantity),
            client_order_id=client_order_id,
        )

    async def place_stop_market_order(self, symbol, side, quantity, stop_price, position_side="", client_order_id=""):
        self.stops.append(float(quantity))
        return OrderResult(
            order_id=31,
            symbol=symbol,
            side=side,
            status="NEW",
            avg_price=0.0,
            quantity=float(quantity),
            executed_qty=0.0,
            client_order_id=client_order_id,
            error=None,
        )


def _planned_risk(tmp_path) -> float:
    path = tmp_path / "risk_reservations.json"
    if not path.exists():
        return 0.0
    ledger = json.loads(path.read_text(encoding="utf-8"))
    vals = [float(r.get("risk_usd") or 0.0) for r in (ledger.get("reservations") or {}).values()]
    vals += [float(r.get("risk_usd") or 0.0) for r in (ledger.get("positions") or {}).values() if isinstance(r, dict)]
    return max(vals or [0.0])


@pytest.mark.parametrize(
    ("source", "rs_fill", "cap"),
    [
        ("", False, 4.0),
        ("P0_ALIGNED_MR", False, 2.0),
        ("", True, 2.0),
        ("P0_ALIGNED_MR", True, 1.0),
    ],
)
def test_worker_execute_sends_once_under_the_cap(_env, tmp_path, monkeypatch, source, rs_fill, cap):
    monkeypatch.setenv("V5_CAPITAL_LAYER_ENFORCE", "1")
    reset_store()
    trader = _trader()
    signal_id = f"ETHUSDT|MR|1|LONG|{source or 'edge'}|{int(rs_fill)}"
    coid = bound_open_client_order_id(signal_id, "MR")
    client = _SubmitClient(tmp_path)
    agent = V5TradingAgent("ETHUSDT", trader, client, dry_run=False, leverage=20, state_writer=_writer(tmp_path))
    agent._open_intent_coid = coid
    trader._pending_signal_id = signal_id
    evt = _event(source=source, rs_fill=rs_fill)
    store = get_store(tmp_path)
    intent = store.create(
        signal_id=signal_id,
        client_order_id=coid,
        symbol="ETHUSDT",
        side="LONG",
        quantity=0.0,
        origin_engine="MR",
        entry_mode="MR_EDGE",
        evt_snapshot=snapshot_trade_event(evt, evt_side="LONG"),
    )
    (tmp_path / "event_state.json").write_text(
        '{"mode":"NORMAL","reason":"","requested_by":"operator"}',
        encoding="utf-8",
    )
    mark_positions_authoritative(agent.state_writer)
    mark_exchange_algo_count(0)
    notes: list[str] = []
    agent._logger = SimpleNamespace(
        info=lambda *a, **k: notes.append("I " + " ".join(str(x) for x in a)),
        warning=lambda *a, **k: notes.append("W " + " ".join(str(x) for x in a)),
        error=lambda *a, **k: notes.append("E " + " ".join(str(x) for x in a)),
    )
    worker = OrderWorker(store, agents={"ETHUSDT": agent}, client=client)
    first = asyncio.run(worker.execute(intent, agent))
    assert client.market, f"status={getattr(first, 'status', None)} notes={notes[-8:]}"
    sent_qty = client.market[0][0]
    assert sent_qty > 0
    assert _planned_risk(tmp_path) <= cap + 1e-6
    asyncio.run(worker.execute(store.get(intent.intent_id) or intent, agent))
    assert len(client.market) == 1
    reset_store()


def test_submit_timeout_partial_delay_and_restart_do_not_send_twice(_env, tmp_path, monkeypatch):
    monkeypatch.setenv("V5_CAPITAL_LAYER_ENFORCE", "1")
    reset_store()
    signal_id = "ETHUSDT|MR|9|LONG|native"
    coid = bound_open_client_order_id(signal_id, "MR")
    client = _SubmitClient(tmp_path, mode="timeout")
    trader = _trader()
    trader._pending_signal_id = signal_id
    agent = V5TradingAgent("ETHUSDT", trader, client, dry_run=False, leverage=20, state_writer=_writer(tmp_path))
    agent._open_intent_coid = coid
    store = get_store(tmp_path)
    intent = store.create(
        signal_id=signal_id,
        client_order_id=coid,
        symbol="ETHUSDT",
        side="LONG",
        quantity=1.0,
        origin_engine="MR",
        entry_mode="MR_EDGE",
        evt_snapshot=snapshot_trade_event(_event(source="", rs_fill=False), evt_side="LONG"),
    )
    (tmp_path / "event_state.json").write_text(
        '{"mode":"NORMAL","reason":"","requested_by":"operator"}',
        encoding="utf-8",
    )
    mark_positions_authoritative(agent.state_writer)
    mark_exchange_algo_count(0)
    worker = OrderWorker(store, agents={"ETHUSDT": agent}, client=client)
    asyncio.run(worker.execute(intent, agent))
    assert len(client.market) == 1
    asyncio.run(worker.execute(store.get(intent.intent_id) or intent, agent))
    assert len(client.market) == 1

    reset_store()
    delayed_dir = tmp_path / "delayed"
    delayed_dir.mkdir()
    signal_id = "ETHUSDT|MR|10|LONG|delayed"
    coid = bound_open_client_order_id(signal_id, "MR")
    client = _SubmitClient(delayed_dir, mode="delayed")
    trader = _trader()
    trader._pending_signal_id = signal_id
    agent = V5TradingAgent("ETHUSDT", trader, client, dry_run=False, leverage=20, state_writer=_writer(delayed_dir))
    agent._open_intent_coid = coid
    store = get_store(delayed_dir)
    intent = store.create(
        signal_id=signal_id,
        client_order_id=coid,
        symbol="ETHUSDT",
        side="LONG",
        quantity=1.0,
        origin_engine="MR",
        entry_mode="MR_EDGE",
        evt_snapshot=snapshot_trade_event(_event(source="", rs_fill=False), evt_side="LONG"),
    )
    (delayed_dir / "event_state.json").write_text(
        '{"mode":"NORMAL","reason":"","requested_by":"operator"}',
        encoding="utf-8",
    )
    mark_positions_authoritative(agent.state_writer)
    worker = OrderWorker(store, agents={"ETHUSDT": agent}, client=client)
    asyncio.run(worker.execute(intent, agent))
    assert len(client.market) == 1
    asyncio.run(worker.execute(store.get(intent.intent_id) or intent, agent))
    assert len(client.market) == 1
    client.positions["ETHUSDT"] = {"symbol": "ETHUSDT", "positionAmt": client.market[0][0]}
    client.lookup = {
        "clientOrderId": coid,
        "status": "FILLED",
        "executedQty": client.market[0][0],
    }
    asyncio.run(worker.reconcile(store.get(intent.intent_id) or intent, agent))
    assert len(client.market) == 1

    reset_store()
    partial_dir = tmp_path / "partial"
    partial_dir.mkdir()
    signal_id = "ETHUSDT|MR|11|LONG|partial"
    coid = bound_open_client_order_id(signal_id, "MR")
    client = _SubmitClient(partial_dir, mode="partial")
    trader = _trader()
    trader._pending_signal_id = signal_id
    agent = V5TradingAgent("ETHUSDT", trader, client, dry_run=False, leverage=20, state_writer=_writer(partial_dir))
    agent._open_intent_coid = coid
    store = get_store(partial_dir)
    intent = store.create(
        signal_id=signal_id,
        client_order_id=coid,
        symbol="ETHUSDT",
        side="LONG",
        quantity=1.0,
        origin_engine="MR",
        entry_mode="MR_EDGE",
        evt_snapshot=snapshot_trade_event(_event(source="", rs_fill=False), evt_side="LONG"),
    )
    (partial_dir / "event_state.json").write_text(
        '{"mode":"NORMAL","reason":"","requested_by":"operator"}',
        encoding="utf-8",
    )
    mark_positions_authoritative(agent.state_writer)
    mark_exchange_algo_count(0)
    worker = OrderWorker(store, agents={"ETHUSDT": agent}, client=client)
    asyncio.run(worker.execute(intent, agent))
    assert len(client.market) == 1
    assert client.stops
    assert client.stops[0] == pytest.approx(client.market[0][0] / 2.0)
    asyncio.run(worker.execute(store.get(intent.intent_id) or intent, agent))
    assert len(client.market) == 1

    reset_store()
    restarted = OrderIntentStore(partial_dir)
    fresh = _SubmitClient(partial_dir, mode="ack")
    again = OrderWorker(restarted, agents={"ETHUSDT": agent}, client=fresh)
    loaded = restarted.get(intent.intent_id)
    assert loaded is not None and loaded.submit_attempted()
    asyncio.run(again.execute(loaded, agent))
    assert fresh.market == []
    reset_store()
